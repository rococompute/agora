"""Fast tests for the thread inbox plan and operator/guest boundary."""

import base64
import http.client
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/threads"))
from unittest.mock import patch

import cli
import inbox
import plan
import runtime
import state


class ThreadState(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "PLAN.md"
        self.start = "# Plan\n\nGoal: Build it.\n\n"
        self.path.write_text(self.start)
        self.state = {"next_item": 1}

    def update(self, args, base=None):
        return state.save_plan(
            self.directory, self.state, base or self.path.read_text(), args=args
        )

    def test_commands_and_concurrent_plan(self):
        self.update(["add", "first"])
        previous = self.update(["add", "second"])
        self.update(["note", "1", "operator note"])
        with self.assertRaisesRegex(ValueError, "item 1 changed"):
            self.update(["done", "1"], previous)
        self.update(["done", "2"], previous)
        self.update(["undo", "2"])
        self.update(["add", "--after", "1", "third"])
        self.update(["move", "1", "--after", "2"])
        self.update(["drop", "3", "superseded"])
        _, items = plan.parse(self.path.read_text())
        self.assertEqual(list(items), [3, 2, 1])
        self.assertEqual(items[3], ["x", "~~third~~", ["Dropped: superseded"]])
        self.assertEqual(items[1][2], ["operator note"])
        self.assertEqual(items[2][0], " ")
        with self.assertRaises(ValueError):
            state.save_plan(
                self.directory, self.state, self.path.read_text(), "malformed"
            )
        self.assertEqual(items, plan.parse(self.path.read_text())[1])

    def test_completion_heading_and_retained_plan(self):
        original = self.update(["add", "preserve this item"])
        finished = original.replace("# Plan", "# Done", 1)
        (self.directory / "thread.json").write_text(
            json.dumps(dict(self.state, state="finished"))
        )
        with state.locked(self.directory) as current:
            self.assertEqual(self.path.read_text(), finished)
            self.assertEqual(
                state.save_plan(self.directory, current, finished, original), finished
            )
            current["state"] = "running"
        self.assertEqual(self.path.read_text(), original)

    def test_latest_run_timing_and_restart(self):
        d = self.directory
        (d / "GOAL.md").write_text("Test timing")
        (d / "thread.json").write_text(json.dumps(dict(id="test", agent="sh", state="stopped", createdAt=1)))
        def transition(status, at):
            with patch.object(state.time, "time", return_value=at), state.locked(d) as current:
                current["state"] = status
        def report(at):
            with patch.object(cli.time, "time", return_value=at):
                return cli.thread_status(d, json.loads((d / "thread.json").read_text()))
        self.assertIsNone(report(1)["elapsedSeconds"])
        transition("running", 10)
        transition("running", 15)
        self.assertEqual(report(17)["elapsedSeconds"], 7)
        transition("finished", 22)
        self.assertEqual(report(100)["elapsedSeconds"], 12)
        transition("running", 110)
        self.assertIsNone(report(113)["endedAt"])
        transition("stopped", 115)
        self.assertEqual(report(200)["elapsedSeconds"], 5)
        self.assertEqual(report(200)["totalRunSeconds"], 17)
        self.assertEqual(report(200)["previousRuns"][0]["state"], "finished")

    def start_inbox(self):
        server = inbox.Inbox(self.directory)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        (self.directory / "thread.json").write_text(json.dumps(self.state))

        def request(path, token, method="GET", body=None, timeout=None):
            c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=timeout)
            c.request(method, path, body=json.dumps(body) if body is not None else None, headers={"Authorization": "Bearer " + token})
            response = c.getresponse()
            result = response.status, json.loads(response.read())
            c.close()
            return result

        return server, request

    def test_late_browser_wakes_only_its_idle_session(self):
        d = self.directory
        allocation = "a" * 32
        log = d / "console.log"
        self.state["state"] = "running"
        server, _ = self.start_inbox()
        token = server.new_session()
        server.browser_wake = runtime.CodexBrowserWake(d, d, log)
        server.browser_wake.wait_file.write_text(allocation)

        def poll(ack=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
            headers = {"Authorization": "Bearer " + token}
            if ack is not None:
                headers["X-Agora-Browser-Ack"] = ack
            conn.request("GET", "/input", headers=headers)
            response = conn.getresponse()
            result = response.getheader("X-Agora-Browser-Wake"), response.read()
            conn.close()
            return result

        log.write_bytes(b"\x1b]7501;state=done:app=codex\x07")
        self.assertEqual(poll(""), (None, b""))
        access = d / (allocation + ".access.json")
        access.touch()
        with log.open("ab") as stream:
            stream.write(b"\x1b]7501;state=working:app=codex\x1b\\")
        self.assertEqual(poll(""), (None, b""))
        with log.open("ab") as stream:
            stream.write(b"\x1b]7501;state=done:app=codex\x07")
        self.assertEqual(poll(), (None, b""))
        delivery = poll("")
        self.assertEqual(delivery[0], allocation)
        self.assertIn(b"Run browser", delivery[1])
        self.assertEqual(poll(""), delivery)  # Lost response, same allocation.
        self.assertEqual(poll(allocation), (None, b""))
        server.browser_wake = runtime.CodexBrowserWake(d, d, log)
        self.assertEqual(poll(""), (None, b""))
        token = server.new_session()
        self.assertEqual(poll(""), (None, b""))

    def test_done_requires_all_saved_items_checked(self):
        self.state["state"] = "running"
        self.update(["add", "inspect"])
        self.update(["add", "verify"])
        self.update(["note", "1", "found a typo"])
        server, request = self.start_inbox()
        token = server.new_session()
        status_path = self.directory / "thread.json"

        def finish():
            return request("/done", token, "POST", {"summary": "checked"})

        before = self.path.read_text()
        status, error = finish()
        self.assertEqual(status, 409)
        self.assertIn("Unchecked plan items: 1, 2", error["error"])
        self.assertEqual(json.loads(status_path.read_text()), self.state)
        self.assertEqual(self.path.read_text(), before)
        self.update(["done", "1"])
        self.assertIn("Unchecked plan items: 2.", finish()[1]["error"])
        self.update(["done", "2"])
        self.assertEqual(finish(), (200, {"summary": "checked"}))
        self.assertEqual(json.loads(status_path.read_text())["state"], "finished")
        finished = self.path.read_text()
        self.assertTrue(finished.startswith("# Done\n"))
        self.assertEqual(request("/plan", token, "PUT", {"base": finished, "args": ["undo", "1"]})[0], 409)
        self.assertEqual(self.path.read_text(), finished)

    def seed_repo(self):
        repo = self.directory / "repo"
        subprocess.run(["git", "init", "-q", "--initial-branch=main", repo], check=True)
        (repo / "keep").write_text("seed\n")
        subprocess.run(["git", "-C", repo, "add", "keep"], check=True)
        subprocess.run(
            [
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
            ],
            check=True,
        )
        return subprocess.check_output(
            ["git", "-C", repo, "rev-parse", "HEAD"], text=True
        ).strip()

    def land_body(self, base):
        return {
            "base": base,
            "changes": {
                "note": {
                    "mode": 0o100644,
                    "data": base64.b64encode(b"note\n").decode(),
                }
            },
            "title": "Add note",
            "note": "checked",
        }

    def test_land_without_ci_finishes_in_the_response(self):
        base = self.seed_repo()
        self.state = {
            "state": "running",
            "self_merge": False,
            "next_item": 1,
            "landings": [],
            "ci": "",
            "launcher": "unused",
        }
        server, request = self.start_inbox()
        token = server.new_session()
        status, payload = request("/land", token, "POST", self.land_body(base))
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "pending")
        self.assertEqual(payload["id"], 1)
        status, rows = request("/land", token)
        self.assertEqual(status, 200)
        self.assertEqual([(row["id"], row["state"]) for row in rows], [(1, "pending")])


    def test_land_returns_before_ci_finishes(self):
        base = self.seed_repo()
        self.state = {
            "state": "running",
            "self_merge": False,
            "next_item": 1,
            "landings": [],
            "ci": "sleep 30",
            "launcher": "unused",
        }
        release = threading.Event()
        entered = threading.Event()

        def blocked(*_args):
            entered.set()
            release.wait()
            return True, "checked"

        original = state.run_ci
        state.run_ci = blocked
        self.addCleanup(lambda: setattr(state, "run_ci", original))
        server, request = self.start_inbox()
        self.addCleanup(release.set)
        token = server.new_session()
        started = time.monotonic()
        status, payload = request("/land", token, "POST", self.land_body(base), timeout=2)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ci")
        self.assertEqual(payload["id"], 1)
        self.assertTrue(entered.wait(2))
        status, error = request("/land", token, "POST", self.land_body(base), timeout=2)
        self.assertEqual(status, 409)
        self.assertIn("land/1", error["error"])
        release.set()
        deadline = time.monotonic() + 2
        recorded = {}
        while time.monotonic() < deadline:
            recorded = json.loads((self.directory / "thread.json").read_text())
            if recorded["landings"][0]["state"] == "pending":
                break
            time.sleep(0.05)
        self.assertEqual(recorded["landings"][0]["state"], "pending")
        self.assertEqual(recorded["landings"][0]["output"], "checked")

    def test_keyboard_poll_returns_promptly(self):
        server, _ = self.start_inbox()
        token = server.new_session()

        def read_input():
            connection = http.client.HTTPConnection(
                "127.0.0.1", server.server_port, timeout=2
            )
            connection.request(
                "GET", "/input", headers={"Authorization": "Bearer " + token}
            )
            response = connection.getresponse()
            result = response.status, response.read()
            connection.close()
            return result

        started = time.monotonic()
        self.assertEqual(read_input(), (200, b""))
        self.assertLess(time.monotonic() - started, 1)
        server.session[1].put(b"go")
        server.session[1].put(b"al")
        self.assertEqual(read_input(), (200, b"goal"))

    def test_scoped_token_and_routes(self):
        server, get = self.start_inbox()
        first = server.new_session()
        self.assertEqual(get("/plan", first), (200, {"plan": self.start}))
        second = server.new_session()
        self.assertEqual(get("/plan", first)[0], 403)
        self.assertEqual(get("/merge", second)[0], 404)


if __name__ == "__main__":
    unittest.main()
