"""Operator CLI and maintenance entry point for single-agent threads."""

import argparse
import contextlib
import fcntl
import hmac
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
from datetime import datetime, timezone
from pathlib import Path

from agent_names import canonical_agent
import ci_queue
import delegation
import gizmo_rpc
import pi_mail
import orchestrate
import plan
import repository
import runtime
from gremlin import grant as workspace_grant
import sonic_pi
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
    args.agent = canonical_agent(args.agent)
    gremlin = args.agent == "gremlin"
    restricted = getattr(args, "untrusted_provider", False) or (gremlin and os.environ.get("MINI_SOMA_TRUST") == "untrusted")
    if args.browser is False and args.browser_host is not None:
        raise ValueError("--no-browser conflicts with --browser-host")
    browser = (gremlin and not restricted) if args.browser is None else args.browser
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
    for host in dict.fromkeys((args.host, args.browser_host)):
        if host and host != "auto":
            subprocess.run([runtime.SOURCE / "scripts/compute-hvt", "--check-host", host], check=True)
    if args.orchestrator and args.host in (None, "auto"):
        args.host = "local"
    prefix = "gremlin-" if gremlin else "thread-"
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
        if args.orchestrator and args.agent in ("pi","gremlin"):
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
            "browser": browser or args.browser_host is not None,
            "browserHost": args.browser_host,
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
        if args.orchestrator:
            cfg["orchestratorHost"] = args.host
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
            orchestrate.claim(name, args.host, cfg["createdAt"])
        except ValueError:
            shutil.rmtree(dest)
            raise
        try:
            runtime.publish_registry(dest.parent.parent)
        except OSError as error:
            print(f"Agora registry discovery: {error}", file=sys.stderr)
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


