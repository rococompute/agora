import contextlib
import fcntl
import json
import os
import selectors
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from agent_names import canonical_agent
import ci_queue
import git_quota
import plan
import repository as repo


def atomic(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(value.encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def sync_plan_heading(directory, status):
    path = directory / "PLAN.md"
    try:
        text = path.read_text()
    except FileNotFoundError:
        return
    if not text.startswith(("# Plan\n", "# Done\n")):
        return
    updated = plan.lifecycle_heading(text, status)
    if updated != text:
        atomic(path, updated)


@contextlib.contextmanager
def locked(directory):
    with (directory / "thread.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = directory / "thread.json"
        original = path.read_text()
        state = json.loads(original)
        if "decision" in state:
            finish_decision(directory, state)
            atomic(path, json.dumps(state))
        if canonical_agent(state.get("agent")) == "gremlin":
            state["self_merge"] = False
        status = state.get("state")
        # Also repair retained plans from older releases or an interrupted transition.
        sync_plan_heading(directory, status)
        yield state
        if state.get("state") != status:
            now = time.time()
            if state["state"] == "running":
                if state.get("startedAt") is not None and state.get("endedAt") is not None:
                    state.setdefault("previousRuns", []).append({
                        "startedAt": state["startedAt"], "endedAt": state["endedAt"], "state": status,
                    })
                state["startedAt"] = now
                state.pop("endedAt", None)
                state.pop("summary", None)
            elif status == "running":
                state["endedAt"] = now
        updated = json.dumps(state, ensure_ascii=False)
        if updated != original:
            atomic(path, updated)
        if state.get("state") != status:
            sync_plan_heading(directory, state["state"])


def save_plan(directory, state, base, value=None, args=None):
    path = directory / "PLAN.md"
    current = path.read_text()
    if args is not None:
        _, latest = plan.parse(current)
        next_id = max(state["next_item"], max(latest, default=0) + 1)
        if base != current:
            old_goal, old = plan.parse(base)
            if old_goal != plan.parse(current)[0]:
                raise ValueError("plan goal changed; run plan and retry")
            targets = []
            if args and args[0] != "add" and len(args) > 1:
                targets.append(int(args[1]))
            if "--after" in args[:-1]:
                targets.append(int(args[args.index("--after") + 1]))
            for target in targets:
                if target not in old or latest.get(target) != old[target]:
                    raise ValueError(f"plan item {target} changed; run plan and retry")
        base = current
        value = plan.change(current, args, next_id)
    goal, proposed = plan.parse(value)
    if base != current:
        old_goal, old = plan.parse(base)
        current_goal, latest = plan.parse(current)
        if (
            list(old) != list(proposed)
            or list(old) != list(latest)
            or old_goal != goal
            or old_goal != current_goal
        ):
            raise ValueError("plan order or goal changed; run plan and retry")
        for n in proposed:
            if proposed[n] != old[n]:
                if latest[n] != old[n]:
                    raise ValueError(f"plan item {n} changed; run plan and retry")
                latest[n] = proposed[n]
        value = plan.render(goal, latest)
    state["next_item"] = max(state["next_item"], max(proposed, default=0) + 1)
    value = plan.lifecycle_heading(value, state.get("state"))
    atomic(path, value)
    return value


def pending_base(state, base, head):
    """Only permit stacks rooted at today's main tip."""
    parents = {
        v["commit"]: v["base"] for v in state["landings"] if v["state"] == "pending"
    }
    while base in parents:
        base = parents[base]
    return base == head


def landing(state, n):
    if not isinstance(n, int) or n < 1 or n > len(state["landings"]):
        raise ValueError("unknown landing")
    return state["landings"][n - 1]


def finish_decision(directory, state):
    """Replay a journaled decision if the host exited between the two Git refs."""
    gitdir = directory / "repo"
    number, action = state["decision"]
    item = landing(state, number)
    if action == "merge" and repo.head(gitdir) != item["commit"]:
        repo.git(gitdir, "update-ref", "refs/heads/main", item["commit"], item["base"])
    repo.git(gitdir, "update-ref", "-d", f"refs/heads/land/{number}")
    item["state"] = "merged" if action == "merge" else "rejected"
    del state["decision"]


def decide(directory, state, item, action, reason=""):
    if item["state"] != "pending":
        raise ValueError("landing is not pending")
    if action == "merge":
        if repo.head(directory / "repo") != item["base"]:
            raise ValueError(
                "merge the parent first or refresh against the current main"
            )
    else:
        item["reason"] = plan.line(reason)
    state["decision"] = [item["id"], action]
    atomic(directory / "thread.json", json.dumps(state))
    finish_decision(directory, state)


def run_ci(launcher, work, run_dir, command, target="auto"):
    args = [
        launcher,
        "sh",
        "--workspace-dir",
        work,
        "--run-dir",
        run_dir,
        "--timeout",
        "240",
        "--console",
        "raw",
        "--stdin-null",
        "--",
        "-c",
        command,
    ]
    # A guest may generate more console text than the host has RAM. Drain the
    # pipe continuously and retain a bounded diagnostic tail for the operator.
    tail = bytearray()
    lease = Path(run_dir) / "ci-placement.json"
    deadline = time.monotonic() + 300
    with subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=dict(os.environ, AGORA_TARGET_HOST=target, AGORA_PLACEMENT_FILE=str(lease), KYKEON_JJ="0"),
    ) as proc:
        try:
            with selectors.DefaultSelector() as events:
                events.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("thread CI guest timed out")
                    started = time.monotonic()
                    ready = events.select(min(remaining, 1))
                    try:
                        with lease.open() as receipt:
                            try:
                                fcntl.lockf(receipt, fcntl.LOCK_SH | fcntl.LOCK_NB)
                            except BlockingIOError:
                                if json.load(receipt).get("state") == "waiting":
                                    deadline += time.monotonic() - started
                    except FileNotFoundError:
                        pass
                    if not ready:
                        continue
                    data = os.read(proc.stdout.fileno(), 65536)
                    if not data:
                        break
                    tail.extend(data)
                    del tail[:-16384]
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    output = tail.decode(errors="replace")
    return code == 0 and "[application] agent exited with status 0" in output, output


def complete_landing(directory, number, commit, base, passed, output):
    gitdir = directory / "repo"
    with locked(directory) as state:
        item = landing(state, number)
        item["output"] = output
        if not passed:
            item["state"] = "failed"
            repo.git(gitdir, "update-ref", "-d", f"refs/heads/land/{number}", commit)
        else:
            item["state"] = "pending"
            if state["self_merge"] and repo.head(gitdir) == base:
                decide(directory, state, item, "merge")
        return dict(item)


def queue_note(directory, number, note):
    """Shows a landing waiting for a shared CI slot (ci_queue.py) where
    land --status prints its output."""
    with locked(directory) as state:
        item = landing(state, number)
        if item["state"] == "ci":
            item["output"] = note


@contextlib.contextmanager
def ci_receipt(directory):
    """Tells desktops about the thread's CI (lib/catalog.ml) while the body
    runs: ci.lease says "waiting" (for a slot) or "running", and counts only
    while this process holds its POSIX record lock, so a supervisor that dies
    leaves no CI behind. Yields what writes the phase.

    Closing any descriptor of the file drops the lock, so a thread's next
    landing must not open it before this one is done: leave the body before
    recording the landing's result."""
    with open(os.open(directory / "ci.lease", os.O_RDWR | os.O_CREAT, 0o600), "r+b", buffering=0) as lease:
        # the phases are equally long, so a reader never sees a partial one
        phase = lambda name: os.pwrite(lease.fileno(), name.encode() + b"\n", 0)
        phase("waiting")
        fcntl.lockf(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield phase


def waiting_note(ahead):
    if ahead == 0:
        return "Waiting for a shared CI slot: next in line."
    return f"Waiting for a shared CI slot: {ahead} landing{'s' if ahead != 1 else ''} ahead."


def run_landing_ci(directory, number, commit, base, config):
    passed, output = False, ""
    gitdir = directory / "repo"
    noted = False

    def waiting(ahead):
        nonlocal noted
        noted = True
        queue_note(directory, number, waiting_note(ahead))

    def still_waiting():
        # an operator stop or teardown ends the wait; a finished thread's
        # last landing still gets its turn
        return json.loads((directory / "thread.json").read_text())["state"] != "stopped"

    try:
        # landings with CI take turns for the registry's shared CI slots;
        # the wait doesn't count against the CI guest's time limit
        turn = ci_queue.slot(still_waiting, waiting) if config["ci"] else contextlib.nullcontext()
        receipt = ci_receipt(directory) if config["ci"] else contextlib.nullcontext(lambda _: None)
        with receipt as phase, turn:
            phase("running")
            if noted:
                queue_note(directory, number, "")
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                work = Path(tmp) / "work"
                work.mkdir()
                repo.materialize(repo.snapshot(gitdir, commit), work)
                if config["ci"]:
                    passed, output = run_ci(config["launcher"], work, tmp, config["ci"], config.get("targetHost", "auto"))
                else:
                    passed = True
    except ci_queue.Cancelled:
        output = "The thread stopped while this landing waited for a CI slot; land again."
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        output = str(exc)
    return complete_landing(directory, number, commit, base, passed, output)


def commit_landing(directory, state, base, changes, title, note):
    gitdir = directory / "repo"
    if canonical_agent(state.get("agent")) == "gremlin":
        if state.get("gitQuotaExceeded"):
            raise ValueError("gremlin Git object budget exceeded")
        charged = state.get("gitObjectBytesReserved", 0)
        try:
            charge = git_quota.reserve(gitdir, base, changes, title, note,
                                       git_quota.LIMIT - charged)
        except OverflowError as error:
            state.update(state="stopped", endedAt=time.time(), gitQuotaExceeded=True, summary=str(error))
            atomic(directory / "thread.json", json.dumps(state))
            raise ValueError(str(error)) from error
        state["gitObjectBytesReserved"] = charged + charge
        atomic(directory / "thread.json", json.dumps(state))
    return repo.commit_changes(gitdir, base, changes, title, note)


def submit(directory, request, schedule=None):
    gitdir = directory / "repo"
    with locked(directory) as state:
        if state.get("workerCapability") == "research":
            raise ValueError("research workers cannot land changes")
        base = request["base"]
        if not pending_base(state, base, repo.head(gitdir)):
            raise ValueError("stale base; run land --refresh")
        active = next((v for v in state["landings"] if v["state"] == "ci"), None)
        if active:
            raise ValueError(
                f"CI is running for land/{active['id']}; check its status first"
            )
        title = plan.line(request["title"])
        note = plan.line(request["note"])
        commit = commit_landing(directory, state, base, request["changes"], title, note)
        number = len(state["landings"]) + 1
        recorded = {
            "id": number,
            "base": base,
            "commit": commit,
            "title": title,
            "note": note,
            "state": "ci",
        }
        state["landings"].append(recorded)
        config = dict(state)
        repo.git(gitdir, "update-ref", f"refs/heads/land/{number}", commit)
    # CI can take minutes. Return the recorded landing and let the agent read
    # the finished state with land --status.
    if config["ci"]:
        worker = threading.Thread(
            target=run_landing_ci,
            args=(directory, number, commit, base, config),
            name=f"land-{number}",
        )
        if schedule is None:
            worker.start()
        else:
            schedule(worker)
        return dict(recorded)
    return run_landing_ci(directory, number, commit, base, config)
