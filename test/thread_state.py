"""Fast tests for the thread inbox plan and operator/guest boundary."""

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/threads"))
import inbox
import plan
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

    def start_inbox(self):
        server = inbox.Inbox(self.directory)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        (self.directory / "thread.json").write_text(json.dumps(self.state))

        def request(path, token, method="GET", body=None):
            c = http.client.HTTPConnection("127.0.0.1", server.server_port)
            c.request(method, path, body=json.dumps(body) if body is not None else None, headers={"Authorization": "Bearer " + token})
            response = c.getresponse()
            result = response.status, json.loads(response.read())
            c.close()
            return result

        return server, request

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
        self.assertEqual(read_input(), (200, b"go"))

    def test_scoped_token_and_routes(self):
        server, get = self.start_inbox()
        first = server.new_session()
        self.assertEqual(get("/plan", first), (200, {"plan": self.start}))
        second = server.new_session()
        self.assertEqual(get("/plan", first)[0], 403)
        self.assertEqual(get("/merge", second)[0], 404)


if __name__ == "__main__":
    unittest.main()
