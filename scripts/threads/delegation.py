"""Coordinator-owned work queue shared by guest and mail submissions."""
import json
import os
import re
import subprocess
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from agent_names import canonical_agent

IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
TERMINAL = {"finished", "failed", "stopped", "removed"}


@contextmanager
def transaction(root):
    path = root / "delegation.sqlite"
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=20, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            owner TEXT, policy TEXT, request TEXT, worker TEXT UNIQUE, repo TEXT,
            capability TEXT, goal TEXT, agent TEXT, merge_policy TEXT, state TEXT,
            result TEXT, PRIMARY KEY(owner, request))""")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            worker TEXT, kind TEXT, detail TEXT, PRIMARY KEY(worker, kind))""")
        db.execute("""CREATE TABLE IF NOT EXISTS mail (
            worker TEXT PRIMARY KEY, owner TEXT, message TEXT, address TEXT, UNIQUE(owner,message))""")
        db.execute("""CREATE TABLE IF NOT EXISTS delivered (
            worker TEXT, kind TEXT, PRIMARY KEY(worker,kind))""")
        yield db
        db.commit()
    finally:
        db.close()


def policy(root, principal):
    try:
        grant = json.loads((root / "delegation.json").read_text())[principal]
    except (FileNotFoundError, KeyError):
        raise ValueError("delegation is disabled for this requester") from None
    if not isinstance(grant, dict):
        raise ValueError("invalid delegation grant")
    repos, workers = grant.get("repositories"), grant.get("workers")
    if (not isinstance(repos, list) or not all(isinstance(r, str) and IDENT.fullmatch(r) for r in repos)
            or not isinstance(workers, dict) or type(grant.get("self_merge")) is not bool
            or type(grant.get("concurrency")) is not int or grant["concurrency"] < 1):
        raise ValueError("invalid delegation grant")
    return grant


def summary(row):
    return {k: row[k] for k in ("request", "worker", "state", "result")}


def request(root, principal, owner, args, mail=None):
    if len(args) not in (2, 5) or not IDENT.fullmatch(args[1]):
        raise ValueError("work status ID | work submit ID REPO CAPABILITY GOAL")
    op, ident = args[:2]
    with transaction(root) as db:
        row = db.execute("SELECT * FROM jobs WHERE owner=? AND request=?", (owner, ident)).fetchone()
        if op == "status" and len(args) == 2:
            if row is None:
                raise ValueError("unknown request")
            return summary(row)
        if op != "submit" or len(args) != 5:
            raise ValueError("expected work submit ID REPO CAPABILITY GOAL")
        repo, capability, goal = args[2:]
        if mail:
            previous = db.execute("SELECT worker FROM mail WHERE owner=? AND message=?", (owner, mail[0])).fetchone()
            if previous and (not row or previous["worker"] != row["worker"]):
                raise ValueError("Message-ID already used for different work")
        if row is not None:
            if (repo, capability, goal) != tuple(row[k] for k in ("repo", "capability", "goal")):
                raise ValueError("request ID already used for different work")
            return summary(row)
        grant = policy(root, principal)
        if (not IDENT.fullmatch(repo) or repo not in grant["repositories"]
                or capability not in ("research", "coding") or capability not in grant["workers"]):
            raise ValueError("repository or worker capability outside grant")
        agent = canonical_agent(grant["workers"][capability])
        merge = capability == "coding" and agent != "gremlin" and grant["self_merge"]
        if (agent not in ("claude", "codex", "grok", "muse", "pi", "opencode", "prime", "gremlin")
                or not goal.strip() or len(goal.encode()) > 16384):
            raise ValueError("invalid worker policy or goal")
        worker = "work-" + uuid.uuid4().hex
        db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (owner, principal, ident, worker, repo, capability, goal, agent,
                    "on" if merge else "off", "queued", None))
        if mail:
            db.execute("INSERT INTO mail VALUES(?,?,?,?)", (worker, owner, *mail))
        db.execute("INSERT INTO events VALUES(?,?,?)", (worker, "accepted", "queued"))
        return {"request":ident, "worker":worker, "state":"queued", "result":None}


def transition(db, row, state, result=None):
    db.execute("UPDATE jobs SET state=?, result=? WHERE worker=?", (state,result,row["worker"]))
    kind = "started" if state == "running" else "terminal"
    db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?)",
               (row["worker"], kind, result or state))


def observe(root, db, row, removing=False):
    path = root / "runtime" / row["worker"] / "thread.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    if state and state.get("delegatedWorker") != row["worker"]:
        transition(db, row, "failed", "worker identity mismatch")
    elif state.get("state") == "finished":
        # A short job may finish between maintenance ticks.
        transition(db, row, "running")
        transition(db, row, "finished", state.get("summary"))
    elif removing:
        transition(db, row, "removed", "worker was removed")
    elif row["state"] == "running" and state.get("state") != "running":
        transition(db, row, "stopped", "worker stopped")
    return state


def before_remove(root, directory):
    if not (root / "delegation.sqlite").exists():
        return
    with transaction(root) as db:
        row = db.execute("SELECT * FROM jobs WHERE worker=?", (directory.name,)).fetchone()
        if row and row["state"] not in TERMINAL:
            observe(root, db, row, removing=True)


def maintain(cli):
    """Called with Agora's lifecycle lock. Reconcile creation/start after a crash."""
    root = cli.ROOT
    if not (root / "delegation.sqlite").exists():
        return
    with transaction(root) as db:
        for row in db.execute("SELECT * FROM jobs WHERE state='running'").fetchall():
            observe(root, db, row)
        for row in db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY rowid").fetchall():
            worker = row["worker"]
            state = observe(root, db, row)
            if state and state.get("delegatedWorker") != worker:
                continue
            if state.get("state") in ("running", "finished"):
                if state["state"] == "running":
                    transition(db, row, "running")
                continue
            try:
                grant = policy(root, row["policy"])
                if (row["repo"] not in grant["repositories"] or canonical_agent(grant["workers"].get(row["capability"])) != canonical_agent(row["agent"])
                    or (row["merge_policy"] == "on" and grant["self_merge"] is not True)):
                    raise ValueError("grant revoked")
                count = db.execute("SELECT count(*) FROM jobs WHERE policy=? AND state='running'",
                                   (row["policy"],)).fetchone()[0]
                if count >= grant["concurrency"]:
                    continue
                if not state:
                    with tempfile.TemporaryDirectory(dir=root) as tmp:
                        goal = Path(tmp) / "goal"
                        goal.write_text(row["goal"])
                        cli.new(SimpleNamespace(id=worker, workspace=None, orchestrator=False,
                            repo=cli.orchestrate.checkout(row["repo"]), goal=goal, agent=row["agent"],
                            pi_provider=None, pi_model=None, host="auto", browser=False, browser_host=None, ci="",
                            self_merge=row["merge_policy"], operator_edits="off", sh_command=None,
                            delegated_worker=worker, worker_capability=row["capability"]))
                cli.operate(SimpleNamespace(cmd="start", id=worker, rpc=False))
                transition(db, row, "running")
            except (ValueError, FileNotFoundError, subprocess.CalledProcessError) as e:
                transition(db, row, "failed", str(e))
