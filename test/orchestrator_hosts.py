"""Exercise per-host reservations through the thread CLI in a private registry."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
CLI = SOURCE / "scripts/threads/cli.py"


class OrchestratorHosts(unittest.TestCase):
    def test_independent_leases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "registry"
            root.mkdir()
            (root / "compute.json").write_text(json.dumps({"runners": [
                {"id": host, "ssh": host} for host in ("asahi", "windows")]}))
            env = dict(os.environ, AGORA_HOME=str(root), AGORA_DISCOVERY_DIR=str(Path(tmp) / "discovery"))

            def run(*args, check=True):
                return subprocess.run([sys.executable, CLI, *args], env=env, check=check,
                                      text=True, capture_output=True)

            def new(name, host=None):
                workspace = Path(tmp) / name
                workspace.mkdir()
                (workspace / "GOAL.md").write_text("Test lease.")
                return run("new", "--id", name, "--orchestrator", "--workspace", workspace,
                           "--agent", "pi", *(["--host", host] if host else []), check=False)

            def status():
                return json.loads(subprocess.check_output([sys.executable, SOURCE / "scripts/group/cli.py",
                                  "status", "--json"], env=env))["orchestrators"]

            self.assertEqual(new("gizmo").returncode, 0)
            records = Path(env["AGORA_DISCOVERY_DIR"])
            record, = records.glob("*.json")
            original = json.loads(record.read_text())
            self.assertEqual(original["root"], str(root.resolve()))
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda name: new(name, "windows"), ("win-a", "win-b")))
            self.assertEqual(sorted(r.returncode for r in results), [0, 1])
            winner = next(r.stdout.strip() for r in results if not r.returncode)
            self.assertEqual(new("linux", "asahi").returncode, 0)
            self.assertEqual(list(records.glob("*.json")), [record])
            self.assertEqual(json.loads(record.read_text()), original)
            self.assertEqual(status(), {"local": "gizmo", "windows": winner, "asahi": "linux"})
            script = """import orchestrate as o
assert o.handle('linux', {'args':['help']})['status'] == 0
o.note_created('linux','thread','child')
assert o.lease_for('linux')['created'] == ['thread:child']
assert o.lease_for('gizmo')['created'] == []
try: o.handle('ordinary', {'args':['help']})
except o.Refused: pass
else: raise AssertionError('unleased thread authorized')
"""
            subprocess.run([sys.executable, "-c", script], env=env, cwd=CLI.parent, check=True)
            run("stop", winner)
            self.assertEqual(status()["windows"], winner)
            run("teardown", winner)
            self.assertEqual(status(), {"local": "gizmo", "asahi": "linux"})
            self.assertEqual(new("replacement", "windows").returncode, 0)


if __name__ == "__main__":
    unittest.main()
