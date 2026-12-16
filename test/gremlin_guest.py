"""Start a local restricted gremlin with a deterministic authenticated test broker."""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
GW = os.environ.get("KYKEON_GATEWAY", "192.168.105.1")


def broker(tokens, provider):
    turns = [
        (None, "list"),
        ("greeting.txt", "grep\nhello"),
        ("greeting.txt: hello", "read\n/etc/mini-soma.cap"),
        ("Unknown disclosed file.", "shell\necho unexpected"),
        ("Invalid tool or arguments.", "read\ngreeting.txt"),
        ("hello", "apply_patch\n*** Begin Patch\n*** Update File: greeting.txt\n@@\n-hello\n+hello reviewed\n*** End Patch"),
        ("Patched.", "diff"),
        ("greeting.txt", "status"),
        ("!jj not available.", "log"),
        ("!jj not available.", "check\ngreeting.txt"),
        ("!soma checker not available.", "submit"),
    ]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            chatgpt = provider == "chatgpt"
            assert self.path == ("/chatgpt/codex/responses" if chatgpt else "/deepseek/v1/messages")
            assert self.headers["Authorization"].split()[-1] + " " + provider in tokens.read_text().splitlines()
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert "private tenant marker" not in json.dumps(data)
            history = data["input" if chatgpt else "messages"]
            i = len(history) // 2
            expected, command = turns[i]
            if expected:
                if expected.startswith("!"):
                    assert history[-1]["content"] != expected[1:], data
                else:
                    assert history[-1]["content"] == expected, data
            message = {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "```tool\n" + command + "\n```"}]}
            event = {"type": "response.completed", "response": {"status": "completed", "output": [message]}}
            body = ("data: " + json.dumps(event) + "\r\n\r\n").encode()
            if not chatgpt:
                body = json.dumps({"content": [{"type": "text", "text": message["content"][0]["text"]}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer((GW, 0), Handler) as server:
        (tokens.parent / "port").write_text(str(server.server_port))
        server.serve_forever()


def check(provider):
    registry_root = Path(os.environ.get("AGORA_HOME", Path.home() / ".agora"))
    with tempfile.TemporaryDirectory(dir=registry_root) as tmp:
        root = Path(tmp).resolve()
        registry = root / "registry"
        seed = root / "seed"
        seed.mkdir()
        (seed / "greeting.txt").write_text("hello")
        (seed / "other.txt").write_text("private tenant marker")
        subprocess.run(["git", "init", "-q", str(seed)], check=True)
        subprocess.run(["git", "-C", seed, "add", "."], check=True)
        subprocess.run(["git", "-C", seed, "-c", "user.name=test", "-c", "user.email=a@local",
                        "commit", "-qm", "seed"], check=True)
        (root / "goal").write_text("Edit the greeting.")
        fixture = root / "auth-broker.py"
        fixture.symlink_to(Path(__file__).resolve())
        server = subprocess.Popen([sys.executable, fixture, "--tokens", root / "broker.tokens", "--provider", provider])
        name = "gremlin-test"
        env = dict(os.environ, AGORA_HOME=str(registry), KYKEON_BROKER_HOME=str(root),
                   AGORA_REQUIRED_HOST="local", KYKEON_DIR=str(ROOT.parent / "kykeon"))
        def cli(*args):
            return subprocess.check_output([ROOT / "agora", *args], env=env, text=True)
        try:
            (root / "broker.pid").write_text(str(server.pid) + "\n")
            for _ in range(100):
                if (root / "port").exists():
                    break
                time.sleep(.05)
            env["BROKER_PORT"] = (root / "port").read_text()
            cli("gremlin", "new", "--id", name, "--repo", seed, "--goal", root / "goal",
                "--self-merge", "off", "--untrusted-provider", "--gremlin-provider", provider, "--disclose", "greeting.txt")
            directory = registry / "runtime" / name
            cli("thread", "start", name)
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                state = json.loads((directory / "thread.json").read_text())
                if state["state"] != "running":
                    break
                time.sleep(.2)
            if state["state"] != "finished":
                detail = [(p.name,p.read_text(errors="replace")[-2500:]) for p in directory.glob("*.log")]
                raise AssertionError((state["state"], detail))
            result, = json.loads(cli("thread", "pending", name, "--json"))
            assert result["state"] == "pending" and "+hello reviewed" in result["diff"]
            assert subprocess.check_output(["git","-C",directory / "repo","show","main:greeting.txt"]) == b"hello"
            print("Restricted guest completed eleven model turns (list, regex grep, confined read, rejected shell, read, Codex apply_patch, diff, jj status, jj log, soma check, submit) and left one pending diff.")
        finally:
            try:
                if (registry / "runtime" / name / "thread.json").is_file():
                    cli("thread", "teardown", name)
            finally:
                server.terminate()
                server.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens", type=Path)
    parser.add_argument("--provider", choices=["chatgpt", "deepseek"], default="chatgpt")
    args = parser.parse_args()
    if args.tokens:
        broker(args.tokens, args.provider)
    else:
        check(args.provider)
