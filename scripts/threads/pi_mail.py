"""Authenticated mail routing and the durable Pi turn / SMTP outbox."""
import json
import re
import subprocess
import uuid
from contextlib import contextmanager
from email.message import EmailMessage

from delegation import IDENT, transaction

ADDRESS = re.compile(r"[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+")
MESSAGE_ID = re.compile(r"<[^\s<>\x00-\x1f\x7f]{1,240}>")


def routes(root):
    path = root / "pi-mail.json"
    return json.loads(path.read_text()) if path.exists() else {}


def enabled(root, name):
    return any(route["thread"] == name for route in routes(root).values())


@contextmanager
def store(root):
    with transaction(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS pi_mail (
            turn TEXT PRIMARY KEY, principal TEXT, recipient TEXT, mid TEXT, target TEXT,
            generation REAL, address TEXT, subject TEXT, refs TEXT, body TEXT,
            session TEXT, snapshot TEXT, answer TEXT, delivered INTEGER DEFAULT 0,
            UNIQUE(principal,recipient,mid))""")
        yield db


def submit(root, principal, envelope, message, mid):
    recipient = envelope.lower()
    route = routes(root).get(recipient, {})
    address = route.get("senders", {}).get(principal, "")
    target = route.get("thread", "")
    if not (ADDRESS.fullmatch(recipient) and ADDRESS.fullmatch(address) and IDENT.fullmatch(target)):
        raise ValueError("unauthorized Pi recipient or sender")
    part = message.get_body(preferencelist=("plain",))
    if part is None:
        raise ValueError("Pi mail requires a plain-text body")
    subject = " ".join(str(message.get("Subject", "")).splitlines())
    body = part.get_content()
    if not body.strip():
        raise ValueError("empty Pi message")
    refs = MESSAGE_ID.findall(str(message.get("References") or message.get("In-Reply-To") or ""))
    refs = " ".join([*dict.fromkeys(ref for ref in refs if ref != mid), mid])
    with store(root) as db:
        key = (principal, recipient, mid)
        old = db.execute("SELECT * FROM pi_mail WHERE principal=? AND recipient=? AND mid=?", key).fetchone()
        if old:
            if (subject, refs, body) != tuple(old[k] for k in ("subject","refs","body")):
                raise ValueError("conflicting redelivery of Message-ID")
            turn, target = old["turn"], old["target"]
        else:
            path = root / "runtime" / target / "thread.json"
            cfg = json.loads(path.read_text()) if path.exists() else {}
            if cfg.get("agent") != "pi" or not cfg.get("workspace"):
                raise ValueError("recipient requires a named Pi workspace")
            turn = uuid.uuid4().hex
            db.execute("""INSERT INTO pi_mail
                (turn,principal,recipient,mid,target,generation,address,subject,refs,body)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (turn,*key,target,cfg["createdAt"],address,subject,refs,body))
    return {"turn": turn, "thread": target}


def runtime(root, cfg, operation, data):
    if cfg.get("agent") != "pi" or not cfg.get("rpc") or not cfg.get("workspace"):
        raise ValueError("mail requires an RPC Pi workspace")
    with store(root) as db:
        row = db.execute("""SELECT * FROM pi_mail WHERE target=? AND generation=? AND answer IS NULL
            ORDER BY rowid LIMIT 1""", (cfg["id"],cfg["createdAt"])).fetchone()
        if operation == "next":
            return {k: row[k] for k in ("turn","subject","address","body","session")} if row else {}
        if not row or data.get("turn") != row["turn"]:
            raise ValueError("unknown active mail turn")
        session = data.get("session", "")
        snapshot = data.get("snapshot")
        if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}\.jsonl",session) or
                (row["session"] and row["session"] != session) or
                not isinstance(snapshot,str) or len(snapshot.encode()) > 8*1024*1024):
            raise ValueError("invalid Pi session checkpoint")
        answer = data.get("answer") if operation == "finish" else None
        if operation not in ("checkpoint","finish") or (operation == "finish" and
                (not isinstance(answer,str) or not answer.strip())):
            raise ValueError("invalid mail operation")
        db.execute("UPDATE pi_mail SET session=?,snapshot=?,answer=? WHERE turn=?",
                   (session,snapshot,answer,row["turn"]))
        # Retain only the latest recovery image for this session incarnation.
        db.execute("""UPDATE pi_mail SET snapshot=NULL WHERE target=? AND generation=?
            AND turn<>? AND answer IS NOT NULL AND snapshot IS NOT NULL""",
            (cfg["id"],cfg["createdAt"],row["turn"]))
        return {}


def recover(root, cfg, kept):
    """Restore the runtime's last durable conversation before booting the VM."""
    with store(root) as db:
        row = db.execute("""SELECT session,snapshot FROM pi_mail WHERE target=? AND generation=?
            AND snapshot IS NOT NULL ORDER BY rowid DESC LIMIT 1""",
            (cfg["id"],cfg["createdAt"])).fetchone()
    if not row:
        return ["--continue"]
    name = "sessions/" + row["session"]
    path = kept.target(name)
    snapshot = row["snapshot"].encode()
    # A graceful VM checkpoint may already include later interactive messages.
    if path.is_symlink():
        raise ValueError("unexpected symlink for Pi session")
    existing = path.read_bytes() if path.is_file() else b""
    if not existing.startswith(snapshot):
        # JSON serialization by Pi may differ from the checkpoint serializer.
        # Compare complete entries and preserve newer operator/guest changes.
        saved = [json.loads(line) for line in snapshot.splitlines()]
        current = [json.loads(line) for line in existing.splitlines()]
        common = min(len(saved), len(current))
        if saved[:common] != current[:common]:
            raise ValueError("conflicting Pi session history: " + name)
        if len(saved) > len(current):
            kept.write(name, (0o600, snapshot))
    return ["--session", "/home/agent/work/" + name]


def deliver(root, sendmail):
    with store(root) as db:
        rows = db.execute("SELECT * FROM pi_mail WHERE answer IS NOT NULL AND delivered=0 ORDER BY rowid").fetchall()
    failure = None
    for row in rows:
        message = EmailMessage()
        message["To"], message["From"] = row["address"], row["recipient"]
        message["Subject"] = row["subject"] if row["subject"].lower().startswith("re:") else "Re: " + row["subject"]
        message["Message-ID"] = f"<{row['turn']}@agora.localhost>"
        message["In-Reply-To"], message["References"] = row["mid"], row["refs"]
        message.set_content(row["answer"])
        try:
            subprocess.run([sendmail, "-i", "--", row["address"]], input=message.as_bytes(), check=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            failure = exc
            continue
        with store(root) as db:
            db.execute("UPDATE pi_mail SET delivered=1 WHERE turn=?", (row["turn"],))
    if failure:
        raise failure
