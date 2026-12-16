"""Exercise the restricted inbox independently of the model's tool parser."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

scripts = Path(__file__).resolve().parents[1] / "scripts/threads"
sys.path.insert(0, str(scripts))
from inbox import Inbox


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    seed = root / "source"
    seed.mkdir()
    for name, text in [("public", "Hello"), ("other", "private tenant data"), (".env", "test"),
                       ("private", "-----BEGIN PRIVATE KEY-----"), ("large", "x" * 32769)]:
        (seed / name).write_text(text)
    (seed / "alias").symlink_to("other")
    subprocess.run(["git", "init", "-q", seed], check=True)
    subprocess.run(["git", "-C", seed, "add", "."], check=True)
    subprocess.run(["git", "-C", seed, "-c", "user.name=Test", "-c", "user.email=test@local",
                    "commit", "-qm", "seed"], check=True)
    env = dict(os.environ, AGORA_HOME=str(root / "registry"))
    goal = root / "goal"
    goal.write_text("Edit public")
    args = [sys.executable, scripts / "cli.py", "new", "--agent", "gremlin",
            "--repo", seed, "--goal", goal, "--untrusted-provider", "--disclose"]
    for name in (".env", "../other", "/etc/mini-soma.cap", "alias", "private", "large", "absent"):
        assert subprocess.run([*args, name], env=env, capture_output=True).returncode != 0, name
    name = subprocess.check_output([*args, "public"], env=env, text=True).strip()
    directory = root / "registry/runtime" / name
    manifest = json.loads((directory / "gremlin-grant.json").read_text())
    assert manifest["files"] == [{"name": "public", "mode": 0o100644, "text": "Hello"}]
    config = directory / "thread.json"
    config.write_text(json.dumps(dict(json.loads(config.read_text()), state="running")))
    with Inbox(directory) as inbox:
        token = inbox.new_session()
        (directory / "token").write_text(token)
        worker = threading.Thread(target=inbox.serve_forever)
        worker.start()
        def send(method, path, payload=None, key=token):
            conn = http.client.HTTPConnection("127.0.0.1", inbox.server_port, timeout=5)
            try:
                conn.request(method, path, json.dumps(payload), {"Authorization": "Bearer " + key})
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()
        try:
            grant_path = directory / "gremlin-grant.json"
            grant_path.unlink()
            assert send("GET", "/checkout")[0] == 403
            grant_path.write_text(json.dumps(manifest))
            for route in ("/land", "/done", "/agora", "/pi-mail/next", "/checkout", "/gizmo-rpc"):
                assert send("POST", route)[0] == 403
            payload = {"base": manifest["base"], "files": {"public": "edit"}}
            assert send("POST", "/gremlin-submit", payload, key="wrong")[0] == 403
            assert send("POST", "/gremlin-submit", dict(payload, files={"other": "edit"}))[0] == 409
            assert send("POST", "/gremlin-submit", dict(payload, base="wrong"))[0] == 409
            assert send("POST", "/gremlin-submit", payload) == (200, {"landing": 1})
            assert send("POST", "/gremlin-submit", payload) == (200, {"landing": 1})
            assert send("POST", "/gremlin-submit", dict(payload, files={"public": "second"}))[0] == 409
            item, = json.loads(config.read_text())["landings"]
            assert item["state"] == "merged"
            assert subprocess.check_output(["git", "--git-dir", directory / "repo", "rev-parse", "main"], text=True).strip() == item["commit"]
        finally:
            inbox.shutdown()
            worker.join()
