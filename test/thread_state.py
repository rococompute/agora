"""Fast tests for the thread inbox plan and operator/guest boundary."""

import http.client
import json
import sys
import tempfile
import threading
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

    def test_scoped_token_and_routes(self):
        server = inbox.Inbox(self.directory)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        (self.directory / "thread.json").write_text(json.dumps(self.state))

        def get(path, token):
            c = http.client.HTTPConnection("127.0.0.1", server.server_port)
            c.request("GET", path, headers={"Authorization": "Bearer " + token})
            response = c.getresponse()
            result = response.status, json.loads(response.read())
            c.close()
            return result

        first = server.new_session()
        self.assertEqual(get("/plan", first), (200, {"plan": self.start}))
        second = server.new_session()
        self.assertEqual(get("/plan", first)[0], 403)
        self.assertEqual(get("/merge", second)[0], 404)


if __name__ == "__main__":
    unittest.main()
