"""Shared CI slots (scripts/threads/ci_queue.py): order, the slot limit,
leftovers from killed supervisors, cancellation, and a landing's status while
it waits. Model-free and VM-free: CI is replaced by sleeps."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

THREADS = Path(__file__).resolve().parents[1] / "scripts/threads"
sys.path.insert(0, str(THREADS))
import ci_queue
import state

# A supervisor stand-in: waits for a slot, logs when it got and left it.
WORKER = """
import fcntl, sys, time
sys.path.insert(0, sys.argv[1])
import ci_queue
name, hold, log = sys.argv[2], float(sys.argv[3]), sys.argv[4]
def note(event):
    with open(log, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(f"{time.monotonic()} {event} {name}\\n")
with ci_queue.slot():
    note("start")
    time.sleep(hold)
    note("end")
"""


class Queue(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = dict(os.environ, AGORA_CI_QUEUE=str(self.root / "queue"), AGORA_CI_SLOTS="2")
        for key in ("AGORA_CI_QUEUE", "AGORA_CI_SLOTS"):
            self.addCleanup(os.environ.__setitem__, key, os.environ[key]) if key in os.environ else self.addCleanup(os.environ.pop, key, None)
        os.environ.update(AGORA_CI_QUEUE=self.env["AGORA_CI_QUEUE"], AGORA_CI_SLOTS="2")
        self.log = self.root / "log"
        self.procs = []
        self.addCleanup(self.reap)

    def reap(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()

    def worker(self, name, hold):
        p = subprocess.Popen([sys.executable, "-c", WORKER, str(THREADS), name, str(hold), str(self.log)], env=self.env)
        self.procs.append(p)
        return p

    def events(self):
        out = []
        for line in self.log.read_text().splitlines():
            at, event, name = line.split()
            out.append((float(at), event, name))
        return sorted(out)

    def wait_tickets(self, n, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(list((self.root / "queue").glob("*.ticket"))) >= n:
                return
            time.sleep(0.02)
        self.fail(f"{n} tickets never appeared")

    def test_market_command_shares_thread_slot_and_propagates_exit(self):
        env = dict(self.env, AGORA_CI_SLOTS="1")
        with ci_queue.slot():
            proc = subprocess.Popen([sys.executable, THREADS / "ci_queue.py",
                                     sys.executable, "-c", "raise SystemExit(17)"], env=env)
            self.procs.append(proc)
            self.wait_tickets(1)
            self.assertIsNone(proc.poll())
        self.assertEqual(proc.wait(timeout=10), 17)
        self.assertEqual(ci_queue.status()["running"], 0)

    def test_first_come_first_served_within_the_slot_limit(self):
        names = [f"w{i}" for i in range(7)]
        for name in names:
            self.worker(name, 0.4)
            time.sleep(0.15)  # each asks after the one before
        for p in self.procs:
            self.assertEqual(p.wait(timeout=30), 0)
        events = self.events()
        started = [name for _, event, name in events if event == "start"]
        self.assertEqual(started, names)
        running = peak = 0
        for _, event, _ in events:
            running += 1 if event == "start" else -1
            peak = max(peak, running)
        self.assertEqual(peak, 2)
        self.assertEqual(list((self.root / "queue").glob("*.ticket")), [])

    def test_a_killed_waiter_gives_back_its_place(self):
        self.worker("a", 1.0)
        self.worker("b", 1.0)
        time.sleep(0.3)  # both slots taken
        doomed = self.worker("doomed", 0.1)
        self.wait_tickets(1)
        later = self.worker("later", 0.1)
        self.wait_tickets(2)
        doomed.send_signal(signal.SIGKILL)
        self.assertEqual(later.wait(timeout=10), 0)
        started = [name for _, event, name in self.events() if event == "start"]
        # a and b asked together; either may be first
        self.assertEqual((sorted(started[:2]), started[2:]), (["a", "b"], ["later"]))
        self.assertEqual(list((self.root / "queue").glob("*.ticket")), [])

    def test_giving_up_leaves_the_line(self):
        self.worker("a", 1.5)
        self.worker("b", 1.5)
        time.sleep(0.3)
        told = []
        stop = threading.Event()
        threading.Timer(0.6, stop.set).start()
        with self.assertRaises(ci_queue.Cancelled):
            with ci_queue.slot(lambda: not stop.is_set(), told.append):
                self.fail("got a slot while both were taken")
        self.assertEqual(told, [0])
        self.assertEqual(list((self.root / "queue").glob("*.ticket")), [])
        report = ci_queue.status()
        self.assertEqual((report["slots"], report["running"], report["waiting"]), (2, 2, 0))

    def test_no_limit(self):
        os.environ["AGORA_CI_SLOTS"] = "0"
        with ci_queue.slot():
            pass
        self.assertFalse((self.root / "queue").exists())


class Landing(unittest.TestCase):
    """A landing waiting for a slot says so in its output, then runs CI."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "thread"
        self.directory.mkdir()
        saved = {k: os.environ.get(k) for k in ("AGORA_CI_QUEUE", "AGORA_CI_SLOTS")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        os.environ.update(AGORA_CI_QUEUE=str(Path(temporary.name) / "queue"), AGORA_CI_SLOTS="1")
        repo = self.directory / "repo"
        subprocess.run(["git", "init", "-q", "--initial-branch=main", repo], check=True)
        (repo / "keep").write_text("seed\n")
        subprocess.run(["git", "-C", repo, "add", "keep"], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=test@localhost",
                        "commit", "-qm", "seed"], check=True)
        self.commit = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", repo, "update-ref", "refs/heads/land/1", self.commit], check=True)
        self.record({"state": "running", "self_merge": False, "next_item": 1, "ci": "true", "launcher": "unused",
                     "landings": [{"id": 1, "state": "ci", "base": self.commit, "commit": self.commit, "output": ""}]})
        original = state.run_ci
        state.run_ci = lambda *_args: (True, "checked")
        self.addCleanup(setattr, state, "run_ci", original)

    def record(self, value):
        (self.directory / "thread.json").write_text(json.dumps(value))

    def landing(self):
        return json.loads((self.directory / "thread.json").read_text())["landings"][0]

    def receipt(self):
        """What ci.lease tells another process: its phase while it is held
        (lib/catalog.ml), or None."""
        probe = ("import fcntl, sys\nf = open(sys.argv[1], 'r+')\n"
                 "try: fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                 "except OSError: print(f.read().strip())")
        return subprocess.check_output([sys.executable, "-c", probe, self.directory / "ci.lease"], text=True).strip() or None

    def test_waits_with_its_place_then_runs(self):
        result, phases = {}, []
        state.run_ci = lambda *_args: (phases.append(self.receipt()) or True, "checked")
        with ci_queue.slot():  # another thread's CI holds the only slot
            worker = threading.Thread(target=lambda: result.update(
                state.run_landing_ci(self.directory, 1, self.commit, self.commit, json.loads((self.directory / "thread.json").read_text()))))
            worker.start()
            deadline = time.monotonic() + 5
            while self.landing()["output"] == "" and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(self.landing()["output"], "Waiting for a shared CI slot: next in line.")
            self.assertEqual(self.landing()["state"], "ci")
            self.assertEqual(self.receipt(), "waiting")
        worker.join(10)
        self.assertEqual(phases, ["running"])
        self.assertIsNone(self.receipt())
        self.assertEqual((result["state"], result["output"]), ("pending", "checked"))

    def test_an_operator_stop_ends_the_wait(self):
        result = {}
        with ci_queue.slot():
            worker = threading.Thread(target=lambda: result.update(
                state.run_landing_ci(self.directory, 1, self.commit, self.commit, json.loads((self.directory / "thread.json").read_text()))))
            worker.start()
            time.sleep(0.3)
            current = json.loads((self.directory / "thread.json").read_text())
            current["state"] = "stopped"
            self.record(current)
            worker.join(10)
        self.assertEqual(result["state"], "failed")
        self.assertIn("stopped while this landing waited", result["output"])


if __name__ == "__main__":
    unittest.main()
