"""Mail policy, turn replay, session recovery, and independent SMTP retries."""
import io
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from email import policy
from email.parser import BytesParser

adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/delegation-mail"))
mail = adapter["pi_mail"]
from keep import Kept


class Mail(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.address = "pi@example.org"
        (self.root/"pi-mail.json").write_text(json.dumps({
            self.address: {"thread":"research","senders":{"alice":"authorized@example.org"}}}))
        self.cfg = dict(agent="pi", workspace=str(self.root/"home"), id="research", rpc=True, createdAt=1)
        directory = self.root/"runtime/research"
        directory.mkdir(parents=True)
        (directory/"thread.json").write_text(json.dumps(self.cfg))
        self.raw = b"""From: fake@example.org
Reply-To: spoof@example.org
To: another@example.org
Message-ID: <first@example.org>
References: <earlier@example.org>
Subject: Question

/some-command is part of the question
"""

    def submit(self, raw=None, principal="alice", recipient=None):
        return adapter["submit"](self.root, principal, io.BytesIO(raw or self.raw), recipient or self.address)

    def test_handoff_and_mail_retry(self):
        for principal, recipient in [("other",self.address), ("alice","other@example.org")]:
            with self.assertRaises(ValueError):
                self.submit(principal=principal, recipient=recipient)
        receipt = self.submit()
        self.assertEqual(self.submit(), receipt)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.submit(self.raw+b"changed")
        turn = receipt["turn"]
        next_turn = mail.runtime(self.root,self.cfg,"next",{})
        self.assertEqual(next_turn["turn"],turn)
        self.assertTrue(next_turn["body"].startswith("/some-command"))
        self.assertFalse(mail.runtime(self.root,dict(self.cfg,createdAt=2),"next",{}))
        self.assertFalse(mail.runtime(self.root,dict(self.cfg,id="other"),"next",{}))
        with self.assertRaises(ValueError):
            mail.runtime(self.root,dict(self.cfg,rpc=False),"next",{})
        snapshot = '{"type":"session","id":"test"}\n'
        data = dict(turn=turn, session="test.jsonl", snapshot=snapshot)
        mail.runtime(self.root,self.cfg,"checkpoint",data)
        kept = Kept(self.root/"home",None)
        self.assertEqual(mail.recover(self.root,self.cfg,kept),["--session","/home/agent/work/sessions/test.jsonl"])
        self.assertEqual((kept.root/"sessions/test.jsonl").read_text(),snapshot)
        self.assertEqual(self.submit(),receipt)
        self.assertEqual(mail.runtime(self.root,self.cfg,"next",{})["session"],data["session"])
        mail.runtime(self.root,self.cfg,"finish",dict(data,answer="Could you clarify?"))
        self.assertFalse(mail.runtime(self.root,self.cfg,"next",{}))
        with patch("subprocess.run",side_effect=subprocess.CalledProcessError(1,"sendmail")) as failed:
            with self.assertRaises(subprocess.CalledProcessError):
                adapter["drain"](self.root,"sendmail")
        with patch("subprocess.run") as sent:
            adapter["drain"](self.root,"sendmail")
            adapter["drain"](self.root,"sendmail")
        sent.assert_called_once()
        self.assertEqual(sent.call_args,failed.call_args)
        self.assertEqual(sent.call_args.args[0][-1],"authorized@example.org")
        message = BytesParser(policy=policy.default).parsebytes(sent.call_args.kwargs["input"])
        self.assertEqual(message["In-Reply-To"],"<first@example.org>")
        self.assertEqual(message["References"],"<earlier@example.org> <first@example.org>")
        self.assertEqual(message.get_content().strip(),"Could you clarify?")
        with mail.store(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0],0)


if __name__ == "__main__":
    unittest.main()
