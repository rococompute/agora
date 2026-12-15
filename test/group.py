"""Agora groups: three agoras, and never two coordinators in one group."""

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "scripts/group/cli.py"


class Agora:
    """One agora: its own AGORA_HOME, driven through the real CLI."""

    def __init__(self, home, name):
        self.home = Path(home)
        self.env = dict(os.environ, AGORA_HOME=str(self.home))
        self.name = name
        self.listener = None

    def run(self, *args, ok=True):
        result = subprocess.run([sys.executable, str(CLI), *args], env=self.env,
                                capture_output=True, text=True, timeout=30)
        if ok and result.returncode:
            raise AssertionError(f"{self.name} {args} failed: {result.stderr}")
        if not ok and not result.returncode:
            raise AssertionError(f"{self.name} {args} should have been refused: {result.stdout}")
        return result

    def status(self):
        return json.loads(self.run("status", "--json").stdout)

    def serve(self):
        self.listener = subprocess.Popen([sys.executable, str(CLI), "serve", "--listen", "127.0.0.1:0"],
                                         env=self.env, stdout=subprocess.PIPE, text=True)
        line = self.listener.stdout.readline()
        assert line.startswith("listening"), line

    def invite(self):
        return self.run("invite").stdout.strip()

    def stop(self):
        if self.listener:
            self.listener.terminate()
            self.listener.wait(timeout=10)
            self.listener.stdout.close()
            self.listener = None


