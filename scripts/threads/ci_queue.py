"""Shared CI slots: one first-come, first-served queue for every thread's CI.

Each landing's CI still boots its own fresh guest; the queue only decides
when. A registry has AGORA_CI_SLOTS slots (default 2, "0" for no limit), so
at most that many CI guests run at once however many threads land. Landings
take slots in the order they asked: only the oldest waiting landing may take
a free slot, so a later one never overtakes it.

The queue is a directory (AGORA_CI_QUEUE, or ci-queue in AGORA_HOME; with
neither, CI is not queued) shared by the threads' supervisors, which are
separate processes:

- counter: the next ticket number, under its own lock.
- NNNNNNNNNNNN.ticket: a waiting landing, locked by its owner for as long as
  it waits. A ticket nobody holds is left over from a supervisor that died,
  and whoever finds it removes it.
- slot-N: locked by the CI guest running in that slot.

Locks are flock(2) locks, so a crashed or killed supervisor gives back its
place in line and its slot with its open files.
"""

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path

POLL = 0.5  # seconds between looks at the queue while waiting
DEFAULT_SLOTS = 2


class Cancelled(Exception):
    """The landing stopped waiting (its thread was stopped)."""


def slots():
    raw = os.environ.get("AGORA_CI_SLOTS", str(DEFAULT_SLOTS)).strip()
    if not raw.isdigit():
        raise ValueError(f"AGORA_CI_SLOTS must be a whole number, not {raw!r}")
    return int(raw)


def directory():
    """The registry's queue directory, or None when CI isn't queued."""
    if explicit := os.environ.get("AGORA_CI_QUEUE"):
        return Path(explicit)
    if home := os.environ.get("AGORA_HOME"):
        return Path(home) / "ci-queue"
    return None


def _try_lock(path, mode="a+"):
    """An open file holding an exclusive lock on `path`, or None if another
    holder has it. Mode "r" doesn't create a missing file
    (FileNotFoundError)."""
    handle = path.open(mode)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def _take_ticket(queue):
    """Joins the back of the queue: a locked ticket file numbered after every
    other. Numbering and appearing in the directory happen under the counter
    lock, so tickets show up in number order."""
    with (queue / "counter").open("a+") as counter:
        fcntl.flock(counter, fcntl.LOCK_EX)
        counter.seek(0)
        number = int(counter.read().strip() or 0) + 1
        counter.seek(0)
        counter.truncate()
        counter.write(str(number))
        counter.flush()
        name = f"{number:012d}.ticket"
        # locked before it is visible, so it is never mistaken for a leftover
        staged = queue / f".{name}.{os.getpid()}"
        handle = staged.open("w")
        fcntl.flock(handle, fcntl.LOCK_EX)
        os.replace(staged, queue / name)
    return queue / name, handle


def _ahead(queue, mine):
    """How many live tickets are ahead of `mine`; removes leftovers."""
    count = 0
    for ticket in sorted(queue.glob("*.ticket")):
        if ticket.name >= mine.name:
            break
        try:
            held = _try_lock(ticket, "r")
        except FileNotFoundError:
            continue  # it just took a slot or was cleared
        if held is None:
            count += 1
            continue
        # nobody holds it: its supervisor is gone
        try:
            ticket.unlink()
        except FileNotFoundError:
            pass
        held.close()
    return count


@contextmanager
def slot(still_waiting=lambda: True, waiting=lambda ahead: None):
    """Holds a CI slot for the body, after waiting its turn in the queue.

    `still_waiting()` is asked while waiting; False gives up the place in line
    and raises Cancelled. `waiting(n)` is told how many landings are ahead
    whenever that changes (0 once this one is next and only lacks a free
    slot)."""
    count, queue = slots(), directory()
    if count == 0 or queue is None:
        yield
        return
    queue.mkdir(mode=0o700, parents=True, exist_ok=True)
    ticket, held = _take_ticket(queue)
    taken = None
    try:
        told = None
        while taken is None:
            ahead = _ahead(queue, ticket)
            if ahead == 0:
                for n in range(count):
                    taken = _try_lock(queue / f"slot-{n}")
                    if taken is not None:
                        break
            if taken is not None:
                break
            if ahead != told:
                waiting(ahead)
                told = ahead
            if not still_waiting():
                raise Cancelled()
            time.sleep(POLL)
        # out of the line before the guest runs: the next landing may now
        # wait for the next free slot
        ticket.unlink()
        held.close()
        held = None
        yield taken
    finally:
        if held is not None:
            try:
                ticket.unlink()
            except FileNotFoundError:
                pass
            held.close()
        if taken is not None:
            taken.close()


def status():
    """The queue as it stands: slots, slots in use and landings waiting."""
    count, queue = slots(), directory()
    report = {"slots": count, "queue": str(queue) if queue else None, "running": 0, "waiting": 0}
    if queue is None or not queue.is_dir():
        return report
    for path in queue.glob("slot-*"):
        held = _try_lock(path)
        if held is None:
            report["running"] += 1
        else:
            held.close()
    report["waiting"] = _ahead(queue, queue / "~")  # every live ticket
    return report

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        sys.exit("usage: ci_queue.py PROGRAM [ARG ...]")
    with slot() as lease:
        if lease is not None:
            # The CI supervisor owns this slot until it exits, including on a signal.
            os.set_inheritable(lease.fileno(), True)
        os.execvp(sys.argv[1], sys.argv[1:])
