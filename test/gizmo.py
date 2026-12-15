"""Model-free test of a kept-workspace orchestrator thread, with real Kykeon VMs.

A `sh` thread keeps a host directory and holds the orchestrator lease. In its
guest it reads the directory and the rococompute docs, saves changes, meets
an operator conflict, creates and tears down a thread through `agora`, and
is refused what it may not do. Stopping it lets the guest checkpoint; a
restart sees those files; teardown leaves the directory. Lease rules: one
orchestrator per compute host, including on a group member. Set KYKEON_DIR to the Kykeon checkout whose agent.sh has save/agora.
"""

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

AGORA = Path(__file__).resolve().parents[1] / "agora"


def until(description, probe, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(0.2)
    raise AssertionError("timed out waiting for " + description)


def main(tmp):
    root = tmp / "registry"
    env = dict(os.environ, AGORA_DISCOVERY_DIR=str(tmp / "discovery"), AGORA_HOME=str(root), KYKEON_JJ="0", TERM="xterm-256color")
    socket = "test-gizmo-" + tmp.name
    runs = root / "runtime"
    keep = tmp / "gizmo"

    def run(*argv, check=True):
        p = subprocess.run([str(a) for a in argv], env=env, text=True, capture_output=True)
        if check and p.returncode:
            raise AssertionError(f"{argv} failed: {p.stdout}{p.stderr}")
        return p

    def cli(*args, check=True):
        return run(AGORA, "thread", *args, check=check)

    def log():
        path = runs / "gizmo" / "console.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def keys(command, expect):
        mark = len(log())
        run("tmux", "-L", socket, "send-keys", "-t", "op", "-l", command, ";",
            "send-keys", "-t", "op", "Enter")
        until(repr(expect), lambda: expect in log()[mark:])

    def start():
        # The previous session's log is rotated when the new VM starts.
        path = runs / "gizmo" / "console.log"
        old = path.stat().st_ino if path.exists() else None
        cli("start", "gizmo")
        run("tmux", "-L", socket, "kill-server", check=False)
        run("tmux", "-L", socket, "new-session", "-d", "-s", "op", "-x", "120", "-y", "40",
            AGORA, "thread", "attach", "gizmo")
        until("guest prompt", lambda: path.exists() and path.stat().st_ino != old
              and "$ " in log())

    keep.mkdir()
    (keep / "GOAL.md").write_text("Orchestrate.\n")
    (keep / "INSTRUCTIONS.md").write_text("Test instructions.\n")
    (keep / "notes.txt").write_text("v1\n")
    run("git", "init", "-q", keep)
    seed = tmp / "seed"
    seed.mkdir()
    (seed / "f").write_text("x\n")
    run("git", "init", "-q", seed)
    run("git", "-C", seed, "add", ".")
    run("git", "-C", seed, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "s")

    # One orchestrator per agora; --orchestrator needs a kept workspace.
    cli("new", "--id", "gizmo", "--agent", "sh", "--workspace", keep, "--orchestrator")
    assert json.loads((root / "group/orchestrator.json").read_text())["thread"] == "gizmo"
    other = tmp / "other"
    other.mkdir()
    (other / "GOAL.md").write_text("x\n")
    r = cli("new", "--id", "second", "--agent", "sh", "--workspace", other, "--orchestrator", check=False)
    assert r.returncode and "gizmo is this agora's orchestrator" in r.stderr, r.stderr
    assert not (runs / "second").exists()
    r = cli("new", "--id", "twice", "--agent", "sh", "--workspace", keep, check=False)
    assert r.returncode and "already keeps" in r.stderr, r.stderr
    r = cli("new", "--id", "bare", "--agent", "sh", "--goal", keep / "GOAL.md", "--orchestrator", check=False)
    assert r.returncode and "needs --workspace" in r.stderr, r.stderr
    # An operator's thread, which the orchestrator may read and drive.
    cli("new", "--id", "operator", "--agent", "sh", "--repo", seed, "--goal", keep / "GOAL.md")
    # Holding a lease permits joining; an unavailable coordinator still refuses.
    r = run(AGORA, "group", "join", "agora-join://127.0.0.1:9/x", check=False)
    assert r.returncode and "reach the coordinator" in r.stderr, r.stderr
    assert "orchestrator: thread gizmo" in run(AGORA, "group", "status").stdout

    try:
        start()
        keys("cat notes.txt", "v1")
        keys("ls rococompute", "INDEX.md")
        keys("ls -a", "GOAL.md")
        assert ".git" not in log().split("ls -a", 1)[1].split("$ ", 1)[0]
        keys("echo v2 > notes.txt; mkdir -p skills/x; echo s > skills/x/SKILL.md; save", "saved")
        assert (keep / "notes.txt").read_text() == "v2\n"
        assert (keep / "skills/x/SKILL.md").read_text() == "s\n"
        assert not (keep / "rococompute").joinpath("never").exists()

        # The operator's copy wins a conflict; the guest's is set aside.
        (keep / "notes.txt").write_text("host\n")
        keys("echo v3 > notes.txt; save", "kept the operator's newer copy of notes.txt")
        assert (keep / "notes.txt").read_text() == "host\n"
        assert (keep / ".conflicts/notes.txt").read_text() == "v3\n"

        # Orchestration through the host's fixed list.
        keys("agora source repos", "kykeon")
        keys("agora source cat agora README.md", "# Agora")
        keys("mkdir -p proj; echo hi > proj/a.txt; echo build > proj-goal.md; "
             "agora thread new --id child --repo ./proj --goal proj-goal.md --agent sh", "child")
        until("child thread", lambda: (runs / "child/thread.json").is_file())
        until("child recorded", lambda: "thread:child" in json.loads(
            (root / "group/orchestrator.json").read_text())["created"])
        assert (runs / "child/GOAL.md").read_text() == "build\n"
        keys("agora workspace read child a.txt", "hi")
        keys("agora workspace read gizmo notes.txt", "host")
        keys("agora workspace read gizmo ../token", "invalid workspace path")
        keys("agora source live-ls agora scripts/threads", "orchestrate.py")
        keys("agora thread plan operator", "Plan")
        # Any run may be driven, not only those the orchestrator created.
        keys("agora thread set operator --self-merge on && echo set-ok", "set-ok")
        keys("agora thread new --id x --repo kykeon --goal proj-goal.md --agent sh --workspace /x",
             "unsupported option --workspace")
        keys("agora group join agora-join://h:1/t", "unsupported command")
        keys("agora thread teardown child", "$ ")
        until("child teardown", lambda: not (runs / "child").exists())

        keys("agora workspace files child", "workspace unavailable")

        # Stop lets the guest exit, which checkpoints unsaved files.
        keys("echo v4 > last.txt", "$ ")
        cli("stop", "gizmo")
        assert (keep / "last.txt").read_text() == "v4\n", "exit checkpoint lost last.txt"
        assert (keep / "PLAN.md").is_file()

        start()
        keys("cat last.txt", "v4")
        cli("stop", "gizmo")
    except BaseException:
        for name in ("console.log", "supervisor.log", "durable-previous.log"):
            path = runs / "gizmo" / name
            if path.exists():
                print(f"--- {name}\n" + path.read_text(errors="replace")[-6000:])
        raise
    finally:
        run("tmux", "-L", socket, "kill-server", check=False)
        for t in ("gizmo", "operator", "child"):
            if (runs / t).exists():
                cli("teardown", t, check=False)
        # thread start ensured a maintenance service for this registry.
        run(AGORA, "service", "stop", check=False)

    # Teardown (closing it in C12) keeps the directory and frees the lease.
    assert not (runs / "gizmo").exists()
    assert (keep / "notes.txt").read_text() == "host\n"
    assert (keep / "skills/x/SKILL.md").is_file() and (keep / ".git").is_dir()
    assert run(AGORA, "group", "status").stdout.find("orchestrator") == -1

    # A member holds its own local lease without becoming coordinator.
    member = tmp / "member"
    (member / "group").mkdir(parents=True)
    (member / "group/state.json").write_text(json.dumps({"role": "member", "member": {
        "group": "g", "coordinator": "c", "coordinator_name": "c", "address": "h:1",
        "key": "k", "joined": 0}}))
    env["AGORA_HOME"] = str(member)
    r = cli("new", "--id", "gizmo", "--agent", "sh", "--workspace", keep, "--orchestrator", check=False)
    assert r.returncode == 0, r.stderr
    assert json.loads(run(AGORA, "group", "status", "--json").stdout)["orchestrators"] == {"local": "gizmo"}
    print("gizmo: all checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gizmo-", dir="/tmp") as tmp:
        main(Path(tmp).resolve())
