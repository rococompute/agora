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

import plan
import repository
import runtime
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


def new(args):
    goal = args.goal.read_text().strip()
    if not goal:
        raise ValueError("empty goal")
    name = args.id or "thread-" + secrets.token_hex(5)
    dest = directory(name, existing=False)
    RUNS.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=RUNS, prefix=".new-thread-"))
    try:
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
        repository.snapshot(tmp / "repo", repository.head(tmp / "repo"))
        atomic(tmp / "GOAL.md", goal + "\n")
        atomic(tmp / "PLAN.md", plan.render(" ".join(goal.split()), {}))
        cfg = {
            "id": name,
            "kind": "thread",
            "agent": args.agent,
            "browser": args.browser,
            "state": "stopped",
            "self_merge": args.self_merge == "on",
            "operator_edits": args.operator_edits == "on",
            "next_item": 1,
            "landings": [],
            "ci": args.ci,
            "sh_command": args.sh_command,
            "gateway": os.environ.get("KYKEON_GATEWAY", "192.168.105.1"),
            "launcher": str(
                Path(
                    os.environ.get("KYKEON_DIR", runtime.SOURCE.parent / "kykeon")
                ).resolve()
                / "scripts/agent.sh"
            ),
        }
        atomic(tmp / "thread.json", json.dumps(cfg))
        if dest.exists():
            raise ValueError("runtime id already exists")
        tmp.rename(dest)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)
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
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--goal", required=True, type=Path)
    p.add_argument(
        "--agent", required=True, choices=["claude", "codex", "muse", "grok", "sh"]
    )
    p.add_argument("--browser", action="store_true", help="enable the on-demand guest browser")
    p.add_argument("--ci", default="")
    p.add_argument("--sh-command", help="guest script for a model-free sh thread")
    p.add_argument("--self-merge", choices=["on", "off"], default="on")
    p.add_argument("--operator-edits", choices=["on", "off"], default="on")
    for name in (
        "start",
        "stop",
        "teardown",
        "attach",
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
    sub.add_parser("_maintain")
    args = parser.parse_args()
    if args.cmd == "new":
        with lifecycle():
            return new(args)
    if args.cmd == "_maintain":
        with lifecycle():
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
    if args.cmd in ("attach", "watch"):
        return runtime.attach(d, args.cmd == "attach")
    if args.cmd == "panel":
        os.execv(
            sys.executable,
            [sys.executable, str(runtime.SOURCE / "scripts/thread_panel.py"), str(d)],
        )
    if args.cmd == "plan":
        with locked(d) as state:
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
            state["state"] = "running"
        if args.cmd in ("stop", "teardown") and state["state"] != "finished":
            state["state"] = "stopped"
        if args.cmd == "set":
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
