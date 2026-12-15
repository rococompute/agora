import base64
import hmac
import json
import queue
import re
import secrets
import socketserver
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import threading
import pi_mail
import gizmo_rpc
import orchestrate
import repository
import gremlin
import sonic_pi
from plan import line, parse
from state import landing, locked, save_plan, submit


# The guest keyboard helper blocks in this read, then sleeps and polls again.
# Keep the wait short so the helper exits and the guest can run other commands.
input_wait = 0.2


class Inbox(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, directory, gateway="127.0.0.1"):
        self.directory = directory
        self.gateway = gateway
        self.sonic_lock = threading.Lock()
        self.sonic_played = False
        self.rpc_lock = threading.Lock()
        self.mail_lock = threading.Lock()
        self.browser_wake = None
        self.session = None
        self.ci_threads = []
        self.kept = None  # keep.Kept when the thread keeps its workspace
        self.backend = None
        # A vmnet gateway may only exist once the first VM boots.
        super().__init__(("", 0), Request)

    def schedule_ci(self, thread):
        self.ci_threads.append(thread)
        thread.start()

    def server_close(self):
        super().server_close()
        for thread in list(self.ci_threads):
            thread.join()

    def verify_request(self, connection, client_address):
        # The gateway can appear after bind when the first VM boots. Expose the
        # listener only on that local address (or the local compute relay).
        return connection.getsockname()[0] in (self.gateway, "127.0.0.1")

    def new_session(self):
        self.restricted_gremlin = bool(json.loads((self.directory / "thread.json").read_text()).get("restrictedGremlin"))
        token = secrets.token_hex(32)
        with self.sonic_lock, self.mail_lock:
            self.browser_wake = None
            self.mail_busy = False
            self.session = (token, queue.Queue(maxsize=128))
        return token


class Keyboard(socketserver.UnixStreamServer):
    """Writable clients are local users with access to the private thread directory."""

    request_queue_size = 64

    def __init__(self, directory, inbox):
        self.inbox = inbox
        path = directory / "keyboard.sock"
        path.unlink(missing_ok=True)
        super().__init__(path.name, KeyRequest)


class KeyRequest(socketserver.BaseRequestHandler):
    def handle(self):
        session = self.server.inbox.session
        if session:
            while data := self.request.recv(8192):
                session[1].put(data, timeout=2)


