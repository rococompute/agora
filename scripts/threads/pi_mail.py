"""Authenticated mail routing and the durable Pi turn / SMTP outbox."""
import hashlib
import json
import re
import subprocess
import uuid
from contextlib import contextmanager
from email.message import EmailMessage

from agent_names import canonical_agent
from delegation import IDENT, transaction

ADDRESS = re.compile(r"[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+")
SESSION_FILE = re.compile(r"[A-Za-z0-9_.-]{1,180}\.jsonl")
MESSAGE_ID = re.compile(r"<[^\s<>\x00-\x1f\x7f]{1,240}>")


def routes(root):
    path = root / "pi-mail.json"
    return json.loads(path.read_text()) if path.exists() else {}


def can_send(root, name):
    return any(route["thread"] == name and route.get("recipients") for route in routes(root).values())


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
        db.execute("""CREATE TABLE IF NOT EXISTS pi_outgoing (
            target TEXT, generation REAL, request TEXT, sender TEXT, recipient TEXT,
            subject TEXT, body TEXT, session TEXT, mid TEXT UNIQUE, parent TEXT, refs TEXT,
            status TEXT DEFAULT 'queued', PRIMARY KEY(target,generation,request))""")
        db.execute("""CREATE TABLE IF NOT EXISTS pi_notifications (
            turn TEXT PRIMARY KEY, original TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS pi_mail_sessions (
            target TEXT, generation REAL, session TEXT, snapshot TEXT,
            UNIQUE(target,generation,session))""")
        db.execute("""CREATE TABLE IF NOT EXISTS mail_notice_settings (
            target TEXT, generation REAL, enabled INTEGER NOT NULL,
            PRIMARY KEY(target,generation))""")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_arrivals'").fetchone():
            db.execute("""CREATE TABLE mail_arrivals (
                turn TEXT PRIMARY KEY REFERENCES pi_mail(turn), announced INTEGER NOT NULL DEFAULT 0)""")
            db.execute("INSERT INTO mail_arrivals(turn) SELECT turn FROM pi_mail WHERE answer IS NULL")
        elif "announced" not in {row["name"] for row in db.execute("PRAGMA table_info(mail_arrivals)")}:
            db.execute("ALTER TABLE mail_arrivals ADD COLUMN announced INTEGER NOT NULL DEFAULT 0")
        yield db


def notices_enabled(db, target, generation):
    row = db.execute("SELECT enabled FROM mail_notice_settings WHERE target=? AND generation=?",
                     (target, generation)).fetchone()
    return row is None or bool(row["enabled"])


