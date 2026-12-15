"""Drive the guest's Agora tool against a temporary registry, without booting VMs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

CLI = Path(__file__).resolve().parents[1] / "scripts/threads/cli.py"


class AgentTeardown(unittest.TestCase):
    def test_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "registry"
            root.mkdir()
            env = dict(os.environ, AGORA_HOME=str(root), AGORA_DISCOVERY_DIR=str(Path(tmp) / "discovery"))
            (root / "compute.json").write_text(json.dumps({"runners": [{"id": "remote", "ssh": "remote"}]}))

            def create(name, host=None):
                workspace = Path(tmp) / name
                workspace.mkdir(exist_ok=True)
                (workspace / "GOAL.md").write_text("Test confirmation.")
                args = ["--orchestrator", "--host", host] if host else []
                subprocess.run([sys.executable, CLI, "new", "--workspace", workspace,
                                "--id", name, "--agent", "pi", *args], env=env, check=True,
                               capture_output=True)

            def call(actor, *args):
                script = ("import orchestrate, json, sys; print(json.dumps("
                          "orchestrate.handle(sys.argv[1], {'args':['thread','teardown',*sys.argv[2:]]})))")
                return json.loads(subprocess.check_output([sys.executable, "-c", script, actor, *args],
                                                          cwd=CLI.parent, env=env))

            def exists(name):
                return (root / "runtime" / name / "thread.json").exists()

            create("chief", "local")
            create("remote-chief", "remote")
            create("worker")
            create("spare")
            self.assertEqual(call("chief", "spare")["status"], 0)
            self.assertFalse(exists("spare"))
            single = call("chief", "remote-chief")
            self.assertNotEqual(single["status"], 0)
            self.assertIn("remote-chief (host remote)", single["output"])
            batch = ["chief", "worker", "remote-chief"]
            challenge = call("chief", *batch)
            self.assertNotEqual(challenge["status"], 0)
            self.assertIn("chief (host local)", challenge["output"])
            token = challenge["output"].split()[-1]
            for actor, targets in [("remote-chief", batch), ("chief", ["remote-chief"])]:
                self.assertNotEqual(call(actor, *targets, "--confirm-orchestrators", token)["status"], 0)
            self.assertTrue(all(map(exists, batch)))
            self.assertEqual(call("chief", "remote-chief", "--confirm-orchestrators",
                                  single["output"].split()[-1])["status"], 0)
            create("remote-chief", "remote")
            renewed = call("chief", *batch, "--confirm-orchestrators", token)
            self.assertNotEqual(renewed["status"], 0)
            self.assertTrue(all(map(exists, batch)))
            self.assertEqual(call("chief", *batch, "--confirm-orchestrators",
                                  renewed["output"].split()[-1])["status"], 0)
            for _ in range(100):
                if not any(map(exists, batch)):
                    break
                time.sleep(0.1)
            self.assertFalse(any(map(exists, batch)))


if __name__ == "__main__":
    unittest.main()
