"""Operator CLI and maintenance entry point for single-agent threads."""

import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import ci_queue
import delegation
import gizmo_rpc
import orchestrate
import plan
import repository
import runtime
from gremlin import grant as workspace_grant
from state import atomic, decide, landing, locked, save_plan

ROOT = Path(os.environ.get("AGORA_HOME", ".agora")).resolve()
RUNS = ROOT / "runtime"


@contextlib.contextmanager
def lifecycle():
    # Lives outside the runtime being deleted. A queued start can never
    # acquire a lock on an unlinked directory and resurrect a removed VM.
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "thread-lifecycle.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def kept_workspace(path):
    """A directory the thread keeps across VMs and teardown (keep.py)."""
    work = path.resolve(strict=True)
    if not work.is_dir():
        raise ValueError(f"--workspace {path} is not a directory")
    if work == ROOT or ROOT in work.parents or work in ROOT.parents:
        raise ValueError("--workspace must be outside AGORA_HOME, which teardown cleans")
    for _, other in all_threads():
        if other.get("workspace") == str(work):
            raise ValueError(
                f"thread {other['id']} already keeps {work}; tear it down first "
                f"(the directory stays): agora thread teardown {other['id']}"
            )
    return work


def new(args):
    gremlin = args.agent == "mini-soma-agent"
    restricted = getattr(args, "untrusted_provider", False) or (gremlin and os.environ.get("MINI_SOMA_TRUST") == "untrusted")
    paths = getattr(args, "disclose", None) or []
    if getattr(args, "gremlin_provider", None) and not restricted:
        raise ValueError("--gremlin-provider requires --untrusted-provider")
    if paths and not restricted:
        raise ValueError("--disclose requires --untrusted-provider")
    if restricted and (not gremlin or not args.repo or args.workspace or args.browser or
                       getattr(args, "browser_host", None) or args.orchestrator or args.ci):
        raise ValueError("restricted gremlins need a repository and an isolated review workspace")
    if gremlin and args.self_merge == "on":
        raise ValueError("gremlin landings require independent review")
    work = kept_workspace(args.workspace) if args.workspace else None
    if args.goal is None and work is None:
        raise ValueError("--goal FILE is required (or --workspace DIR with a GOAL.md)")
    if args.orchestrator and work is None:
        raise ValueError("--orchestrator needs --workspace: the orchestrator's memory must outlive its VM")
    if args.repo is None and work is None:
        raise ValueError("--repo DIR is required unless the thread keeps a --workspace")
    goal_file = args.goal or work / "GOAL.md"
    goal = goal_file.read_text().strip()
    if not goal:
        raise ValueError(f"empty goal in {goal_file}")
    if args.agent != "pi" and (args.pi_provider or args.pi_model):
        raise ValueError("--pi-provider and --pi-model are for --agent pi")
    if args.host != "auto":
        subprocess.run([runtime.SOURCE / "scripts/compute-hvt", "--check-host", args.host], check=True)
    prefix = "gremlin-" if args.agent == "mini-soma-agent" else "thread-"
    name = args.id or prefix + secrets.token_hex(5)
    dest = directory(name, existing=False)
    RUNS.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=RUNS, prefix=".new-thread-"))
    try:
        if args.repo is not None:
            seed = args.repo.resolve(strict=True)
            subprocess.run(
                ["git", "init", "--bare", "-q", "--initial-branch=main", tmp / "repo"],
                check=True,
            )
            repository.git(
                tmp / "repo",
                "fetch",
                "--quiet",
                "--no-tags",
                "--",
                str(seed),
                "HEAD:refs/heads/main",
            )
            if restricted:
                manifest = workspace_grant(tmp / "repo", repository.head(tmp / "repo"), paths, goal)
                atomic(tmp / "gremlin-grant.json", json.dumps(manifest))
            else:
                repository.snapshot(tmp / "repo", repository.head(tmp / "repo"))
        atomic(tmp / "GOAL.md", goal + "\n")
        kept_plan = work / "PLAN.md" if work else None
        if args.orchestrator and args.agent == "pi":
            atomic(tmp / "SYSTEM.md", goal + "\n")
        elif kept_plan and kept_plan.is_file():
            plan.parse(kept_plan.read_text())  # refuse a plan the command can't edit
            atomic(tmp / "PLAN.md", kept_plan.read_text())
        else:
            atomic(tmp / "PLAN.md", plan.render(" ".join(goal.split()), {}))
        env = {}
        if args.agent == "pi":
            env["KYKEON_PI_PROVIDER"] = args.pi_provider or os.environ.get(
                "KYKEON_PI_PROVIDER", "chatgpt"
            )
            if args.pi_model or os.environ.get("KYKEON_PI_MODEL"):
                env["KYKEON_PI_MODEL"] = args.pi_model or os.environ["KYKEON_PI_MODEL"]
        cfg = {
            "id": name,
            "createdAt": time.time(),
            "kind": "thread",
            "targetHost": args.host,
            "agent": args.agent,
            "browser": args.browser,
            "state": "stopped",
            "self_merge": not gremlin and args.self_merge != "off",
            "operator_edits": args.operator_edits == "on",
            "next_item": 1,
            "landings": [],
            "ci": args.ci,
            "sh_command": args.sh_command,
            "repository": args.repo is not None,
            "workspace": str(work) if work else None,
            "orchestrator": bool(args.orchestrator),
            "env": env,
            "gateway": os.environ.get("KYKEON_GATEWAY", "192.168.105.1"),
            "launcher": str(
                Path(
                    os.environ.get("KYKEON_DIR", runtime.SOURCE.parent / "kykeon")
                ).resolve()
                / "scripts/agent.sh"
            ),
        }
        if getattr(args, "delegated_worker", None):
            cfg["delegatedWorker"] = args.delegated_worker
            cfg["workerCapability"] = args.worker_capability
        if restricted:
            cfg["restrictedGremlin"] = True
            cfg["gremlinProvider"] = getattr(args, "gremlin_provider", None) or "chatgpt"
        atomic(tmp / "thread.json", json.dumps(cfg))
        if dest.exists():
            raise ValueError("runtime id already exists")
        tmp.rename(dest)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)
    if args.orchestrator:
        try:
            orchestrate.claim(name)
        except ValueError:
            shutil.rmtree(dest)
            raise
    print(name)