def record_arrival(db, target, generation, turn):
    if notices_enabled(db, target, generation):
        db.execute("INSERT INTO mail_arrivals(turn) VALUES (?)", (turn,))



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
    refs = [ref for header in ("References", "In-Reply-To") for value in message.get_all(header, [])
            for ref in MESSAGE_ID.findall(str(value))]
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
            if canonical_agent(cfg.get("agent")) != "gremlin" and not (cfg.get("agent") == "pi" and cfg.get("workspace")):
                raise ValueError("recipient requires a named Pi workspace or gremlin thread")
            cfg = incarnation(root, cfg)
            original = None
            for ref in reversed(refs.split()[:-1]):
                original = db.execute("SELECT * FROM pi_outgoing WHERE mid=?", (ref,)).fetchone()
                if original:
                    if original["sender"] != recipient:
                        # Other agents can legitimately carry an ancestor's ID through the thread.
                        continue
                    if original["recipient"] != address.lower():
                        raise ValueError("reply sender is not the original correspondent")
                    if (original["target"], original["generation"]) != (target, cfg["createdAt"]):
                        raise ValueError("originating Pi thread no longer exists")
                    break
            else:
                original = None
            turn = uuid.uuid4().hex
            db.execute("""INSERT INTO pi_mail
                (turn,principal,recipient,mid,target,generation,address,subject,refs,body)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (turn,*key,target,cfg["createdAt"],address,subject,refs,body))
            record_arrival(db, target, cfg["createdAt"], turn)
            if original:
                notification(db, turn, original)
    return {"turn": turn, "thread": target}


def incarnation(root, cfg):
    if cfg.get("createdAt") is not None:
        return cfg
    # Registries predating createdAt keep the same runtime directory across boots.
    st = (root / "runtime" / cfg["id"]).stat()
    return dict(cfg, createdAt=f"dir-{st.st_dev}-{st.st_ino}-{getattr(st, 'st_birthtime', '')}")


def notification(db, turn, original):
    db.execute("INSERT INTO pi_notifications VALUES (?,?)", (turn,original["mid"]))
    db.execute("UPDATE pi_mail SET session=? WHERE turn=?", (original["session"],turn))


def save_session(db, cfg, data):
    session, snapshot = data["session"], data["snapshot"]
    if (not isinstance(session, str) or not SESSION_FILE.fullmatch(session)
            or not isinstance(snapshot,str) or not 0 < len(snapshot.encode()) <= 8*1024*1024):
        raise ValueError("invalid Pi session checkpoint")
    db.execute("INSERT OR REPLACE INTO pi_mail_sessions VALUES (?,?,?,?)",
               (cfg["id"],cfg["createdAt"],session,snapshot))


def gremlin_session(cfg):
    return "gremlin-" + hashlib.sha256(f"{cfg['id']}/{cfg['createdAt']}".encode()).hexdigest()[:32] + ".jsonl"


def originate(db, root, cfg, data, gremlin=False):
    fields = ("recipient", "subject", "body", "request_id")
    if not all(isinstance(data.get(key), str) for key in fields):
        raise ValueError("mail.send requires string recipient, subject, body and request_id")
    recipient = data["recipient"].lower()
    subject, body, request = (data[k] for k in fields[1:])
    parent = data.get("in_reply_to", "")
    if (not ADDRESS.fullmatch(recipient) or not IDENT.fullmatch(request)
            or not subject.strip() or len(subject) > 240 or any(ord(c) < 32 for c in subject)
            or not body.strip() or len(body.encode()) > 32*1024
            or not isinstance(parent, str) or (parent and not MESSAGE_ID.fullmatch(parent))):
        raise ValueError("invalid mail.send parameters")
    owners = [addr for addr, rule in routes(root).items()
              if rule["thread"] == cfg["id"] and recipient in rule.get("recipients", [])]
    if len(owners) != 1 or not ADDRESS.fullmatch(owners[0]):
        raise ValueError("recipient is not authorized for one sending mailbox")
    sender = owners[0]
    owner = (cfg["id"],cfg["createdAt"])
    existing = db.execute("SELECT * FROM pi_outgoing WHERE target=? AND generation=? AND request=?",
                          (*owner,request)).fetchone()
    if existing:
        if (recipient,subject,body,parent,data["session"]) != tuple(
                existing[k] for k in ("recipient","subject","body","parent","session")):
            raise ValueError("conflicting mail request_id")
        return {"message_id": existing["mid"], "status": "queued"}
    refs = ""
    if parent:
        incoming = db.execute("""SELECT refs FROM pi_mail WHERE target=? AND generation=?
            AND (session=? OR ?) AND address=? AND recipient=? AND mid=?""",
            (*owner,data["session"],gremlin and cfg.get("importPiHistory",False),recipient,sender,parent)).fetchone()
        if not incoming:
            raise ValueError("unknown reply in this Pi conversation")
        refs = incoming["refs"]
    if not gremlin:
        save_session(db,cfg,data)
    mid = f"<{uuid.uuid4().hex}@agora.localhost>"
    db.execute("""INSERT INTO pi_outgoing
        (target,generation,request,sender,recipient,subject,body,session,mid,parent,refs)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (*owner,request,sender,recipient,subject,body,data["session"],mid,parent,refs))
    return {"message_id": mid, "status": "queued"}


