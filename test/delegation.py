"""Exercise independent request identities, admission limits and lifecycle recovery."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

module = Path(__file__).resolve().parents[1] / "scripts/threads/delegation.py"
spec = importlib.util.spec_from_file_location("work_queue", module)
work = importlib.util.module_from_spec(spec)
spec.loader.exec_module(work)


class Delegation(unittest.TestCase):
    def test_reconcile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            grant = dict(repositories=["example"], workers={"research":"pi","coding":"gremlin"},
                         concurrency=1, self_merge=True)
            (root/"delegation.json").write_text(json.dumps({"guest:test": grant}))
            def request(*args, owner="guest:test:1"):
                return work.request(root, "guest:test", owner, list(args))
            def path(worker):
                return root / "runtime" / worker / "thread.json"
            def new(args):
                p = path(args.id)
                p.parent.mkdir(parents=True)
                p.write_text(json.dumps(dict(state="stopped",delegatedWorker=args.delegated_worker,
                                             merge=args.self_merge,capability=args.worker_capability)))
            def start(args):
                p = path(args.id)
                p.write_text(json.dumps(dict(json.loads(p.read_text()),state="running")))
            cli = SimpleNamespace(ROOT=root, new=new, operate=start,
                                  orchestrate=SimpleNamespace(checkout=lambda name:root/name))
            first = request("submit","one","example","research","read")
            self.assertEqual(first, request("submit","one","example","research","read"))
            with self.assertRaises(ValueError): request("submit","one","example","research","changed")
            with self.assertRaises(ValueError): request("status","one",owner="guest:test:2")
            with self.assertRaises(ValueError): request("submit","two","private","coding","edit")
            second = request("submit","two","example","coding","edit")
            work.maintain(cli)
            self.assertEqual(request("status","two")["state"],"queued")
            p = path(first["worker"])
            state = json.loads(p.read_text())
            self.assertEqual(state["merge"],"off")
            p.write_text(json.dumps(dict(state,state="finished",summary="result")))
            work.before_remove(root,p.parent)
            p.unlink()
            work.maintain(cli)
            self.assertEqual(request("status","one")["result"],"result")
            self.assertEqual(request("status","two")["state"],"running")
            self.assertEqual(json.loads(path(second["worker"]).read_text())["merge"],"on")
            with work.transaction(root) as db:
                events = db.execute("SELECT kind FROM events WHERE worker=? ORDER BY rowid",(first["worker"],))
                self.assertEqual([e["kind"] for e in events], ["accepted","started","terminal"])


if __name__ == "__main__":
    unittest.main()
