"""Exercise the host grant and the authenticated Pi tool endpoint without audio hardware."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/threads"
sys.path.insert(0, str(SCRIPTS))
from inbox import Inbox
from sonic_pi import packet


class Decks(unittest.TestCase):
    def test_grant_and_commands(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as osc:
            base = Path(temp).resolve()
            workspace = base / "workspace"
            workspace.mkdir()
            env = dict(os.environ, AGORA_HOME=str(base / "registry"))
            music = base / "music"
            music.mkdir()
            (music / "track.wav").touch()
            (music / "elsewhere.wav").symlink_to(workspace / "GOAL.md")
            (workspace / "GOAL.md").write_text("Play music.")
            def cli(*args):
                return subprocess.run([sys.executable, SCRIPTS / "cli.py", *args], env=env,
                                      capture_output=True, text=True, check=True)
            cli("new", "--workspace", workspace, "--id", "dj", "--agent", "pi")
            self.assertFalse(json.loads(cli("status", "dj").stdout)["sonicPiEnabled"])
            osc.bind(("127.0.0.1", 0))
            cli("sonic-pi", "dj", "--library", music, "--port", str(osc.getsockname()[1]))
            directory = base / "registry/runtime/dj"
            config = directory / "thread.json"
            cfg = json.loads(config.read_text())
            cfg["state"] = "running"
            config.write_text(json.dumps(cfg))
            with Inbox(directory) as inbox:
                token = inbox.new_session()
                threading.Thread(target=inbox.serve_forever, daemon=True).start()
                def request(params, auth=token):
                    req = Request(f"http://127.0.0.1:{inbox.server_port}/sonic-pi",
                                  data=json.dumps(params).encode(), headers={"Authorization": "Bearer " + auth})
                    with urlopen(req, timeout=3) as response:
                        return json.load(response)
                try:
                    with self.assertRaises(HTTPError) as refused:
                        request({"action":"list"}, "wrong")
                    self.assertEqual(refused.exception.code, 403)
                    refused.exception.close()
                    self.assertEqual(request({"action":"list"}), {"tracks":["track.wav"]})
                    for params in ({"action":"play","track":"../track.wav","deck":"a"},
                                   {"action":"stop","deck":"other"}, {"action":"gain","deck":"b","gain":2}):
                        with self.assertRaises(HTTPError) as invalid:
                            request(params)
                        invalid.exception.close()
                    def acknowledge():
                        first, _ = osc.recvfrom(8192)  # Lose one UDP cue.
                        data, source = osc.recvfrom(8192)
                        self.assertEqual(first, data)
                        self.assertIn(cfg["sonicPi"]["session"].encode(), data)
                        self.assertIn(str(music / "track.wav").encode(), data)
                        # Port is the first argument; the next padded OSC string is the nonce.
                        offset = data.index(b",")
                        args_start = (data.index(b"\0", offset) + 4) & ~3
                        nonce = data[args_start + 4:].split(b"\0", 1)[0].decode()
                        osc.sendto(packet("/agora/ack", nonce, "ok"), source)
                    worker = threading.Thread(target=acknowledge, daemon=True)
                    worker.start()
                    self.assertEqual(request({"action":"play","deck":"a","track":"track.wav"}),
                                     {"status":"acknowledged"})
                    worker.join(1)
                    cfg["state"] = "stopped"
                    config.write_text(json.dumps(cfg))
                    with self.assertRaises(HTTPError) as disabled:
                        request({"action":"list"})
                    disabled.exception.close()
                    cli("sonic-pi", "dj", "--off")
                    cfg = json.loads(config.read_text())
                    self.assertNotIn("sonicPi", cfg)
                    cfg["state"] = "running"
                    config.write_text(json.dumps(cfg))
                    with self.assertRaises(HTTPError) as disabled:
                        request({"action":"list"})
                    disabled.exception.close()
                finally:
                    inbox.shutdown()


if __name__ == "__main__":
    unittest.main()