def runtime(root, cfg, operation, data):
    mini = canonical_agent(cfg.get("agent")) == "gremlin"
    if not enabled(root, cfg["id"]) or not (mini or (cfg.get("agent") == "pi" and cfg.get("workspace"))):
        raise ValueError("mail requires a configured agent mailbox")
    cfg = incarnation(root, cfg)
    with store(root) as db:
        owner = (cfg["id"], cfg["createdAt"])
        if operation == "notifications":
            if data:
                if set(data) != {"enabled"} or type(data["enabled"]) is not bool:
                    raise ValueError("expected a boolean enabled setting")
                db.execute("INSERT OR REPLACE INTO mail_notice_settings VALUES (?,?,?)",
                           (*owner, int(data["enabled"])))
                if not data["enabled"]:
                    db.execute("""DELETE FROM mail_arrivals WHERE turn IN
                        (SELECT turn FROM pi_mail WHERE target=? AND generation=?)""", owner)
            return {"enabled": notices_enabled(db, *owner)}
        if operation == "arrival":
            session = data.get("session")
            row = db.execute("""SELECT m.turn,m.mid,m.subject,m.address FROM pi_mail m
                JOIN mail_arrivals USING(turn) WHERE target=? AND generation=? AND announced=0
                AND (session IS NULL OR session=?) ORDER BY m.rowid LIMIT 1""",
                             (*owner,session)).fetchone()
            return dict(row) if row else {}
        if operation == "ack-arrival":
            db.execute("""UPDATE mail_arrivals SET announced=1 WHERE turn=? AND turn IN
                (SELECT turn FROM pi_mail WHERE target=? AND generation=?)""",
                       (data.get("turn"), *owner))
            return {}
        if mini:
            if operation == "send" and cfg.get("rpc") and cfg.get("workspace") and not cfg.get("restrictedGremlin"):
                return originate(db,root,cfg,dict(data,session=gremlin_session(cfg)),gremlin=True)
            if operation == "inbox":
                rows = db.execute("""SELECT turn,subject,address FROM pi_mail
                    WHERE target=? AND generation=? ORDER BY rowid DESC LIMIT 50""", owner)
                return {"messages": [dict(row) for row in rows]}
            if operation == "read":
                row = db.execute("""SELECT turn,subject,address,body,mid FROM pi_mail
                    WHERE target=? AND generation=? AND turn=?""", (*owner, data.get("turn"))).fetchone()
                if row:
                    return dict(row)
                raise ValueError("unknown mail turn")
            raise ValueError("unsupported mini agent mail operation")
        if operation == "send":
            return originate(db, root, cfg, data)
        session = data.get("session")
        row = db.execute("""SELECT m.*, n.original FROM pi_mail m LEFT JOIN pi_notifications n USING(turn)
            WHERE target=? AND generation=? AND answer IS NULL
            AND (? IS NULL OR session IS NULL OR session=?) ORDER BY m.rowid LIMIT 1""",
            (cfg["id"],cfg["createdAt"],session,session)).fetchone()
        if operation == "next":
            if not row:
                return {}
            item = {k: row[k] for k in ("turn","subject","address","body","session","original","mid")}
            notice = db.execute("SELECT announced FROM mail_arrivals WHERE turn=?", (row["turn"],)).fetchone()
            item["notify"] = notice is not None
            item["announced"] = bool(notice and notice["announced"])
            return item
        if not row or data.get("turn") != row["turn"]:
            raise ValueError("unknown active mail turn")
        session = data.get("session", "")
        snapshot = data.get("snapshot")
        if row["session"] and row["session"] != session:
            raise ValueError("Pi session changed during mail turn")
        answer = data.get("answer") if operation == "finish" else None
        if operation == "received" and row["original"]:
            answer = ""
        elif operation == "received" or (operation == "finish" and row["original"]):
            raise ValueError("invalid notification acknowledgement")
        if operation not in ("checkpoint","finish","received") or (operation == "finish" and
                (not isinstance(answer,str) or not answer.strip())):
            raise ValueError("invalid mail operation")
        save_session(db,cfg,data)
        db.execute("UPDATE pi_mail SET session=?,snapshot=?,answer=?,delivered=? WHERE turn=?",
                   (session,snapshot,answer,int(operation == "received"),row["turn"]))
        if operation in ("received", "finish"):
            db.execute("DELETE FROM mail_arrivals WHERE turn=?", (row["turn"],))
        # Retain only the latest recovery image for this session incarnation.
        db.execute("""UPDATE pi_mail SET snapshot=NULL WHERE target=? AND generation=?
            AND turn<>? AND answer IS NOT NULL AND snapshot IS NOT NULL""",
            (cfg["id"],cfg["createdAt"],row["turn"]))
        return {}