def agent_teardown(args):
    """Called under lifecycle(), including when a deferred self-delete resumes."""
    lease = orchestrate.lease_for(args.actor)
    if not lease or str(lease.get("generation")) != args.generation:
        raise ValueError("calling thread no longer holds its orchestrator lease")
    targets = sorted(set(args.targets))
    protected = []
    instances = []
    for name in targets:
        d = directory(name)
        cfg = json.loads((d / "thread.json").read_text())
        host = cfg.get("orchestratorHost", "local") if cfg.get("orchestrator") else None
        instances.append((name, cfg.get("createdAt"), d.stat().st_ino, host))
        if host is not None:
            protected.append(f"{name} (host {host})")

    if protected:
        key = directory(args.actor) / "teardown-confirmation.key"
        if not key.exists():
            atomic(key, secrets.token_hex(32))
        token = hmac.digest(key.read_bytes(), json.dumps(instances).encode(), "sha256").hex()
        if args.confirm_orchestrators != token:
            raise ValueError(
                "Confirm deletion of these orchestrator threads: " + ", ".join(protected)
                + ". No threads were deleted. To confirm the entire request, run:\n"
                + "agora thread teardown " + " ".join(targets) + " --confirm-orchestrators " + token)
    elif args.confirm_orchestrators:
        raise ValueError("the confirmed orchestrator targets have changed; review the request again")

    if args.actor in targets and not args.after_reply:
        # The caller needs time to receive the acknowledgement before its own VM stops.
        with (ROOT / "group" / "orchestrator-self.log").open("a") as log:
            subprocess.Popen([sys.executable, __file__, "_agent-teardown", args.actor,
                              args.generation, *targets, "--confirm-orchestrators", token,
                              "--after-reply"], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
        print("Confirmed. Scheduling teardown of " + ", ".join(targets) + " after this reply.")
        return
    for name in sorted(targets, key=lambda name: name == args.actor):
        operate(argparse.Namespace(cmd="teardown", id=name))
        orchestrate.forget_created("thread", name)
        print(f"{name}: torn down")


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
    p.add_argument("--host", default="auto", help="preferred compute host, or the reserved host for --orchestrator (default local)")
    p.add_argument("--repo", type=Path, help="seed of the governed repository")
    p.add_argument("--goal", type=Path, help="default with --workspace: its GOAL.md")
    p.add_argument(
        "--agent", required=True, type=canonical_agent, choices=["claude", "codex", "muse", "grok", "pi", "opencode", "prime", "gremlin", "sh"]
    )
    p.add_argument(
        "--workspace",
        type=Path,
        help="keep this directory as the workspace: it outlives VMs and teardown",
    )
    p.add_argument(
        "--orchestrator",
        action="store_true",
        help="let the guest run agora (one per compute host; needs --workspace)",
    )
    p.add_argument("--pi-provider", help="Pi's model route (default chatgpt)")
    p.add_argument("--pi-model", help="Pi's model")
    p.add_argument("--browser", action=argparse.BooleanOptionalAction, default=None,
                   help="enable the on-demand guest browser (default for standard Gremlin threads)")
    p.add_argument("--browser-host", help="enable the browser and prefer this compute host for it")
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
        "status",
        "pending",
        "merge",
        "reject",
        "set",
        "_serve",
    ):
        p = sub.add_parser(name)
        p.add_argument("id")
        if name == "start":
            p.add_argument("--rpc", action="store_true", help="enable chat RPC for this Pi or Gremlin workspace")
        if name == "plan":
            p.add_argument("--edit", action="store_true")
        if name == "pending":
            p.add_argument("--json", action="store_true")
        if name in ("merge", "reject"):
            p.add_argument("number", type=int)
        if name == "reject":
            p.add_argument("reason")
        if name == "set":
            p.add_argument("--agent", choices=["pi", "gremlin"], help="switch a stopped chat workspace in place")
            p.add_argument("--self-merge", choices=["on", "off"])
            p.add_argument("--operator-edits", choices=["on", "off"])
    p = sub.add_parser("sonic-pi", help="configure this Pi thread's host audio library")
    p.add_argument("id")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--library", type=Path)
    mode.add_argument("--off", action="store_true")
    p.add_argument("--port", type=int, default=4560, help="local Sonic Pi incoming OSC port")
    p = sub.add_parser("_agent-teardown")
    p.add_argument("actor")
    p.add_argument("generation")
    p.add_argument("targets", nargs="+")
    p.add_argument("--confirm-orchestrators")
    p.add_argument("--after-reply", action="store_true")
    sub.add_parser("ci-queue", help="the shared CI slots: slots, running and waiting")
    sub.add_parser("_maintain")
    args = parser.parse_args()
    if args.cmd == "ci-queue":
        print(json.dumps(ci_queue.status()))
        return
    if args.cmd == "new":
        with lifecycle():
            return new(args)
    if args.cmd == "_agent-teardown":
        if args.after_reply:
            time.sleep(2)
        with lifecycle():
            return agent_teardown(args)
    if args.cmd == "_maintain":
        with lifecycle():
            delegation.maintain(sys.modules[__name__])
            for d, s in all_threads():
                if s["state"] == "running":
                    runtime.launch(d)
        return
    if args.cmd in ("start", "stop", "teardown", "sonic-pi", "set"):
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


def thread_status(d, state):
    def timestamp(value):
        return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None

    started, ended = state.get("startedAt"), state.get("endedAt")
    basis = "recorded lifecycle"
    # Older supervisors wrote a fresh console per VM and rewrote PLAN.md on done.
    # Those files can estimate the last VM interval, including on a live upgrade.
    if started is None and (d / "console.log").is_file():
        started = getattr((d / "console.log").stat(), "st_birthtime", None)
        basis = "estimated from latest VM console creation"
    if ended is None and state["state"] == "finished" and (d / "PLAN.md").is_file():
        ended = (d / "PLAN.md").stat().st_mtime
        basis = "estimated from " + ("recorded start" if state.get("startedAt") is not None else "latest VM console creation") + " and finished plan modification"
    until = time.time() if state["state"] == "running" else ended
    elapsed = round(until - started, 3) if started is not None and until is not None and until >= started else None
    previous = state.get("previousRuns", [])
    total = None
    if state.get("createdAt") is not None and elapsed is not None and basis == "recorded lifecycle":
        total = round(sum(r["endedAt"] - r["startedAt"] for r in previous) + elapsed, 3)
    participant = d / "participants" / state["agent"]
    try:
        placement = json.loads((participant / "placement.json").read_text())
    except (FileNotFoundError, ValueError):
        placement = {}
    return {
        "id": state["id"], "agent": canonical_agent(state["agent"]), "state": state["state"],
        "createdAt": timestamp(state.get("createdAt")), "startedAt": timestamp(started),
        "endedAt": timestamp(ended), "elapsedSeconds": elapsed,
        "totalRunSeconds": total,
        "previousRuns": [{"startedAt": timestamp(r["startedAt"]), "endedAt": timestamp(r["endedAt"]),
                          "state": r["state"]} for r in previous],
        "timingBasis": basis if elapsed is not None else "incomplete timing records",
        "targetHost": state.get("targetHost"), "remoteHost": placement.get("remoteHost"),
        "lastPlacementState": placement.get("state"),
        "sonicPiEnabled": bool(state.get("sonicPi")),
        "browserEnabled": state.get("browser", False), "browserTargetHost": state.get("browserHost"),
        "goal": (d / "GOAL.md").read_text().strip(), "summary": state.get("summary"),
        "plan": (d / "PLAN.md").read_text() if (d / "PLAN.md").is_file() else None,
        "selfMerge": state.get("self_merge"), "ciCommand": state.get("ci"),
        "landings": [{k: item[k] for k in ("id", "state", "title", "base", "commit", "reason") if k in item}
                     for item in state.get("landings", [])],
    }


