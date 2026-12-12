"""Live Pi A -> offline A -> Pi B -> restored A, using a local test mail transport."""
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
A, B = "a@example.invalid", "b@example.invalid"


def wait(probe, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(.25)
    raise AssertionError(f"timed out: {probe}")


def main(tmp):
    root = tmp / "registry"
    root.mkdir()
    env = dict(os.environ, AGORA_HOME=str(root), KYKEON_JJ="0", TERM="xterm-256color")
    def cli(*args):
        subprocess.run([REPO/"agora","thread",*args],check=True,env=env,timeout=90)
    def row(sql):
        with sqlite3.connect(root/"delegation.sqlite") as db:
            return db.execute(sql).fetchone()
    def drain():
        subprocess.run([REPO/"scripts/delegation-mail","drain","--sendmail",transport],env=env,check=True)
    transport = tmp/"sendmail"
    transport.write_text(f"""#!/usr/bin/env python3
import subprocess,sys
from pathlib import Path
data=sys.stdin.buffer.read()
sender,receiver=sys.argv[3],sys.argv[-1]
assert (sender,receiver) in [({A!r},{B!r}),({B!r},{A!r})]
with Path({str(tmp/"wire")!r}).open('a') as out: print(sender,receiver,file=out)
for i in range(2):
 subprocess.run([{str(REPO/"scripts/delegation-mail")!r},'submit','--principal',sender,'--recipient',receiver],input=data,check=True,stdout=subprocess.DEVNULL)
""")
    transport.chmod(0o700)
    (root/'pi-mail.json').write_text(json.dumps({
        A:dict(thread='alice',senders={B:B},recipients=[B]),
        B:dict(thread='bob',senders={A:A})}))
    try:
        for name in ("alice","bob"):
            home = tmp/name
            home.mkdir()
            (home/"GOAL.md").write_text("Answer briefly. Use mail_send when asked to send email.")
            cli("new","--workspace",str(home),"--agent","pi","--id",name,"--pi-provider","chatgpt")
        cli("start","alice","--rpc")
        path=root/"runtime/alice/gizmo-rpc.sock"
        wait(path.is_socket)
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(str(path))
            client.sendall(json.dumps(dict(type="prompt",id="test",message=
                f"Use mail_send to send to {B}, subject Count, body 'Reply with exactly APRICOT.', request_id fruit1. Then say queued.")).encode()+b"\n")
            original, session=wait(lambda: row("SELECT mid,session FROM pi_outgoing"))
        cli("stop","alice")
        drain()
        cli("start","bob","--rpc")
        wait(lambda: row("SELECT answer FROM pi_mail WHERE target='bob' AND answer IS NOT NULL"))
        drain()
        cli("stop","bob")
        assert row("SELECT count(*) FROM pi_mail WHERE target='alice' AND answer IS NULL")== (1,)
        cli("start","alice","--rpc")
        turn, saved, contents = wait(lambda: row("SELECT turn,session,snapshot FROM pi_mail WHERE target='alice' AND delivered=1"))
        assert saved == session
        events = [e for e in map(json.loads,contents.splitlines()) if e.get("details",{}).get("turn")==turn]
        assert len(events)==1 and "apricot" in events[0]["content"].lower(), events
        assert original in row("SELECT refs FROM pi_mail WHERE target='alice'")[0]
        drain()
        assert len((tmp/"wire").read_text().splitlines())==2
        assert row("SELECT count(*) FROM pi_outgoing")== (1,)
    finally:
        for name in ("alice","bob"):
            if (root/"runtime"/name/"thread.json").exists(): cli("teardown",name)
        subprocess.run([REPO/"agora","service","stop"],env=env,check=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="pi-exchange-") as directory:
        main(Path(directory))
    print("Two Pi sessions exchanged two emails across an offline restart.")
