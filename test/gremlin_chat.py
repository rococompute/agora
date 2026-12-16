"""Exercise a kept Gremlin RPC orchestrator against a deterministic model in Solo5."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/threads"))
import pi_mail


def broker(tokens):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert (
                self.headers["Authorization"].split()[-1] + " chatgpt"
                in tokens.read_text().splitlines()
            )
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = data["input"]
            latest = messages[-1].get("content", messages[-1].get("output"))
            assert data["tools"][0]["name"] == "run_bash"
            if latest.startswith("Read INSTRUCTIONS.md and GOAL.md"):
                answer = "```bash\nexport CHAT_MARKER=retained; echo goal-started\n```"
            elif latest == "Show the marker":
                answer = '```bash\nprintf "%s" "$CHAT_MARKER"\n```'
            elif "goal-started" in latest:
                answer = "Ready for follow-up."
            elif latest.startswith("exit 0") and "retained" in latest:
                answer = "The shell retained the marker."
            elif latest == "Show an example":
                answer = "Example only: \n```bash\nexit 9\n```"
            elif latest == "Create a worker":
                answer = "```bash\nagora thread new --id chat-worker --repo ./seed --agent sh --goal request.md\n```"
            elif latest == "Send test mail":
                answer = "```bash\nagora mail send peer@example.org Test Hello request-1\n```"
            elif latest.startswith("exit "):
                assert "exit 0" in latest, latest
                answer = (
                    "Mail queued." if '"queued"' in latest else "Worker chat-worker."
                )
            elif latest == "Which worker?":
                assert any(m.get("content") == "Worker chat-worker." for m in messages)
                answer = "The worker was chat-worker."
            else:
                assert latest.startswith("Email from "), latest
                answer = "Received the email."
            body = (
                "data: "
                + json.dumps(
                    dict(
                        type="response.completed",
                        response=dict(
                            status="completed",
                            output=[dict(type="function_call", name="run_bash", call_id="fixture",
                                         arguments=json.dumps({"command":answer[8:-4]}))] if answer.startswith("```bash\n") else [
                                dict(
                                    type="message",
                                    role="assistant",
                                    content=[dict(type="output_text", text=answer)],
                                )
                            ],
                        ),
                    )
                )
                + "\n\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("192.168.105.1", 0), Handler) as server:
        (tokens.parent / "port").write_text(str(server.server_port))
        server.serve_forever()


def exercise(base):
    registry = base / "registry"
    work = base / "work"
    work.mkdir()
    (work / "seed").mkdir()
    (work / "seed" / "README.md").write_text("Example repository.")
    (work / "request.md").write_text("Research the example repository.")
    (work / "GOAL.md").write_text("Assist the operator.")
    fixture = base / "auth-broker.py"
    fixture.symlink_to(Path(__file__).resolve())
    child = subprocess.Popen(
        [sys.executable, fixture, "--tokens", base / "broker.tokens", "serve"]
    )
    env = dict(
        os.environ,
        AGORA_HOME=str(registry),
        AGORA_DISCOVERY_DIR=str(base / "discovery"),
        KYKEON_BROKER_HOME=str(base),
        KYKEON_JJ="0",
    )

    def cli(*args):
        return subprocess.check_output(
            [ROOT / "agora", *args], env=env, text=True, timeout=100
        )

    def wait(check):
        end = time.monotonic() + 60
        while time.monotonic() < end:
            if v := check():
                return v
            time.sleep(0.15)
        raise TimeoutError("timed out waiting for fixture")

    def start():
        cli("thread", "start", "captain", "--rpc")
        wait((registry / "runtime/captain/gizmo-rpc.sock").is_socket)

    def query(kind, thread="captain", **fields):
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(40)
            peer.connect(str(registry / "runtime" / thread / "gizmo-rpc.sock"))
            with peer.makefile("rb") as reader:
                peer.sendall(
                    json.dumps(dict(type=kind, id="test", **fields)).encode() + b"\n"
                )
                answer = None
                while line := reader.readline():
                    event = json.loads(line)
                    if event.get("id") == "test":
                        assert event["success"], event
                        if kind != "prompt":
                            return event["data"]
                    if (
                        event["type"] == "message_end"
                        and event["message"]["role"] == "assistant"
                    ):
                        answer = event["message"]["content"][0]["text"]
                    if event["type"] == "agent_settled":
                        return answer
                raise EOFError("relay disconnected")

    try:
        wait((base / "port").is_file)
        env["BROKER_PORT"] = (base / "port").read_text()
        (base / "broker.pid").write_text(str(child.pid))
        cli("init")
        cli(
            "thread",
            "new",
            "--id",
            "captain",
            "--workspace",
            work,
            "--agent",
            "pi",
            "--orchestrator",
        )
        (work / "sessions").mkdir()
        (work / "sessions" / "old.jsonl").write_text(
            json.dumps(
                dict(
                    type="message",
                    id="a",
                    parentId=None,
                    message=dict(role="user", content="Previous conversation"),
                )
            )
            + "\n"
        )
        cli("thread", "set", "captain", "--agent", "gremlin")
        (registry / "pi-mail.json").write_text(
            json.dumps(
                {
                    "captain@example.org": {
                        "thread": "captain",
                        "senders": {"peer": "peer@example.org"},
                        "recipients": ["peer@example.org"],
                    }
                }
            )
        )
        start()
        assert (
            query("get_messages")["messages"][0]["content"][0]["text"]
            == "Previous conversation"
        )
        assert query("prompt", message="Create a worker") == "Worker chat-worker."
        assert (registry / "runtime/chat-worker/thread.json").is_file()
        for _ in range(2):
            assert query("prompt", message="Send test mail") == "Mail queued."
        with pi_mail.store(registry) as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM pi_outgoing WHERE target='captain'"
                ).fetchone()[0]
                == 1
            )
        cli("thread", "stop", "captain")
        msg = EmailMessage()
        msg["Subject"] = "Hello"
        msg.set_content("Please confirm receipt.")
        for _ in range(2):
            pi_mail.submit(
                registry, "peer", "captain@example.org", msg, "<one@example.org>"
            )
        start()

        def mail_done():
            with pi_mail.store(registry) as db:
                return (
                    db.execute("SELECT answer FROM pi_mail").fetchone()[0]
                    == "Received the email."
                )

        wait(mail_done)
        assert query("prompt", message="Which worker?") == "The worker was chat-worker."
        seen = query("get_messages")["messages"]
        assert sum(m["content"][0]["text"] == "Received the email." for m in seen) == 1
        assert {
            p.name
            for p in (registry / "runtime").iterdir()
            if (p / "thread.json").exists()
        } == {"chat-worker", "captain"}
        cli("thread", "stop", "captain")
        cli("thread", "new", "--id", "solo", "--agent", "gremlin", "--no-browser",
            "--repo", registry / "runtime/chat-worker/repo", "--goal", work / "request.md")
        cli("thread", "start", "solo")
        solo = registry / "runtime/solo"
        wait((solo / "gizmo-rpc.sock").is_socket)
        assert (solo / "PLAN.md").is_file()
        wait(lambda: not query("get_state", "solo")["isStreaming"])
        assert query("prompt", "solo", message="Show an example").startswith("Example only:")
        assert query("prompt", "solo", message="Show the marker") == "The shell retained the marker."
        history = query("get_messages", "solo")["messages"]
        assert sum(m.get("toolName") == "run_bash" for m in history) == 2
        cli("thread", "stop", "solo")
        cli("thread", "start", "solo")
        wait((solo / "gizmo-rpc.sock").is_socket)
        assert query("get_messages", "solo")["messages"] == history
        print(
            "Gremlin chat, worker creation, reconnect and offline mail passed",
            flush=True,
        )
    except BaseException:
        for name in ("supervisor.log", "console.log", "durable-previous.log"):
            p = registry / "runtime/captain" / name
            if p.exists():
                print(p.name, p.read_text(errors="replace")[-2200:], file=sys.stderr)
        raise
    finally:
        if (registry / "runtime/solo/thread.json").exists():
            cli("thread", "stop", "solo")
        if (registry / "runtime/captain/thread.json").exists():
            cli("thread", "stop", "captain")
        if (registry / "irmin").exists():
            cli("service", "stop")
        child.terminate()
        child.wait()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--tokens"]:
        broker(Path(sys.argv[2]))
    else:
        with tempfile.TemporaryDirectory(
            dir=Path.home() / ".agora/tmp", prefix="rpc-"
        ) as tmp:
            exercise(Path(tmp))
