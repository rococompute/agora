#!/usr/bin/env python3
"""Real two-node agreement and indefinite-node launch, without model calls."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

here = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="agora-lifecycle-") as tmp:
    root = Path(tmp)
    env = dict(os.environ, AGORA_HOME=str(root / "state"))

    def cli(*args):
        return subprocess.check_output([here / "agora", *args], env=env, text=True, timeout=90)

    def state():
        runs = json.loads(cli("service", "snapshot", "--json"))["runs"]
        return {run["id"]: run["state"] for run in runs}

    seed = root / "seed"
    seed.mkdir()
    (seed / "GOAL.md").write_text("Keep this file intact.\n")
    for args in [["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c", "user.email=test@localhost",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "Seed"]]:
        subprocess.run(["git", *args], cwd=seed, check=True)

    cli("init")
    for name, flags, finish in [
        ("per-request", ["--disposable-agents"], "1"),
        ("standing-per-request", ["--indefinite", "--disposable-agents"], "0"),
    ]:
        cli("market", "create", name, "--repo", seed, "--goal", seed / "GOAL.md",
            "--participant", "shell=sh", *flags)
        runtime = root / "state/runtime" / name
        assert json.loads((runtime / "launch.json").read_text())["mode"] == "disposable"
        assert str(json.loads((runtime / "net/shell/genesis.json").read_text())["params"]["finish"]) == finish

    for flags in [[], ["--durable", "--disposable-agents"]]:
        result = subprocess.run([here / "agora", "market", "create", "bad", "--repo", seed,
                                 "--goal", seed / "GOAL.md", "--participant", "shell=sh", *flags],
                                env=env, text=True, capture_output=True)
        assert result.returncode and "--disposable-agents" in result.stderr
        assert not (root / "state/runtime/bad").exists()

    for market, flags in [("complete", []), ("standing", ["--durable"]), ("alias", ["--indefinite"])]:
        providers = ("pi", "mini-soma-agent") if market == "standing" else ("claude", "codex")
        cli("market", "create", market, "--repo", seed, "--goal", seed / "GOAL.md",
            "--participant", "one=" + providers[0], "--participant", "two=" + providers[1], *flags)
        runtime = root / "state/runtime" / market
        assert json.loads((runtime / "launch.json").read_text())["mode"] == "durable"
        assert str(json.loads((runtime / "net/one/genesis.json").read_text())["params"]["finish"]) == ("0" if flags else "1")
        if market == "standing":
            launch = runtime / "launch.json"
            config = json.loads(launch.read_text())
            config["pantheon"] = config.pop("engine")
            launch.write_text(json.dumps(config))
        cli("market", "start", market, "--no-agents")
        try:
            receipt = json.loads((runtime / "processes/node-one.json").read_text())
            args = receipt["args"]
            assert args[args.index("--max-llm-calls") + 1] == ("unlimited" if flags else "50")
            cli("service", "once", market)
            assert state()[market] == ["running"]
            answered = set()
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                for request in (runtime / "net/.standalone").glob("*/inbox/*/prompt.txt"):
                    agent = request.parents[2].name
                    if agent in answered or (request.parent / "expired").exists():
                        continue
                    # Before the second leader replies, cleanup must still be ineligible.
                    cli("service", "once", market)
                    assert state()[market] == ["running"] and (runtime / "processes/workspace.json").exists()
                    subprocess.run([here.parent / "market/scripts/market-inbox", "reply", request.parent.name],
                                   env=dict(env, MARKET_INBOX=str(request.parents[1])), input='{"task":null}\n',
                                   text=True, check=True, stdout=subprocess.DEVNULL)
                    answered.add(agent)
                cli("service", "once", market)
                if flags and answered:
                    assert state()[market] == ["running"]
                    break
                if state()[market] == ["finished", "cleaned"]:
                    assert answered == {"one", "two"}
                    assert not list((runtime / "processes").glob("*.json"))
                    assert "## Done" in (runtime / "plan.md").read_text()
                    original = (runtime / "plan.md").read_bytes()
                    cli("service", "once", market)
                    assert original == (runtime / "plan.md").read_bytes()
                    break
                time.sleep(0.5)
            else:
                raise AssertionError(f"{market} did not reach expected state: {state()}")
            print(f"PASS {market} market", flush=True)
        finally:
            cli("market", "stop", market)
