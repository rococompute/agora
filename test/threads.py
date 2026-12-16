"""Model-free acceptance test for Agora threads, including real Kykeon agent/CI VMs."""

import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

AGORA = Path(__file__).resolve().parents[1] / "agora"


def until(description, probe, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(0.15)
    raise AssertionError("timed out waiting for " + description)


def main(tmp):
    root = tmp / "registry"
    env = dict(
        os.environ,
        AGORA_HOME=str(root),
        KYKEON_JJ=os.environ.get("KYKEON_JJ", "0"),
        TERM="xterm-256color",
    )
    thread = "example"
    directory = root / "runtime" / thread
    socket = "test-thread-" + tmp.name
    session = "operator"

    def run(*argv):
        return subprocess.check_output(argv, env=env, text=True)

    def cli(*args):
        return run(AGORA, "thread", *args)

    def status():
        return json.loads((directory / "thread.json").read_text())

    def keys(command):
        run(
            "tmux",
            "-L",
            socket,
            "send-keys",
            "-t",
            session,
            "-l",
            command,
            ";",
            "send-keys",
            "-t",
            session,
            "Enter",
        )

    def wait_log(text):
        until(
            text,
            lambda: (
                (directory / "console.log").exists()
                and text in (directory / "console.log").read_text(errors="replace")
            ),
        )

    def land(number, state):
        keys(f'land --title "Change {number}" "checked"')
        wait_log(f"land/{number} ci")
        until(
            f"land/{number} {state}",
            lambda: (
                len(status()["landings"]) >= number
                and status()["landings"][number - 1]["state"] == state
            ),
            seconds=300,
        )
        keys(f"land --status {number}")
        wait_log(f"{number} {state} ")

    repo = tmp / "seed"
    run("git", "init", "-q", repo)
    (repo / "test.sh").write_text("echo CI-verification\nexit 0\n")
    run("git", "-C", repo, "add", ".")
    run(
        "git",
        "-C",
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=test@localhost",
        "commit",
        "-qm",
        "seed",
    )
    goal = tmp / "goal"
    goal.write_text("Implement the sample change.")
    gremlin = run(AGORA, "gremlin", "new", "--repo", repo, "--goal", goal).strip()
    assert gremlin.startswith("gremlin-")
    initial = json.loads(cli("status", gremlin))
    assert initial["agent"] == "gremlin" and initial["browserEnabled"]
    cli("teardown", gremlin)
    for flags in (["--no-browser"], ["--untrusted-provider", "--disclose", "test.sh"]):
        name = cli("new", "--agent", "gremlin", "--repo", repo, "--goal", goal, *flags).strip()
        assert json.loads(cli("status", name))["browserEnabled"] is False
        cli("teardown", name)
    cli(
        "new",
        "--id",
        thread,
        "--repo",
        repo,
        "--goal",
        goal,
        "--agent",
        "sh",
        "--ci",
        "sh test.sh",
    )
    try:
        assert status()["self_merge"] is True
        cli("set", thread, "--self-merge", "off")
        cli("start", thread)
        run(
            "tmux",
            "-L",
            socket,
            "new-session",
            "-d",
            "-s",
            session,
            "-x",
            "110",
            "-y",
            "35",
            str(AGORA),
            "thread",
            "attach",
            thread,
        )
        wait_log("$ ")
        keys('plan add "Implement"')
        until("guest plan update", lambda: "1. Implement" in cli("plan", thread))
        keys("echo first > feature")
        keys('land --title "First" "checked"')
        wait_log("land/1 ci")
        until(
            "land/1 pending",
            lambda: status()["landings"][0]["state"] == "pending",
            seconds=300,
        )
        keys("land --status 1")
        wait_log("1 pending ")
        assert "first" in json.loads(cli("pending", thread, "--json"))[0]["diff"]
        cli("set", thread, "--self-merge", "on")
        assert len(json.loads(cli("pending", thread, "--json"))) == 1
        keys("echo second > feature")
        land(2, "pending")  # child cannot auto-merge its pending parent
        cli("merge", thread, "1")
        cli("reject", thread, "2", "Please keep first")
        keys("land --status 2")
        wait_log("Please keep first")
        keys("echo preserved > local")
        keys('land --title "Stale" "checked"')
        wait_log("stale base")
        keys("land --refresh")
        land(3, "merged")
        assert (
            run("git", "-C", directory / "repo", "show", "main:local").strip()
            == "preserved"
        )
        assert (
            run("git", "-C", directory / "repo", "show", "main:feature").strip()
            == "first"
        )
        keys("echo 'exit 1' > test.sh")
        land(4, "failed")
        assert not run(
            "git", "-C", directory / "repo", "branch", "--list", "land/4"
        ).strip()
        # Simulate a dead VM terminal without changing desired state.
        name = "thread-" + hashlib.sha256(os.fsencode(directory)).hexdigest()[:20]
        run("tmux", "-L", name, "kill-session", "-t", "agent")
        until("previous screen", lambda: (directory / "durable-previous.log").exists())
        wait_log("$ ")
        until(
            "operator reattached",
            lambda: run("tmux", "-L", name, "list-clients").strip(),
        )
        keys("plan done 1")
        until("plan survives restart", lambda: "[x] 1." in cli("plan", thread))
        keys('thread done "Complete after restart"')
        until(
            "thread completion",
            lambda: status().get("summary") == "Complete after restart",
        )
        assert cli("plan", thread).startswith("# Done\n")
        assert "thread  example  finished" in run(AGORA, "ls")
        old_token = (directory / "token").read_text()
        cli("start", thread)
        until(
            "fresh follow-up session",
            lambda: (directory / "token").read_text() != old_token,
        )
        until(
            "replacement console",
            lambda: (
                (directory / "durable-previous.log").is_file()
                and "Complete after restart"
                in (directory / "durable-previous.log").read_text(errors="replace")
            ),
        )
        wait_log("$ ")
        assert "[x] 1." in cli("plan", thread)
        assert cli("plan", thread).startswith("# Plan\n")
        cli("stop", thread)
    finally:
        subprocess.run(
            ["tmux", "-L", socket, "kill-server"], check=False, capture_output=True
        )
        cli("teardown", thread)
        run(AGORA, "service", "stop")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="threads-", dir="/tmp") as tmp:
        main(Path(tmp).resolve())
    print(
        "Thread guest, CI, review, stale refresh, restart and operator terminal passed."
    )
