#!/usr/bin/env python3
"""Crash recovery with real native Pantheon processes; no model calls.

Fixtures, receipts and restart evidence go to .agora/maintenance-*; they are
removed when every check passes and kept when one fails.
"""
import json
import shutil
import os
from pathlib import Path
import re
import signal
import shlex
import subprocess
import sys
import time

here = Path(__file__).resolve().parents[1]
directory = here / ".agora" / f"maintenance-{time.time_ns()}"
directory.mkdir(parents=True, mode=0o700)
env = dict(os.environ, AGORA_HOME=str(directory / "state"))
runtime = directory / "state/runtime/calc"
passed = []

def command(*args, cwd=here, ok=True, timeout=90):
    result = subprocess.run(list(map(str, args)), cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    with (directory / "commands.log").open("a") as log:
        log.write(f"{args!r}: {result.returncode}\n{result.stdout}\n")
    if ok and result.returncode:
        raise AssertionError(result.stdout)
    return result

def cli(*args, **kwargs):
    return command(here / "agora", *args, **kwargs)

def check(label, condition):
    assert condition, label
    passed.append(label)
    print(f"ok {label}", flush=True)

def wait(predicate, timeout=25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.2)
    raise AssertionError("condition did not become true; inspect " + str(directory))

def receipt(role):
    return json.loads((runtime / "processes" / f"{role}.json").read_text())

def replaced(role, old, *, running=True):
    try:
        current = receipt(role)
        return current["pid"] > 1 and current["pid"] != old and "child" in current and (not running or current["state"] == "running")
    except (FileNotFoundError, KeyError):
        return False

def snapshot():
    return {r: receipt(r)["pid"] for r in ("workspace", "node-sh-1", "node-sh-2")}

started = False
active_market = "calc"
try:
    seed = directory / "seed"
    seed.mkdir()
    (seed / "README.md").write_text("No model calls in this crash fixture.\n")
    goal = directory / "GOAL.md"
    goal.write_text("Preserve README.md.\n")
    command("git", "init", "-q", cwd=seed)
    command("git", "add", ".", cwd=seed)
    command("git", "-c", "user.name=Agora", "-c", "user.email=agora@localhost",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture", cwd=seed)
    cli("init")
    cli("market", "create", "calc", "--disposable-agents", "--repo", seed, "--goal", goal,
        "--participant", "sh-1=sh", "--participant", "sh-2=sh")
    started = True
    cli("market", "start", "calc", "--no-agents")
    wait(lambda: "\navailable\n" in cli("status", "calc").stdout)
    initial = snapshot()
    original_keys = {n: (runtime / "net" / n / "key.json").read_bytes() for n in ("sh-1", "sh-2")}
    cli("service", "start")
    wait(lambda: "maintenance: running" in cli("service", "status").stdout)
    check("service singleton refuses duplicate start", cli("service", "start", ok=False).returncode != 0)
    time.sleep(2)
    check("healthy processes are left in place", snapshot() == initial)
    check("legacy inbox is observed without spawning a duplicate", not (runtime / "processes/inbox.json").exists())

    # Kill the native child, retaining its supervisor to record its status.
    os.kill(receipt("node-sh-1")["child"], signal.SIGKILL)
    wait(lambda: replaced("node-sh-1", initial["node-sh-1"]))
    check("crashed coordinator is replaced individually", receipt("node-sh-2")["pid"] == initial["node-sh-2"])
    check("coordinator recovery preserves keys", all((runtime / "net" / n / "key.json").read_bytes() == data for n, data in original_keys.items()))
    wait(lambda: "\navailable\n" in cli("status", "calc").stdout)
    check("market is observable after coordinator recovery", True)

    old = receipt("workspace")["pid"]
    os.kill(receipt("workspace")["child"], signal.SIGKILL)
    wait(lambda: replaced("workspace", old))
    check("workspace process recovers separately", receipt("node-sh-2")["pid"] == initial["node-sh-2"])
    check("Irmin workspace survives service crash", "README.md" in cli("workspace", "files", "calc", "sh-1").stdout)

    inbox_pid = int((runtime / "net/.standalone/pids/inbox.pid").read_text())
    os.kill(inbox_pid, signal.SIGKILL)
    wait(lambda: (runtime / "processes/inbox.json").exists() and replaced("inbox", inbox_pid))
    check("inbox recovers using its existing configuration", True)

    # Losing the supervisor must not leave the native child and launch a twin.
    old = receipt("node-sh-1")
    os.kill(old["pid"], signal.SIGKILL)
    wait(lambda: replaced("node-sh-1", old["pid"]))
    check("lost supervisor's orphan is cleaned before replacement", subprocess.run(
        ["ps", "-p", str(old["child"]), "-o", "args="], capture_output=True).returncode != 0)

    stable = snapshot()
    cli("service", "stop")
    check("stopping maintenance leaves markets running", snapshot() == stable)
    cli("service", "start")
    wait(lambda: "maintenance: running" in cli("service", "status").stdout)
    time.sleep(2)
    check("service restart adopts healthy processes", snapshot() == stable)
    attempts = json.loads((runtime / "restarts/node-sh-1.json").read_text())["attempts"]
    check("restart accounting survives service restart", attempts == 2)

    retry = runtime / "restarts/node-sh-1.json"
    retry.write_text(json.dumps({"attempts": 5, "due": 0}))
    old = receipt("node-sh-1")
    os.kill(old["child"], signal.SIGKILL)
    wait(lambda: replaced("node-sh-1", old["pid"]))
    check("a node with five prior attempts recovers again", json.loads(retry.read_text())["attempts"] == 6)

    cli("market", "stop", "calc")
    started = False
    time.sleep(2)
    cli("service", "once", "calc")
    check("intentional market stop is not resurrected", not list((runtime / "processes").glob("*.json")))

    # Teardown: everything of the market ends (including what lost its
    # supervisor), its records and files go, and maintenance, still running,
    # restarts nothing.
    cli("market", "create", "gone", "--disposable-agents", "--repo", seed, "--goal", goal,
        "--participant", "sh-1=sh", "--participant", "sh-2=sh")
    started, active_market = True, "gone"
    gone = directory / "state/runtime/gone"
    cli("market", "start", "gone", "--no-agents")
    wait(lambda: "\navailable\n" in cli("status", "gone").stdout)
    stray = subprocess.Popen(["/bin/sh", "-c", "sleep 300; :", str(gone / "participants/sh-1/durable")],
                             start_new_session=True)
    session = f"agora-teardown-test-{os.getpid()}"
    subprocess.run(["tmux", "-L", "agora", "new-session", "-d", "-s", session,
                    f"sh -c 'sleep 300; :' {gone}/participants/sh-2/durable"], check=True)
    def named(path):
        ps = subprocess.run(["ps", "-axww", "-o", "args="], capture_output=True, text=True).stdout
        return [line for line in ps.splitlines() if str(path) + "/" in line]
    check("a teardown fixture is running", named(gone) and (gone / "processes/node-sh-1.json").exists())
    out = cli("market", "teardown", "gone").stdout
    started = False
    check("teardown reports what it ended", "gone: torn down" in out and session in out and "sh " + str(stray.pid) in out)
    check("teardown leaves no process of the market", not named(gone) and stray.wait(timeout=5) is not None)
    check("teardown ends the market's tmux sessions", subprocess.run(
        ["tmux", "-L", "agora", "has-session", "-t", "=" + session], capture_output=True).returncode != 0)
    check("teardown removes the market's files", not gone.exists())
    catalog = json.loads(cli("service", "snapshot", "--json").stdout)
    check("teardown removes the market from the catalog", "gone" not in [r["id"] for r in catalog["runs"]])
    check("teardown removes the workspace history", cli("workspace", "files", "gone", "sh-1", ok=False).stdout.strip() == "")
    time.sleep(3)
    cli("service", "once")
    check("maintenance restarts nothing of a torn-down market", not gone.exists())
    again = cli("market", "teardown", "gone", ok=False)
    check("a second teardown says there is no such market", again.returncode != 0 and "no market gone" in again.stdout)
    check("other markets are untouched", (runtime / "launch.json").exists() and "calc" in [r["id"] for r in catalog["runs"]])
    active_market = "calc"

    if "--vm" in sys.argv:
        # A fixture-only provider shim boots actual shell unikernels rather
        # than any model. The production worker/recovery path is unchanged.
        # Fresh market: standalone intentionally clears inboxes on a full
        # stop/start. Crash maintenance never invokes that full setup path.
        active_market = "vm-calc"
        cli("market", "create", active_market, "--disposable-agents", "--repo", seed, "--goal", goal,
            "--participant", "sh-1=codex", "--participant", "sh-2=codex")
        runtime = directory / "state/runtime" / active_market
        config_path = runtime / "launch.json"
        config = json.loads(config_path.read_text())
        original_kykeon = config["kykeon"]
        fake = directory / "shell-provider"
        (fake / "scripts").mkdir(parents=True)
        launcher = fake / "scripts/agent.sh"
        shim = fake / "scripts/shell-provider.py"
        shim.write_text(
            "import os, sys\nfrom pathlib import Path\n" +
            f"counter = Path({str(fake / 'attempts')!r})\n" +
            "n = int(counter.read_text()) + 1 if counter.exists() else 1\n" +
            "counter.write_text(str(n))\n" +
            "payload = ('echo checkpoint > recovered.txt; cksum recovered.txt > digest.txt; sleep 15' if n == 1 " +
            "else 'cat recovered.txt; echo resumed > resumed.txt; cksum resumed.txt; exit 7')\n" +
            "end = sys.argv.index('--')\n" +
            f"os.execv('/bin/sh', ['sh', {str(Path(original_kykeon) / 'scripts/agent.sh')!r}, " +
            "'sh', *sys.argv[2:end], '--', '-c', payload])\n")
        launcher.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " + shlex.quote(str(shim)) + ' "$@"\n')
        launcher.chmod(0o700)
        config["kykeon"] = str(fake)
        config_path.write_text(json.dumps(config))
        started = True
        cli("market", "start", active_market)
        before = snapshot()
        selected = {}
        def leader_selected():
            status = cli("status", active_market).stdout
            match = re.search(r"^height \d+\s+term \d+\s+leader (\S+)", status, re.MULTILINE)
            if match and match.group(1) in ("sh-1", "sh-2"):
                selected["participant"] = match.group(1)
                return True
            return False
        wait(leader_selected)
        participant = selected["participant"]
        worker_role = "worker-" + participant
        worker = receipt(worker_role)["pid"]

        def contains(path, text):
            result = cli("workspace", "read", active_market, participant, path, ok=False)
            return result.returncode == 0 and result.stdout.strip() == text

        wait(lambda: contains("recovered.txt", "checkpoint"), timeout=180)
        guest = receipt("guest-" + participant)
        os.killpg(guest["pid"], signal.SIGKILL)
        wait(lambda: replaced(worker_role, worker, running=False), timeout=40)
        check("VM crash restarts its worker without restarting coordinators", snapshot() == before)
        wait(lambda: contains("resumed.txt", "resumed"), timeout=180)
        check("replacement VM restores the claimed request's Irmin checkpoint", contains("recovered.txt", "checkpoint"))
        check("recovery booted actual shell VMs without models", int((fake / "attempts").read_text()) >= 2)
        cli("market", "stop", active_market)
        started = False
finally:
    cli("service", "stop", ok=False)
    if started:
        cli("market", "stop", active_market, ok=False)
    (directory / "report.json").write_text(json.dumps({"passed": passed, "model_calls": 0}, indent=2) + "\n")
    print(f"Saved {directory / 'report.json'}", flush=True)

# Every check passed (a failure raises above and keeps the directory to
# inspect), so its fixtures and logs are not needed.
shutil.rmtree(directory)
print(f"Removed {directory}: every check passed", flush=True)