def directory(name, existing=True):
    if not re.fullmatch("[a-z][a-z0-9-]{0,39}", name):
        raise ValueError("invalid thread id")
    d = RUNS / name
    if existing and not (d / "thread.json").is_file():
        raise ValueError("unknown thread")
    return d


def all_threads():
    for path in sorted(RUNS.glob("*/thread.json")):
        if not path.parent.name.startswith("."):
            yield path.parent, json.loads(path.read_text())


def wait_stopped(d):
    for _ in range(3400):
        if not runtime.running(d):
            return
        time.sleep(0.1)
    raise ValueError("supervisor still owns the thread; see supervisor.log")


def cli():
    os.umask(0o077)
    os.environ["AGORA_HOME"] = str(ROOT)
    if (ROOT / "compute.json").is_file():
        os.environ.setdefault(
            "AGORA_COMPUTE_HVT", str(runtime.SOURCE / "scripts/compute-hvt")
        )
    parser = argparse.ArgumentParser(prog="agora thread")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("new")
    p.add_argument("--id")
    p.add_argument("--host", default="auto", help="compute host ID from agora compute hosts")
    p.add_argument("--repo", type=Path, help="seed of the governed repository")
    p.add_argument("--goal", type=Path, help="default with --workspace: its GOAL.md")
    p.add_argument(
        "--agent", required=True, choices=["claude", "codex", "muse", "grok", "pi", "mini-soma-agent", "sh"]
    )
    p.add_argument(
        "--workspace",
        type=Path,
        help="keep this directory as the workspace: it outlives VMs and teardown",
    )
    p.add_argument(
        "--orchestrator",
        action="store_true",
        help="let the guest run agora (one per group; needs --workspace)",
    )
    p.add_argument("--pi-provider", help="Pi's model route (default chatgpt)")
    p.add_argument("--pi-model", help="Pi's model")
    p.add_argument("--browser", action="store_true", help="enable the on-demand guest browser")
    p.add_argument("--ci", default="")
    p.add_argument("--sh-command", help="guest script for a model-free sh thread")
    p.add_argument("--gremlin-provider", choices=["chatgpt", "deepseek"], help="restricted guest broker route")
    p.add_argument("--untrusted-provider", action="store_true", help="use the restricted gremlin guest")
    p.add_argument("--disclose", action="append", metavar="PATH", help="allow provider access to this tracked text file")
    p.add_argument("--self-merge", choices=["on", "off"])
    p.add_argument("--operator-edits", choices=["on", "off"], default="on")
    for name in (
        "start",
        "stop",
        "teardown",
        "attach",
        "rpc",
        "watch",
        "panel",
        "plan",
        "pending",
        "merge",
        "reject",
        "set",
        "_serve",
    ):
        p = sub.add_parser(name)
        p.add_argument("id")
        if name == "start":
            p.add_argument("--rpc", action="store_true", help="enable chat RPC for this Pi workspace")
        if name == "plan":
            p.add_argument("--edit", action="store_true")
        if name == "pending":
            p.add_argument("--json", action="store_true")
        if name in ("merge", "reject"):
            p.add_argument("number", type=int)
        if name == "reject":
            p.add_argument("reason")
        if name == "set":
            p.add_argument("--self-merge", choices=["on", "off"])
            p.add_argument("--operator-edits", choices=["on", "off"])
    sub.add_parser("ci-queue", help="the shared CI slots: slots, running and waiting")
    sub.add_parser("_maintain")
    args = parser.parse_args()
    if args.cmd == "ci-queue":
        print(json.dumps(ci_queue.status()))
        return
    if args.cmd == "new":
        with lifecycle():
            return new(args)
    if args.cmd == "_maintain":
        with lifecycle():
            delegation.maintain(sys.modules[__name__])
            for d, s in all_threads():
                if s["state"] == "running":
                    runtime.launch(d)
        return
    if args.cmd in ("start", "stop", "teardown"):
        with lifecycle():
            operate(args)
        if args.cmd == "start":
            subprocess.run(
                [runtime.SOURCE / "agora", "service", "ensure"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        return
    return operate(args)


def operate(args):
    d = directory(args.id)
    if (
        args.cmd == "start"
        and json.loads((d / "thread.json").read_text())["state"] != "running"
    ):
        # A done reply can reach the operator before the previous VM has stopped.
        wait_stopped(d)
    if args.cmd == "_serve":
        return runtime.serve(d)
    if args.cmd == "rpc":
        return gizmo_rpc.attach(d)
    if args.cmd in ("attach", "watch"):
        return runtime.attach(d, args.cmd == "attach")
    if args.cmd == "panel":
        os.execv(
            sys.executable,
            [sys.executable, str(runtime.SOURCE / "scripts/thread_panel.py"), str(d)],
        )
    if args.cmd == "plan":
        with locked(d) as state:
            if (d / "SYSTEM.md").exists():
                raise ValueError("interactive Pi conversations have no plan")
            base = (d / "PLAN.md").read_text()
            if not args.edit:
                print(base, end="")
                return
            if not state["operator_edits"]:
                raise ValueError("operator edits disabled")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "PLAN.md"
            path.write_text(base)
            subprocess.run(
                [*shlex.split(os.environ.get("EDITOR", "vi")), str(path)], check=True
            )
            with locked(d) as state:
                if not state["operator_edits"]:
                    raise ValueError("operator edits disabled")
                save_plan(d, state, base, path.read_text())
        return
    with locked(d) as state:
        if args.cmd == "start":
            if args.rpc and not gizmo_rpc.authorized(d, state):
                raise ValueError("RPC requires a named Pi workspace")
            if state["state"] == "running" and args.rpc and not state.get("rpc"):
                raise ValueError("stop the thread before switching its UI to RPC")
            if state["state"] != "running":
                state["rpc"] = args.rpc
            if state["state"] != "running" and (state.get("orchestrator") or args.rpc) and state["agent"] == "pi":
                if not (d / "SYSTEM.md").exists():
                    atomic(d / "SYSTEM.md", (d / "GOAL.md").read_text())
                if (d / "PLAN.md").exists():
                    (d / "PLAN.md").rename(d / "previous-plan.md")
            state["state"] = "running"
        if args.cmd in ("stop", "teardown") and state["state"] != "finished":
            state["state"] = "stopped"
        if args.cmd == "set":
            if state.get("agent") == "mini-soma-agent" and args.self_merge == "on":
                raise ValueError("gremlin landings require independent review")
            for k in ("self_merge", "operator_edits"):
                if getattr(args, k):
                    state[k] = getattr(args, k) == "on"
        if args.cmd in ("merge", "reject"):
            decide(
                d,
                state,
                landing(state, args.number),
                args.cmd,
                getattr(args, "reason", ""),
            )
        if args.cmd == "pending":
            items = [
                dict(
                    v,
                    diff=repository.git(
                        d / "repo",
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        v["base"],
                        v["commit"],
                    ).decode(errors="replace"),
                )
                for v in state["landings"]
                if v["state"] == "pending"
            ]
            print(
                json.dumps(items)
                if args.json
                else "\n".join(
                    f"land/{v['id']} {v['title']}\n{v['diff']}" for v in items
                )
            )
    if args.cmd == "start":
        runtime.launch(d)
    if args.cmd in ("stop", "teardown"):
        wait_stopped(d)
        if args.cmd == "teardown":
            cfg = json.loads((d / "thread.json").read_text())
            if cfg.get("workspace") and Path(cfg["workspace"]).is_dir() and (d / "PLAN.md").is_file():
                # The plan is part of what a kept workspace keeps.
                shutil.copyfile(d / "PLAN.md", Path(cfg["workspace"]) / "PLAN.md")
            if cfg.get("orchestrator"):
                orchestrate.release(d.name)
            delegation.before_remove(ROOT, d)
            shutil.rmtree(d)


if __name__ == "__main__":
    try:
        cli()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(
            str(
                exc.stderr.decode(errors="replace")
                if isinstance(exc, subprocess.CalledProcessError) and exc.stderr
                else exc
            )
        )
