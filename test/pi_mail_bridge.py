"""Exercise the real local transport with separate registries and stopped guests."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

bridge = Path(__file__).resolve().parents[1] / "scripts/pi-mail-bridge"
mail = runpy.run_path(str(bridge))["pi_mail"]


class Bridge(unittest.TestCase):
    def test_private_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            endpoints = {}
            for name, peer in (("sender", "receiver"), ("receiver", "sender")):
                address, other = name+"@agents.localhost", peer+"@agents.localhost"
                root = Path(tmp)/name
                directory = root/"runtime"/name
                directory.mkdir(parents=True)
                cfg = dict(id=name, agent="pi", workspace=str(root/"home"), rpc=True, createdAt=1)
                (directory/"thread.json").write_text(json.dumps(cfg))
                (root/"pi-mail.json").write_text(json.dumps({address: dict(thread=name,
                    recipients=[other,"outside@example.org"], senders={peer:other})}))
                endpoints[address] = dict(registry=str(root),principal=name)
            config = Path(tmp)/"endpoints.json"
            config.write_text(json.dumps(endpoints))
            source = Path(tmp)/"sender"
            dest = Path(tmp)/"receiver"
            cfg = json.loads((source/"runtime/sender/thread.json").read_text())
            data = dict(session="s.jsonl", snapshot='{"type":"session"}\n',
                        body="Which repository?",subject="Work request",request_id="r1",
                        recipient="receiver@agents.localhost")
            mail.runtime(source,cfg,"send",data)
            mail.runtime(source,cfg,"send",dict(data,recipient="outside@example.org",request_id="r2"))
            command = [sys.executable,bridge,config]
            bad = subprocess.run([*command,"submit","sender@agents.localhost","-i","-f",
                                  "receiver@agents.localhost","--","sender@agents.localhost"])
            self.assertNotEqual(bad.returncode,0)
            for _ in range(2):
                subprocess.run([*command,"drain"],check=True)
            with mail.store(dest) as db:
                received = db.execute("SELECT principal,recipient,answer FROM pi_mail").fetchall()
                self.assertEqual([tuple(r) for r in received],[("sender","receiver@agents.localhost",None)])
            with mail.store(source) as db:
                self.assertEqual(dict(db.execute("SELECT request,status FROM pi_outgoing")),
                                 {"r1":"sent","r2":"queued"})


if __name__ == "__main__":
    unittest.main()