def operate(args):
    d = directory(args.id)
    if (
        args.cmd == "start"
        and json.loads((d / "thread.json").read_text())["state"] != "running"
    ):
        # A done reply can reach the operator before the previous VM has stopped.
        wait_stopped(d)
    if args.cmd == "sonic-pi":
        with locked(d) as state:
            if state["agent"] != "pi" or state["state"] != "stopped" or runtime.running(d):
                raise ValueError("configure Sonic Pi on a stopped Pi thread")
            if args.off:
                state.pop("sonicPi", None)
            else:
                state["sonicPi"] = sonic_pi.grant(args.library, args.port)
        return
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
    if args.cmd == "status":
        with locked(d) as state:
            print(json.dumps(thread_status(d, state), indent=2, ensure_ascii=False))
        return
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
            gremlin = canonical_agent(state["agent"]) == "gremlin" and not state.get("restrictedGremlin")
            # Keep an already-running legacy guest in its current transport until restart.
            explicit_workspace_chat = args.rpc and state.get("workspace") and not state.get("goalChat")
            goal_chat = (gremlin and not state.get("orchestrator") and not explicit_workspace_chat
                         and (d / "PLAN.md").is_file())
            if gremlin and (state["state"] != "running" or state.get("rpc")):
                args.rpc = True
            if args.rpc and not gizmo_rpc.authorized(d, state):
                raise ValueError("RPC requires a trusted Pi or Gremlin workspace")
            if state["state"] == "running" and args.rpc and not state.get("rpc"):
                raise ValueError("stop the thread before switching its UI to RPC")
            if state["state"] != "running":
                state["rpc"] = args.rpc
                state["goalChat"] = goal_chat
            if state["state"] != "running" and not goal_chat and (state.get("orchestrator") or args.rpc) and canonical_agent(state["agent"]) in ("pi","gremlin"):
                if not (d / "SYSTEM.md").exists():
                    atomic(d / "SYSTEM.md", (d / "GOAL.md").read_text())
                if (d / "PLAN.md").exists():
                    (d / "PLAN.md").rename(d / "previous-plan.md")
            state["state"] = "running"
        if args.cmd in ("stop", "teardown") and state["state"] != "finished":
            state["state"] = "stopped"
        if args.cmd == "set":
            if args.agent and args.agent != canonical_agent(state["agent"]):
                if not state.get("workspace") or state["state"] != "stopped" or runtime.running(d) or not gizmo_rpc.authorized(d, state):
                    raise ValueError("switch agents on a stopped, trusted Pi or Gremlin workspace")
                if state.get("sonicPi") and args.agent == "gremlin":
                    raise ValueError("disable the Pi audio capability before switching agents")
                if pi_mail.enabled(ROOT, d.name):
                    with pi_mail.store(ROOT) as db:
                        owner = (d.name, pi_mail.incarnation(ROOT, state)["createdAt"])
                        claimed = db.execute(
                            """SELECT 1 FROM pi_mail WHERE target=? AND generation=?
                               AND session IS NOT NULL AND answer IS NULL LIMIT 1""", owner
                        ).fetchone()
                        if claimed:
                            raise ValueError("finish claimed mailbox turns before switching agents")
                state["agent"] = args.agent
                if args.agent == "gremlin":
                    state["self_merge"] = False
                    state["importPiHistory"] = True
            if canonical_agent(state.get("agent")) == "gremlin" and args.self_merge == "on":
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
        runtime.launch(d, explicit=True)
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
