"""Authenticated transport handoff and offline lifecycle delivery."""
import io
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/delegation-mail"))
work = adapter["delegation"]


class Mail(unittest.TestCase):
    def test_offline_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            principal = "mail:alice"
            grant = dict(repositories=["example"], workers={"research":"pi"},
                         concurrency=1, self_merge=False, address="alice@example.invalid")
            (root/"delegation.json").write_text(json.dumps({principal:grant}))
            raw = (b"From: someone-else@example.invalid\nMessage-ID: <job@example.invalid>\n"
                   b"Content-Type: application/json\n\n"
                   b'{"id":"check","repository":"example","capability":"research","goal":"Read the title"}')
            submit = adapter["submit"]
            with self.assertRaises(ValueError):
                submit(root,"stranger",io.BytesIO(raw))
            job = submit(root,"alice",io.BytesIO(raw))
            self.assertEqual(job, submit(root,"alice",io.BytesIO(raw)))
            with self.assertRaises(ValueError):
                submit(root,"alice",io.BytesIO(raw.replace(b'"check"', b'"another"')))
            with work.transaction(root) as db:
                row = db.execute("SELECT * FROM jobs").fetchone()
                work.transition(db,row,"running")
                work.transition(db,row,"finished","found the title")
            with self.assertRaises(subprocess.CalledProcessError):
                adapter["drain"](root,"/usr/bin/false")
            capture = root/"sendmail"
            capture.write_text("""#!/usr/bin/env python3
import email, sys
from pathlib import Path
m=email.message_from_binary_file(sys.stdin.buffer)
assert sys.argv[-1] == m['To'] == 'alice@example.invalid'
assert m['In-Reply-To'] == '<job@example.invalid>'
with (Path(__file__).parent/'replies').open('a') as f: print(m['Subject'],file=f)
""")
            capture.chmod(0o700)
            adapter["drain"](root,capture)
            adapter["drain"](root,capture)
            self.assertEqual((root/"replies").read_text().splitlines(),
                             ["Agora check "+s for s in ("accepted","started","terminal")])


if __name__ == "__main__":
    unittest.main()
