#!/usr/bin/env python3
"""Model-free integration: real Pantheon nodes, Irmin and Kykeon/HVF guests.

Requires built sibling repositories and the normal local solo5-vmnet service.
All fixtures and logs are retained under ignored .agora/validation-*.
"""
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import time

here = Path(__file__).resolve().parents[1]
directory = here / ".agora" / f"validation-{time.time_ns()}"
directory.mkdir(parents=True, mode=0o700)
env = dict(os.environ, AGORA_HOME=str(directory / "state"),
           AGORA_HOST=str(here / "_build/default/bin/host.exe"))
results = []

def command(*args, ok=True, cwd=here, timeout=90):
    result = subprocess.run(list(map(str, args)), cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    with (directory / "commands.log").open("a") as log:
        log.write(f"{args[0]} {args[1:]} -> {result.returncode}\n{result.stdout}\n")
    if ok and result.returncode:
        raise AssertionError(result.stdout)
    return result

def cli(*args, **kwargs):
    return command(here / "agora", *args, **kwargs)

def check(label, condition):
    assert condition, label
    results.append(label)
    print(f"ok {label}", flush=True)

def fields(values):
    values = [v.encode() if isinstance(v, str) else v for v in values]
    return struct.pack("!I", len(values)) + b"".join(struct.pack("!I", len(v)) + v for v in values)

def receive(stream, size):
    result = b""
    while len(result) < size:
        part = stream.recv(size-len(result))
        assert part, "truncated response"
        result += part
    return result

def rpc(port, values):
    payload = fields(values)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as stream:
        # Deliberate fragmented framing exercises exact reads.
        frame = struct.pack("!I", len(payload)) + payload
        for start in range(0, len(frame), 3):
            stream.sendall(frame[start:start+3])
        data = receive(stream, struct.unpack("!I", receive(stream, 4))[0])
    count, = struct.unpack_from("!I", data)
    offset, output = 4, []
    for _ in range(count):
        size, = struct.unpack_from("!I", data, offset)
        offset += 4
        output.append(data[offset:offset+size])
        offset += size
    assert offset == len(data)
    return output

started = []
try:
    seed = directory / "seed"
    seed.mkdir()
    (seed / "README.md").write_text("A model-free Agora fixture.\n")
    (seed / "test.sh").write_text("#!/bin/sh\nset -eu\ntest -f README.md\n")
    goal = directory / "GOAL.md"
    goal.write_text("Review README.md and preserve its contents.\n")
    command("git", "init", "-q", cwd=seed)
    command("git", "add", ".", cwd=seed)
    command("git", "-c", "user.name=Agora", "-c", "user.email=agora@localhost",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture", cwd=seed)
    cli("init")
    for market in ("alpha", "beta"):
        args = ["market", "create", market, "--repo", seed, "--goal", goal, "--ci", "sh test.sh"]
        for i in range(1, 5):
            args += ["--participant", f"sh-{i}=sh"]
        result = cli(*args)
        check(f"Soma persists and reports prepared market {market}", f"{market}: prepared" in result.stdout)
    runtime = directory / "state" / "runtime"
    plans = [json.loads((runtime / m / "ports.json").read_text()) for m in ("alpha", "beta")]
    ports = [p for j in plans for p in list(range(j["base"], j["base"]+j["count"]))+j["extra"]]
    check("unstarted markets reserve distinct native and service ports", len(set(ports)) == len(ports))
    for market in ("alpha", "beta"):
        started.append(market)
        cli("market", "start", market, "--no-agents")
    for market in started:
        available = False
        for _ in range(15):
            available = "\navailable\n" in cli("status", market).stdout
            if available:
                break
            time.sleep(1)
        check(f"real Pantheon committed status is observable for {market}", available)
    launch = json.loads((runtime / "alpha" / "launch.json").read_text())
    rejected = rpc(launch["rpc_port"], ["fetch", "wrong-token"])
    check("workspace service rejects an invalid capability", rejected[0] == b"error")
    token = (runtime / "alpha" / "participants" / "sh-1" / "workspace-token").read_text()
    fetched = rpc(launch["rpc_port"], ["fetch", token])
    check("fragmented authenticated snapshot transfer succeeds", fetched[0] == b"ok" and b"README.md" in fetched[1])
    cli("participant", "exec", "alpha", "sh-1",
        "echo from-guest > guest.txt; cksum guest.txt > digest.txt; cat digest.txt; printf pipe-input | cksum > pipe.txt; cksum < guest.txt > redirected.txt", timeout=450)
    check("real Kykeon guest writes persist in Irmin", cli("workspace", "read", "alpha", "sh-1", "guest.txt").stdout.strip() == "from-guest")
    check("guest delegates a real OSH command", "OSH command result" in cli("workspace", "history", "alpha", "sh-1").stdout)
    check("delegated command output returns to the guest VFS", "guest.txt" in cli("workspace", "read", "alpha", "sh-1", "digest.txt").stdout)
    expected = subprocess.run(["cksum"], input="pipe-input", text=True, capture_output=True, check=True).stdout.strip()
    check("delegated command preserves piped stdin once", cli("workspace", "read", "alpha", "sh-1", "pipe.txt").stdout.strip() == expected)
    expected = subprocess.run(["cksum"], input="from-guest\n", text=True, capture_output=True, check=True).stdout.strip()
    check("delegated command preserves redirected stdin once", cli("workspace", "read", "alpha", "sh-1", "redirected.txt").stdout.strip() == expected)
    cli("participant", "exec", "alpha", "sh-1", "cat guest.txt; echo continued >> guest.txt", timeout=450)
    check("new VM restores and extends the prior Irmin workspace", cli("workspace", "read", "alpha", "sh-1", "guest.txt").stdout.strip() == "from-guest\ncontinued")
    check("other participant cannot see the guest file", cli("workspace", "read", "alpha", "sh-2", "guest.txt", ok=False).returncode != 0)
    check("other market cannot see the guest file", cli("workspace", "read", "beta", "sh-1", "guest.txt", ok=False).returncode != 0)
    cli("workspace", "shell", "alpha", "sh-2", "echo parsed-by-osh > parser.txt")
    check("upstream OSH parser executes through the Soma CLI", cli("workspace", "read", "alpha", "sh-2", "parser.txt").stdout.strip() == "parsed-by-osh")
    command(here / "_build/default/test/inbox_roundtrip.exe", directory / "state", "alpha", timeout=450)
    check("real Pantheon answer and patch requests round-trip through guest files", True)
    check("CI runs a real passing check", command(here / "_build/default/bin/host.exe", "check", seed, "sh test.sh").returncode == 0)
    check("CI preserves a failing check", command(here / "_build/default/bin/host.exe", "check", seed, "exit 7", ok=False).returncode == 7)
finally:
    for market in reversed(started):
        cli("market", "stop", market)
        receipts = list((directory / "state/runtime" / market / "processes").glob("*.json"))
        check(f"Soma cleanup removes owned process receipts for {market}", not receipts)
    report = {"passed": results, "model_calls": 0, "directory": str(directory)}
    (directory / "report.json").write_text(json.dumps(report, indent=2)+"\n")
    print(f"Saved {directory / 'report.json'}", flush=True)
