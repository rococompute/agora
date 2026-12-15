#!/usr/bin/env python3
"""Desktop control contract: singleton ensure, retained catalog, read-only logs.
No coding agents, model calls, or VMs are started.
"""
import fcntl
import json
import shutil
import os
from pathlib import Path
import subprocess
import time

here = Path(__file__).resolve().parents[1]
directory = (here / ".agora").resolve() / f"desktop-{time.time_ns()}"
directory.mkdir(parents=True, mode=0o700)
env = dict(os.environ, AGORA_HOME=str(directory / "state"))
passed = []
observer = None
stream_observers = []

def command(*args, cwd=here):
    return subprocess.check_output(list(map(str, args)), cwd=cwd, env=env, text=True)
def cli(*args):
    return command(here / "agora", *args)
def check(label, condition):
    assert condition, label
    passed.append(label)
    print("ok " + label, flush=True)
def wait(predicate):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        if predicate(): return
        time.sleep(.1)
    raise AssertionError("timeout; inspect " + str(directory))

try:
    seed = directory / "seed"
    seed.mkdir()
    (seed / "README.md").write_text("Desktop fixture.\n")
    goal = directory / "GOAL.md"
    goal.write_text("Preserve README.md.\n\nKeep history visible.\n")
    command("git", "init", "-q", cwd=seed)
    command("git", "add", ".", cwd=seed)
    command("git", "-c", "user.name=Agora", "-c", "user.email=agora@localhost", "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture", cwd=seed)
    cli("init")
    cli("market", "create", "retained", "--disposable-agents", "--repo", seed, "--goal", goal, "--participant", "alpha=sh", "--participant", "beta=sh")
    processes = [subprocess.Popen([here / "agora", "service", "ensure", "--json"], cwd=here, env=env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(6)]
    values = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=35)
        assert process.returncode == 0, stderr
        values.append(json.loads(stdout))
    check("concurrent ensure creates exactly one service", sum(v["disposition"] == "created" for v in values) == 1)
    check("every ensure returns the same state directory", all(v["root"] == env["AGORA_HOME"] and v["service"]["running"] for v in values))
    service = directory / "state/service.json"
    pid = json.loads(service.read_text())["pid"]
    again = json.loads(cli("service", "ensure", "--json"))
    check("repeated ensure reuses the live process", again["disposition"] == "existing" and json.loads(service.read_text())["pid"] == pid)
    runs = again["runs"]
    check("catalog includes retained runs and all participant profiles", runs[0]["id"] == "retained" and [p["name"] for p in runs[0]["participants"]] == ["alpha", "beta"])
    runtime = directory / "state/runtime/retained"
    def placement_hosts():
        snapshot = json.loads(cli("service", "snapshot", "--json"))
        return {member["name"]: member.get("remoteHost") for member in snapshot["runs"][0]["participants"]}
    with (runtime / "participants/alpha/placement.json").open("w") as alpha, \
            (runtime / "participants/beta/placement.json").open("w") as beta:
        for lease, host in [(alpha, "runner-one"), (beta, "runner-two")]:
            fcntl.lockf(lease, fcntl.LOCK_EX)
            print(json.dumps({"remoteHost":host}), file=lease, flush=True)
        check("simultaneous runners keep independent identities",
              placement_hosts() == {"alpha":"runner-one", "beta":"runner-two"})
    check("a finished remote guest clears its placement", placement_hosts() == {"alpha":None, "beta":None})
    cli("thread", "new", "--id", "remote-thread", "--agent", "sh", "--repo", seed, "--goal", goal)
    participant = runtime.parent / "remote-thread/participants/sh"
    participant.mkdir(parents=True)
    def thread_host():
        runs = json.loads(cli("service", "snapshot", "--json"))["runs"]
        return next(run for run in runs if run["id"] == "remote-thread")["participants"][0]["remoteHost"]
    with (participant / "placement.json").open("w") as placement:
        fcntl.lockf(placement, fcntl.LOCK_EX)
        print(json.dumps({"state": "waiting"}), file=placement, flush=True)
        check("a queued thread has no remote host", thread_host() is None)
        placement.seek(0)
        placement.truncate()
        print(json.dumps({"remoteHost": "windows-runner"}), file=placement, flush=True)
        check("a live thread exposes its actual runner", thread_host() == "windows-runner")
    check("a released thread placement clears its remote host", thread_host() is None)
    browser_dir = runtime / "participants/alpha/browsers"
    browser_dir.mkdir(exist_ok=True)
    session = "ab" * 16
    (browser_dir / (session + ".log")).write_text("2026-12-08T06:29:20Z Browser launcher started\n")
    def stopped_sessions():
        snapshot = json.loads(cli("service", "snapshot", "--json"))
        return snapshot["runs"][0]["participants"][0]["stoppedBrowsers"]
    lease = browser_dir / (session + ".viewer-lease")
    access = {"mode": "devtools", "viewerURL": "http://127.0.0.1:8123/" + session,
              "devtoolsURL": "http://127.0.0.1:8124"}
    (browser_dir / (session + ".access.json")).write_text(json.dumps(access))
    def host_endpoints():
        snapshot = json.loads(cli("service", "snapshot", "--json"))
        return snapshot["runs"][0]["participants"][0]["browserAccess"]
    with lease.open("xb") as owner:
        fcntl.lockf(owner, fcntl.LOCK_EX)
        check("local browser endpoints are discoverable", host_endpoints() == {session: access})
        check("a live viewer can be restored", session not in stopped_sessions())
    check("a released viewer lease retires a tab even without a launcher exit", session in stopped_sessions())
    check("a dead lease hides stale debugger endpoints", host_endpoints() == {})
    lease.unlink()
    (browser_dir / (session + ".html")).write_text("<body>Browser session ended</body>")
    check("a previously ended viewer is retired on first snapshot", session in stopped_sessions())
    plan = runtime / "plan.md"
    check("native Markdown plan preserves Market disclosure blocks", plan.exists() and "Preserve README.md." in plan.read_text() and "<details>" in plan.read_text() and "<summary>Details</summary>" in plan.read_text())
    token = (runtime / "participants/alpha/workspace-token").read_text()
    check("desktop catalog does not expose workspace capabilities", token not in json.dumps(again))
    check("prepared historical markets are not started by ensure", runs[0]["state"] == ["prepared"] and not list((runtime / "processes").glob("*.json")))
    log = runtime / "logs/worker-alpha.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("first observation\n")
    target = directory / "observer.log"
    with target.open("wb") as output:
        observer = subprocess.Popen([here / "agora", "participant", "watch", "retained", "alpha"], cwd=here, env=env,
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        wait(lambda: "first observation" in target.read_text())
        with log.open("a") as stream: stream.write("second observation\n")
        wait(lambda: "second observation" in target.read_text())
        check("observer follows output without starting a participant", not list((runtime / "processes").glob("*.json")))
        log.rename(log.with_suffix(".old"))
        log.write_text("replacement output\n")
        wait(lambda: "replacement output" in target.read_text())
        check("observer reattaches to a replaced log", True)
        observer.terminate(); observer.wait(timeout=5); observer = None
    node_log = runtime / "net/alpha/node.log"
    node_log.write_text("MARKET_COORDINATOR_ONLY\n")
    log.write_text("CODING_AGENT_ONLY\n")
    for flag, expected, excluded in [("--agent", "CODING_AGENT_ONLY", "MARKET_COORDINATOR_ONLY"),
                                     ("--node", "MARKET_COORDINATOR_ONLY", "CODING_AGENT_ONLY")]:
        path = directory / (flag[2:] + ".log")
        with path.open("wb") as output:
            process = subprocess.Popen([here / "agora", "participant", "watch", "retained", "alpha", flag], cwd=here, env=env,
                                       stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        stream_observers.append(process)
        wait(lambda: expected in path.read_text())
        check(flag + " isolates the requested output stream", excluded not in path.read_text())
        process.terminate(); process.wait(timeout=5)
        stream_observers.remove(process)
    check("closing an observer leaves the service running", json.loads(cli("service", "snapshot", "--json"))["service"]["running"])
    cli("service", "stop")
    check("snapshot observes a stopped service without restarting it", not json.loads(cli("service", "snapshot", "--json"))["service"]["running"])
finally:
    if observer is not None:
        observer.terminate(); observer.wait(timeout=5)
    for process in stream_observers:
        process.terminate(); process.wait(timeout=5)
    subprocess.run([here / "agora", "service", "stop"], cwd=here, env=env, stdout=subprocess.DEVNULL)
    (directory / "report.json").write_text(json.dumps({"passed": passed, "model_calls": 0}, indent=2) + "\n")
    print(f"Saved {directory / 'report.json'}", flush=True)

# Every check passed (a failure raises above and keeps the directory to
# inspect), so its fixtures and logs are not needed.
shutil.rmtree(directory)
print(f"Removed {directory}: every check passed", flush=True)