class Groups(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.b, self.c = (Agora(Path(tmp.name) / n, n) for n in "abc")
        for agora in (self.a, self.b, self.c):
            self.addCleanup(agora.stop)

    def coordinator(self, agora):
        agora.run("coordinate")
        agora.serve()

    def test_one_coordinator_two_members(self):
        self.coordinator(self.a)
        self.b.run("join", self.a.invite())
        self.c.run("join", self.a.invite())
        self.assertEqual(self.a.status()["members"], 2)
        for member in (self.b, self.c):
            status = json.loads(member.run("status", "--json", "--check").stdout)
            self.assertEqual((status["role"], status["confirmed"]), ("member", True))
            self.assertEqual(status["group"], self.a.status()["group"])

    def test_members_join_with_independent_orchestrators(self):
        for agora in (self.a, self.b):
            directory = agora.home / "runtime/gizmo"
            directory.mkdir(parents=True)
            (directory / "thread.json").write_text(json.dumps({"orchestrator": True}))
            group = agora.home / "group"
            group.mkdir(exist_ok=True)
            (group / "orchestrator.json").write_text(json.dumps({"thread": "gizmo", "created": []}))
        self.coordinator(self.a)
        self.b.run("join", self.a.invite())
        for agora in (self.a, self.b):
            self.assertEqual(agora.status()["orchestrators"], {"local": "gizmo"})
        self.assertEqual(self.b.status()["role"], "member")

    def test_a_coordinator_cannot_join_another(self):
        self.coordinator(self.a)
        self.b.run("coordinate")
        refused = self.b.run("join", self.a.invite(), ok=False)
        self.assertIn("a group has one coordinator", refused.stderr)
        self.assertEqual(self.a.status()["members"], 0)
        self.assertEqual(self.b.status()["role"], "coordinator")

    def test_the_coordinator_refuses_a_joiner_that_reports_a_coordinator(self):
        # Even if a joiner's own check were skipped, the coordinator refuses it.
        sys.path.insert(0, str(CLI.parent))
        import cli
        self.coordinator(self.a)
        address, token = cli.parse_code(self.a.invite())
        with self.assertRaises(cli.Refused) as refused:
            cli.call(address, "/join", {"invite": token, "id": "x" * 32, "name": "rogue", "role": "coordinator"})
        self.assertIn("runs a coordinator", str(refused.exception))
        with self.assertRaises(cli.Refused):
            cli.call(address, "/join", {"invite": token, "id": "y" * 32, "name": "rogue", "members": 1})
        self.assertEqual(self.a.status()["members"], 0)
        # the refused attempts did not use up the invite
        cli.call(address, "/join", {"invite": token, "id": "z" * 32, "name": "fine", "role": "none"})
        self.assertEqual(self.a.status()["members"], 1)

    def test_a_member_cannot_start_coordinating_until_it_leaves(self):
        self.coordinator(self.a)
        self.b.run("join", self.a.invite())
        refused = self.b.run("coordinate", ok=False)
        self.assertIn("a member can't run a coordinator", refused.stderr)
        self.b.run("leave")
        self.assertEqual(self.a.status()["members"], 0)
        self.b.run("coordinate")
        # now a coordinator, it can't rejoin a's group
        self.b.run("join", self.a.invite(), ok=False)

    def test_leaving_needs_the_coordinator_unless_forced(self):
        self.coordinator(self.a)
        self.b.run("join", self.a.invite())
        self.a.stop()
        refused = self.b.run("leave", ok=False)
        self.assertIn("agora group leave --force", refused.stderr)
        # still a member, so still unable to coordinate
        self.b.run("coordinate", ok=False)
        self.b.run("leave", "--force")
        self.assertEqual(self.b.status()["role"], "none")
        self.a.run("remove", self.b.status()["id"])
        self.assertEqual(self.a.status()["members"], 0)

    def test_invites_are_single_use(self):
        self.coordinator(self.a)
        code = self.a.invite()
        self.b.run("join", code)
        refused = self.c.run("join", code, ok=False)
        self.assertIn("unknown, used or expired", refused.stderr)

    def test_expired_invites_are_refused(self):
        self.coordinator(self.a)
        code = self.a.run("invite", "--ttl", "0").stdout.strip()
        time.sleep(1.1)
        self.b.run("join", code, ok=False)

    def test_uncoordinate_is_refused_while_members_remain(self):
        self.coordinator(self.a)
        self.b.run("join", self.a.invite())
        refused = self.a.run("uncoordinate", ok=False)
        self.assertIn("still has members", refused.stderr)
        self.b.run("leave")
        self.a.run("uncoordinate")
        self.assertEqual(self.a.status()["role"], "none")
        self.a.listener.wait(timeout=10)  # the listener stops with the role
        self.a.stop()

    def test_a_retried_join_is_readmitted(self):
        # a join whose answer was lost leaves the joiner listed; a fresh invite re-admits it
        sys.path.insert(0, str(CLI.parent))
        import cli
        self.coordinator(self.a)
        address, token = cli.parse_code(self.a.invite())
        cli.call(address, "/join", {"invite": token, "id": self.b.status()["id"], "name": "b", "role": "none"})
        self.b.run("join", self.a.invite())
        self.assertEqual(self.a.status()["members"], 1)
        self.assertTrue(json.loads(self.b.run("status", "--json", "--check").stdout)["confirmed"])

    def test_joining_holds_the_lock_that_coordinating_needs(self):
        self.coordinator(self.a)
        lock_path = self.b.home / "group" / "lock"
        lock_path.parent.mkdir(parents=True)
        # Hold b's lock as a join in progress would; b can't start coordinating meanwhile.
        with lock_path.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            started = subprocess.Popen([sys.executable, str(CLI), "coordinate"], env=self.b.env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.5)
            self.assertIsNone(started.poll(), "coordinate ran while the join lock was held")
            # the join completes before releasing the lock: b is now a member
            member = {"id": "b" * 32, "name": "b", "role": "member",
                      "member": {"group": "g", "coordinator": "a", "coordinator_name": "a",
                                 "address": "127.0.0.1:1", "key": "k", "joined": 0}}
            (self.b.home / "group/state.json").write_text(json.dumps(member))
        _, err = started.communicate(timeout=10)
        self.assertIn("a member can't run a coordinator", err)
        self.assertNotEqual(started.returncode, 0, "coordinate succeeded over a finished join")

    def test_error_messages_name_the_next_step(self):
        self.a.run("invite", ok=False)
        self.a.run("coordinate")
        refused = self.a.run("invite", ok=False)
        self.assertIn("agora group serve", refused.stderr)
        self.b.run("join", "not-a-code", ok=False)


if __name__ == "__main__":
    unittest.main()
