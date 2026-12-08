#!/usr/bin/env python3
"""Model-free continuation test: real Pantheon, Irmin and Kykeon shell VMs.

Fixture-only shims emit terminal records from the six coding-agent protocols.
No actual model CLI or provider is called. Fixtures/logs go to .agora/ and
are removed when every check passes.
"""
import json
import shutil
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

here = Path(__file__).resolve().parents[1]
directory = here / ".agora" / f"continuation-{time.time_ns()}"
directory.mkdir(parents=True, mode=0o700)
env = dict(os.environ, AGORA_HOME=str(directory / "state"))
passed = []
active = None

def command(*args, cwd=here, ok=True, timeout=90):
    result = subprocess.run(list(map(str, args)), cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    with (directory / "commands.log").open("a") as log:
        log.write(f"{args!r}: {result.returncode}\n{result.stdout}\n")
    if ok and result.returncode:
        raise AssertionError(result.stdout)
    return result

def cli(*args, **kw):
    return command(here / "agora", *args, **kw)

def check(label, condition):
    assert condition, label
    passed.append(label)
    print(f"ok {label}", flush=True)

def wait(predicate, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.2)
    raise AssertionError(f"timed out; inspect {directory}")

def records(provider, *, failed=True, permanent=False):
    message = "429 insufficient_quota: billing quota exhausted" if permanent else "503 Service unavailable: connection reset"
    if provider == "codex":
        return [{"type": "turn.failed", "error": {"message": message}}] if failed else [{"type": "turn.completed"}]
    if provider == "claude":
        return [{"type": "result", "is_error": failed, "errors": [message] if failed else [], "result": "Error: 503 task prose"}]
    if provider == "pi":
        return [{"type": "message_end", "message": {"role": "assistant", "stopReason": "error" if failed else "stop", "errorMessage": message}},
                {"type": "agent_settled", "aborted": False}]
    if provider == "opencode":
        return [{"type": "error", "sessionID": "ses_fixture", "error": {"name": "APIError", "data": {"message": message,
                    "statusCode": 429 if permanent else 503, "isRetryable": True}}}] if failed else [
                {"type": "text", "part": {"text": "Error: 503 task prose"}}, {"type": "step_finish", "part": {"reason": "stop"}}]
    return ["Error: " + message] if failed else ["Error: 503 mentioned as task prose; completed normally"]

def emit(items):
    return "; ".join("printf '%s\\n' " + shlex.quote(x if isinstance(x, str) else json.dumps(x)) for x in items)

try:
    seed = directory / "seed"
    seed.mkdir()
    (seed / "README.md").write_text("Synthetic network recovery fixture.\n")
    goal = directory / "GOAL.md"
    goal.write_text("Preserve README.md.\n")
    command("git", "init", "-q", cwd=seed)
    command("git", "add", ".", cwd=seed)
    command("git", "-c", "user.name=Agora", "-c", "user.email=agora@localhost", "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture", cwd=seed)
    cli("init")
    cli("service", "start")
    cases = [(p, "transient") for p in ("claude", "codex", "grok", "muse", "pi", "opencode")]
    cases += [("pi", "permanent"), ("codex", "quiet")]
    for provider, mode in cases:
        market = f"{provider}-{mode}"
        cli("market", "create", market, "--disposable-agents", "--repo", seed, "--goal", goal, "--participant", f"agent={provider}")
        runtime = directory / "state/runtime" / market
        launch = runtime / "launch.json"
        config = json.loads(launch.read_text())
        original = str(Path(config["kykeon"]) / "scripts/agent.sh")
        shim = directory / market
        (shim / "scripts").mkdir(parents=True)
        first = "echo checkpoint > progress.txt; " + emit(records(provider, permanent=mode == "permanent")) + "; exit 1"
        if mode == "quiet":
            first = "echo checkpoint > progress.txt; sleep 15"
        second = "test -f progress.txt && test -f .agora-worker/previous-turn.txt && echo resumed > resumed.txt; " + emit(records(provider, failed=False))
        implementation = shim / "scripts/provider.py"
        implementation.write_text(
            "import json, os, sys\nfrom pathlib import Path\n" +
            f"folder = Path({str(shim)!r})\n" +
            "counter = folder/'attempts'\nn = int(counter.read_text())+1 if counter.exists() else 1\ncounter.write_text(str(n))\n" +
            "end = sys.argv.index('--')\n(folder/f'args-{n}.json').write_text(json.dumps(sys.argv[end+1:]))\n" +
            f"payload = {first!r} if n == 1 else {second!r}\n" +
            "options = [v for v in sys.argv[2:end] if v != '--turn-tui']\n"
            f"os.execv('/bin/sh', ['sh', {original!r}, 'sh', *options, '--', '-c', payload])\n")
        (shim / "scripts/agent.sh").write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " + shlex.quote(str(implementation)) + ' "$@"\n')
        config["kykeon"] = str(shim)
        launch.write_text(json.dumps(config))
        active = market
        cli("market", "start", market)
        participant = runtime / "participants/agent"
        worker_receipt = runtime / "processes/worker-agent.json"
        node_pid = json.loads((runtime / "processes/node-agent.json").read_text())["pid"]
        def stopped():
            return json.loads(worker_receipt.read_text()).get("state") == "exited"
        if mode == "transient":
            def resumed():
                r = cli("workspace", "read", market, "agent", "resumed.txt", ok=False)
                return r.returncode == 0 and r.stdout.strip() == "resumed"
            wait(resumed)
            wait(stopped)
            args = json.loads((shim / "args-2.json").read_text())
            check(f"{provider}: service sends Continue after terminal network error", args[-1].startswith("Continue."))
            check(f"{provider}: restores original files and previous-turn context", resumed())
            recorded = json.loads((participant / "continuation.json").read_text())
            current = json.loads((participant / "request.json").read_text())
            check(f"{provider}: stays on the same claimed request", recorded["request"] == current["id"])
            check(f"{provider}: leaves healthy coordinator alone", json.loads((runtime / "processes/node-agent.json").read_text())["pid"] == node_pid)
            time.sleep(3)
            check(f"{provider}: successful/idle output does not cause another nudge", (shim / "attempts").read_text() == "2")
        elif mode == "permanent":
            wait(stopped)
            time.sleep(3)
            check("permanent quota/billing error stays stopped", (shim / "attempts").read_text() == "1" and not (participant / "continuation.json").exists())
        else:
            wait(lambda: (shim / "attempts").exists())
            worker = json.loads(worker_receipt.read_text())["pid"]
            time.sleep(3)
            check("live quiet agent is never nudged", (shim / "attempts").read_text() == "1" and json.loads(worker_receipt.read_text())["pid"] == worker and not (participant / "continuation.json").exists())
        cli("market", "stop", market)
        active = None
finally:
    cli("service", "stop", ok=False)
    if active:
        cli("market", "stop", active, ok=False)
    (directory / "report.json").write_text(json.dumps({"passed": passed, "model_calls": 0}, indent=2) + "\n")
    print(f"Saved {directory / 'report.json'}", flush=True)

# Every check passed (a failure raises above and keeps the directory to
# inspect), so its fixtures and logs are not needed.
shutil.rmtree(directory)
print(f"Removed {directory}: every check passed", flush=True)