class Request(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *args):
        pass

    def handle_api(self):
        try:
            session = self.server.session
            if not session or not hmac.compare_digest(
                self.headers.get("Authorization", "").encode(),
                ("Bearer " + session[0]).encode(),
            ):
                return self.reply(403, {"error": "invalid thread token"})
            if self.server.restricted_gremlin:
                if self.command != "POST" or self.path != "/gremlin-submit":
                    return self.reply(403, {"error": "restricted gremlin inbox"})
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= gremlin.REQUEST_BYTES:
                    return self.reply(413, {"error": "invalid gremlin review size"})
                return self.reply(200, gremlin.finish(self.server.directory, json.loads(self.rfile.read(length)), session[0]))
            if self.command == "POST" and self.path == "/gizmo-rpc":
                return gizmo_rpc.serve(self, session)
            size = int(self.headers.get("Content-Length", "0"))
            if self.path == "/sonic-pi" and size > 4096:
                return self.reply(413, {"error": "deck command too large"})
            # A kept workspace's save carries up to 48 MiB of files as base64.
            if not 0 <= size <= 80 * 1024 * 1024:
                return self.reply(413, {"error": "request exceeds 80 MiB"})
            data = json.loads(self.rfile.read(size)) if size else {}
            d = self.server.directory
            route = (self.command, self.path)
            if route == ("POST", "/sonic-pi"):
                if not self.server.sonic_lock.acquire(blocking=False):
                    return self.reply(409, {"error": "another Sonic Pi command is in progress"})
                try:
                    if self.server.session is not session:
                        return self.reply(403, {"error": "expired thread token"})
                    cfg = json.loads((d / "thread.json").read_text())
                    if cfg.get("sonicPi") and isinstance(data, dict) and data.get("action") == "play":
                        self.server.sonic_played = True
                    result = sonic_pi.command(d, cfg, data)
                finally:
                    self.server.sonic_lock.release()
                return self.reply(200, result)
            if self.command == "POST" and self.path.startswith("/pi-mail/"):
                if not pi_mail.enabled(d.parent.parent, d.name):
                    raise ValueError("Pi mail is disabled for this thread")
                with self.server.mail_lock:
                    if self.server.session is not session:
                        return self.reply(403, {"error": "expired thread token"})
                    cfg = json.loads((d / "thread.json").read_text())
                    if cfg.get("state") != "running":
                        raise ValueError("Pi thread is stopped")
                    op = self.path.removeprefix("/pi-mail/")
                    result = pi_mail.runtime(d.parent.parent, cfg, op, data)
                    if op == "next":
                        self.server.mail_busy = bool(result)
                    elif op in ("finish", "received"):
                        self.server.mail_busy = False
                return self.reply(200, result)
            if route == ("GET", "/input"):
                try:
                    first = session[1].get(timeout=input_wait)
                except queue.Empty:
                    # A fresh poll acknowledges the last complete terminal write.
                    # Older pollers only understand ordinary keyboard input.
                    wake = self.server.browser_wake
                    ack = self.headers.get("X-Agora-Browser-Ack")
                    if wake and ack is not None and self.server.session is session:
                        delivery = wake.delivery(ack)
                        if delivery:
                            allocation, prompt = delivery
                            return self.reply(200, prompt, allocation)
                    return self.reply(200, b"")
                # One terminal color query can enqueue hundreds of short replies.
                # Drain an ordered, bounded batch before the guest sleeps again.
                chunks = [first]
                size = len(first)
                while size < 8192:
                    try:
                        chunk = session[1].get_nowait()
                    except queue.Empty:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                return self.reply(200, b"".join(chunks))
            if route == ("POST", "/merge-file"):
                # Git reads three ordinary temporary files; guest data is never a path.
                with tempfile.TemporaryDirectory() as tmp:
                    paths = []
                    for key in ("local", "base", "incoming"):
                        path = Path(tmp) / key
                        path.write_bytes(base64.b64decode(data[key], validate=True))
                        paths.append(path)
                    merged = subprocess.run(
                        [
                            "git",
                            "merge-file",
                            "-p",
                            "-L",
                            "local",
                            "-L",
                            "base",
                            "-L",
                            "main",
                            *paths,
                        ],
                        check=False,
                        capture_output=True,
                    )
                    if merged.returncode:
                        raise ValueError("overlapping or binary changes")
                    return self.reply(
                        200, {"data": base64.b64encode(merged.stdout).decode()}
                    )
            if route == ("POST", "/save"):
                kept = self.server.kept
                if kept is None:
                    raise ValueError(
                        "this thread's workspace isn't kept; land your work instead"
                    )
                tree = {
                    name: (
                        0o755 if int(f["mode"]) & 0o111 else 0o644,
                        base64.b64decode(f["data"] or "", validate=True),
                    )
                    for name, f in data["files"].items()
                }
                conflicts = kept.store(tree)
                return self.reply(200, {"saved": len(tree), "conflicts": conflicts})
            if route == ("POST", "/agora"):
                return self.reply(200, orchestrate.handle(d.name, data))
            if route in (("POST", "/land"), ("GET", "/checkout")) and not (
                d / "repo"
            ).is_dir():
                raise ValueError(
                    "this thread has no repository to land in; its workspace is kept "
                    "instead: run save"
                )
            if route[1] in ("/plan", "/done") and (d / "SYSTEM.md").is_file():
                raise ValueError("interactive Pi conversations have no plan")
            if route == ("POST", "/land"):
                return self.reply(200, submit(d, data, self.server.schedule_ci))
            with locked(d) as state:
                if route == ("GET", "/plan"):
                    result = {"plan": (d / "PLAN.md").read_text()}
                elif route == ("PUT", "/plan"):
                    if state.get("state") == "finished":
                        raise ValueError("thread already finished")
                    if (
                        "observed" in data
                        and data["observed"] != (d / "PLAN.md").read_text()
                    ):
                        raise ValueError(
                            "plan changed during this command; run plan and retry"
                        )
                    result = {
                        "plan": save_plan(
                            d, state, data["base"], data.get("plan"), data.get("args")
                        )
                    }
                elif route == ("GET", "/checkout"):
                    base = repository.head(d / "repo")
                    result = {
                        "base": base,
                        "files": repository.snapshot(d / "repo", base),
                    }
                elif route == ("GET", "/land"):
                    result = [{key: item[key] for key in ("id", "state", "commit", "title")}
                              for item in state.get("landings", [])]
                elif self.command == "GET" and re.fullmatch(
                    r"/land/[1-9][0-9]*", self.path
                ):
                    result = landing(state, int(self.path.split("/")[-1]))
                elif route == ("POST", "/done"):
                    _, items = parse((d / "PLAN.md").read_text())
                    unchecked = [str(n) for n, (mark, _, _) in items.items() if mark == " "]
                    if unchecked:
                        raise ValueError(
                            "Unchecked plan items: " + ", ".join(unchecked)
                            + ". Run plan done N for each completed item, then retry thread done."
                        )
                    state.update(state="finished", summary=line(data["summary"]))
                    result = {"summary": state["summary"]}
                else:
                    return self.reply(404, {"error": "unknown endpoint"})
            self.reply(200, result)
        except (
            ValueError,
            TypeError,
            KeyError,
            OSError,
            subprocess.SubprocessError,
        ) as e:
            self.reply(409, {"error": str(e)})

    def reply(self, status, value, allocation=None):
        raw = isinstance(value, bytes)
        body = value if raw else json.dumps(value).encode()
        self.send_response(status)
        self.send_header(
            "Content-Type", "application/octet-stream" if raw else "application/json"
        )
        if allocation:
            self.send_header("X-Agora-Browser-Wake", allocation)
        if raw and self.path == "/input":
            try:
                size = (self.server.directory / "terminal-size").read_text()
            except FileNotFoundError:
                size = ""
            if re.fullmatch(r"[1-9][0-9]{0,3} [1-9][0-9]{0,3}", size):
                self.send_header("X-Terminal-Size", size)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = handle_api