def recover(root, cfg, kept):
    """Restore the runtime's last durable conversation before booting the VM."""
    cfg = incarnation(root, cfg)
    with store(root) as db:
        owner = (cfg["id"],cfg["createdAt"])
        row = db.execute("""SELECT session,snapshot FROM pi_mail_sessions WHERE target=? AND generation=?
            ORDER BY (session IS (SELECT session FROM pi_mail WHERE target=? AND generation=?
                      AND answer IS NULL AND session IS NOT NULL ORDER BY rowid LIMIT 1)) DESC,
                      rowid DESC LIMIT 1""", (*owner,*owner)).fetchone()
        if not row:
            row = db.execute("""SELECT session,snapshot FROM pi_mail WHERE target=? AND generation=?
                AND snapshot IS NOT NULL ORDER BY rowid DESC LIMIT 1""", owner).fetchone()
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


def deliver(root, sendmail, routed=None):
    with store(root) as db:
        rows = db.execute("SELECT * FROM pi_mail WHERE answer IS NOT NULL AND delivered=0 ORDER BY rowid").fetchall()
        outgoing = db.execute("SELECT * FROM pi_outgoing WHERE status='queued' ORDER BY rowid").fetchall()
    failure = None
    for row in outgoing:
        if routed and not routed(row["sender"], row["recipient"]):
            continue
        message = EmailMessage()
        message["From"], message["To"] = row["sender"], row["recipient"]
        message["Subject"], message["Message-ID"] = row["subject"], row["mid"]
        if row["parent"]:
            message["In-Reply-To"], message["References"] = row["parent"], row["refs"]
        message.set_content(row["body"])
        try:
            subprocess.run([sendmail, "-i", "-f", row["sender"], "--", row["recipient"]],
                           input=message.as_bytes(), check=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            # Sendmail sysexits that definitively reject the message or recipient.
            if not isinstance(exc,subprocess.CalledProcessError) or exc.returncode not in (65,67,68,69,77):
                failure = exc
                continue
            with store(root) as db:
                turn = uuid.uuid4().hex
                db.execute("""INSERT INTO pi_mail
                    (turn,principal,recipient,mid,target,generation,address,subject,refs,body)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (turn,"transport",row["sender"],f"<{turn}@agora.localhost>",row["target"],
                     row["generation"],row["recipient"],"Delivery failed: "+row["subject"],row["mid"],
                     f"Mail to {row['recipient']} failed permanently (sendmail exit {exc.returncode})."))
                record_arrival(db, row["target"], row["generation"], turn)
                notification(db, turn, row)
                db.execute("UPDATE pi_outgoing SET status='failed' WHERE mid=?", (row["mid"],))
            continue
        with store(root) as db:
            db.execute("UPDATE pi_outgoing SET status='sent' WHERE mid=?", (row["mid"],))
    for row in rows:
        if routed and not routed(row["recipient"], row["address"]):
            continue
        message = EmailMessage()
        message["To"], message["From"] = row["address"], row["recipient"]
        message["Subject"] = row["subject"] if row["subject"].lower().startswith("re:") else "Re: " + row["subject"]
        message["Message-ID"] = f"<{row['turn']}@agora.localhost>"
        message["In-Reply-To"], message["References"] = row["mid"], row["refs"]
        message.set_content(row["answer"])
        try:
            subprocess.run([sendmail, "-i", "-f", row["recipient"], "--", row["address"]], input=message.as_bytes(), check=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            failure = exc
            continue
        with store(root) as db:
            db.execute("UPDATE pi_mail SET delivered=1 WHERE turn=?", (row["turn"],))
    if failure:
        raise failure
