"""Exercise creation, legacy state, policy changes and operator review."""
import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

scripts = Path(__file__).resolve().parents[1] / "scripts/threads"
sys.path.insert(0, str(scripts))
import repository
import state

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    seed = root / "seed"
    seed.mkdir()
    subprocess.run(["git", "init", "-q", str(seed)], check=True)
    subprocess.run(["git", "-C", str(seed), "-c", "user.name=test", "-c", "user.email=test@local",
                    "commit", "-q", "--allow-empty", "-m", "seed"], check=True)
    goal = root / "goal"
    goal.write_text("Edit the greeting")
    env = dict(os.environ, AGORA_HOME=str(root / "registry"))
    def cli(*args, ok=True):
        p = subprocess.run([sys.executable, scripts / "cli.py", *args], env=env,
                           text=True, capture_output=True)
        assert (p.returncode == 0) == ok, p.stderr
        return p.stdout
    args = ["new", "--agent", "gremlin", "--repo", seed, "--goal", goal]
    env["AGORA_SELF_MERGE"] = "off"
    def setting(name):
        return json.loads((root / "registry/runtime" / name / "thread.json").read_text())["self_merge"]
    assert not setting(cli(*args).strip())
    assert setting(cli(*args, "--self-merge", "on").strip())
    del env["AGORA_SELF_MERGE"]
    assert not setting(cli(*args, "--self-merge", "off").strip())
    legacy_args = ["new", "--agent", "mini-soma-agent", *args[3:]]
    alias = cli(*legacy_args).strip()
    assert json.loads((root / "registry/runtime" / alias / "thread.json").read_text())["agent"] == "gremlin"
    name = cli(*args).strip()
    directory = root / "registry/runtime" / name
    config = directory / "thread.json"
    saved = json.loads(config.read_text())
    assert saved["self_merge"] is True
    assert saved["agent"] == "gremlin"
    saved["agent"] = "mini-soma-agent"  # An existing thread from before the rename.
    saved["self_merge"] = False
    saved["state"] = "running"
    config.write_text(json.dumps(saved))
    repo = directory / "repo"
    base = repository.head(repo)
    result = state.submit(directory, {"base": base, "title": "Greeting", "note": "For review",
                                      "changes": {"hello": {"data": base64.b64encode(b"hi").decode(), "mode": 0o100644}}})
    assert result["state"] == "pending" and repository.head(repo) == base
    cli("merge", name, "1")
    cli("set", name, "--self-merge", "on")
    result = state.submit(directory, {"base": result["commit"], "title": "Next", "note": "Merge",
                                      "changes": {"hello": {"data": base64.b64encode(b"next").decode(), "mode": 0o100644}}})
    assert result["state"] == "merged"
    assert repository.head(repo) == result["commit"]
    # The counter is durable and shared by all submissions to this thread.
    # The next request must stop before it creates even an unreachable blob.
    from unittest.mock import patch
    assert json.loads(config.read_text())["state"] == "running"
    charged = json.loads(config.read_text())["gitObjectBytesReserved"]
    objects = {p for p in (repo / "objects").rglob("*") if p.is_file()}
    with patch.object(state.git_quota, "LIMIT", charged + 1):
        try:
            state.submit(directory, {"base": result["commit"], "title": "Next", "note": "Over budget",
                                     "changes": {"more": {"mode": 0o100644, "data": "YQ=="}}})
        except ValueError as error:
            assert "object budget" in str(error)
        else:
            raise AssertionError("accepted over-budget landing")
    assert json.loads(config.read_text())["state"] == "stopped"
    assert objects == {p for p in (repo / "objects").rglob("*") if p.is_file()}
