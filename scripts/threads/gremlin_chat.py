"""Bind one authenticated Gremlin RPC worker to its kept conversation and mailbox."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat

import pi_mail

ENGINE = Path(__file__).resolve().parents[3] / "gremlin/rpc/session.py"


def engine():
    spec = importlib.util.spec_from_file_location("gremlin_rpc_session", ENGINE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mailbox(root, cfg, session):
    if not pi_mail.enabled(root, cfg["id"]):
        return
    with pi_mail.store(root) as db:
        owner = (cfg["id"], cfg["createdAt"])
        for row in session.db.execute(
            "SELECT id,mail,answer FROM turns WHERE mail IS NOT NULL AND state='finished' AND delivered=0"
        ):
            with db:
                db.execute(
                    """UPDATE pi_mail SET answer=?,delivered=CASE WHEN ?='' THEN 1 ELSE delivered END
                              WHERE target=? AND generation=? AND turn=? AND answer IS NULL""",
                    (row["answer"], row["answer"], *owner, row["mail"]),
                )
                db.execute(
                    "DELETE FROM mail_arrivals WHERE turn IN (SELECT turn FROM pi_mail WHERE target=? AND generation=? AND turn=?)",
                    (*owner, row["mail"]),
                )
            with session.db:
                session.db.execute(
                    "UPDATE turns SET delivered=1 WHERE id=?", (row["id"],)
                )
        rows = db.execute(
            """SELECT m.turn,m.address,m.subject,m.body,m.mid,n.original FROM pi_mail m
                             LEFT JOIN pi_notifications n USING(turn) WHERE target=? AND generation=? AND answer IS NULL
                             ORDER BY m.rowid LIMIT 8""",
            owner,
        ).fetchall()
        for row in rows:
            text = f"Email from {row['address']}\nMessage-ID: {row['mid']}\nSubject: {row['subject']}\n\n{row['body']}"
            session.enqueue(text, mail=row["turn"], notice=bool(row["original"]))
            db.execute(
                "UPDATE pi_mail SET session=COALESCE(session,?) WHERE turn=?",
                (pi_mail.gremlin_session(cfg), row["turn"]),
            )


def import_pi(session, kept, module):
    """Seed the most recent saved Pi branch once, using public conversation text."""
    if session.db.execute("SELECT 1 FROM memory").fetchone():
        return
    folder = kept.target("sessions")
    if folder.is_symlink() or not folder.is_dir():
        return
    files = [p for p in folder.glob("*.jsonl") if not p.is_symlink() and p.is_file()]
    if not files:
        return
    records = {}
    with max(files, key=lambda p: p.stat().st_mtime_ns).open() as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("id"):
                records[entry["id"]] = entry
    branch = []
    current = next(reversed(records), None)
    while current in records:
        entry = records.pop(current)
        current = entry.get("parentId")
        msg = entry.get("message") or {}
        if msg.get("role") not in ("user", "assistant"):
            continue
        content = msg.get("content", [])
        text = (
            content
            if isinstance(content, str)
            else "\n".join(b["text"] for b in content if b.get("type") == "text")
        )
        if text.strip():
            branch.append((msg["role"], text, msg.get("timestamp")))
    with session.db:
        for role, text, stamp in reversed(branch):
            item = module.message(role, text)
            if isinstance(stamp, int):
                item["timestamp"] = stamp
            session.record(item)
        session.remember(
            session.context()
            + [dict(role=r, content=t[-2048:]) for r, t, _ in reversed(branch[:12])]
        )
    session.events.clear()


def serve(worker, listener, inbox, allowed, validate):
    module = engine()
    d = inbox.directory
    cfg = pi_mail.incarnation(
        d.parent.parent, json.loads((d / "thread.json").read_text())
    )
    identity = hashlib.sha256(f"{d.resolve()}\0{cfg['createdAt']}".encode()).hexdigest()
    kept = inbox.kept
    goal_chat = cfg.get("goalChat", False)
    system = ("You are a general-purpose agent working on an Agora assignment. "
              "Use plan to track progress, land repository changes and verify the landing, "
              "then run thread done with a summary when the goal is met."
              if goal_chat else (d / "SYSTEM.md").read_text())
    for name in (("INSTRUCTIONS.md", "MEMORY.md") if kept else ()):
        path = kept.target(name)
        if path.is_file() and not path.is_symlink():
            system += "\n\n" + name + "\n" + path.read_text()
    folder = d / ".gremlin-sessions" if goal_chat else kept.target(".gremlin-sessions")
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("Gremlin sessions require an owner-only workspace directory")
    path = folder / ("chat.sqlite" if goal_chat else identity + ".sqlite")
    if any(
        (folder / (path.name + suffix)).is_symlink()
        for suffix in ("", "-wal", "-shm", "-journal")
    ):
        raise ValueError("unsafe Gremlin session path")
    limit = str(cfg.get("env", {}).get("MINI_SOMA_TURNS", "100000"))
    session = module.Session(path, system, int(limit) if limit.isdecimal() else 100000)
    if goal_chat:
        session.enqueue("Read INSTRUCTIONS.md and GOAL.md, then run plan and continue the thread.\n\n"
                        + (d / "GOAL.md").read_text(), key="assignment")
    if kept and cfg.get("importPiHistory"):
        import_pi(session, kept, module)
    module.pump(
        worker,
        session,
        allowed,
        listener=listener,
        mailbox=lambda s: mailbox(d.parent.parent, cfg, s),
        validate=lambda line: json.loads(validate(line)),
    )
