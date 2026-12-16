"""Local chat client transport for one RPC-enabled Pi workspace.

Several local clients may attach at once (C12's chat, the watch's voice
endpoint): every client receives all of Pi's output, and each client's
commands reach Pi whole, one line at a time."""

import contextlib
import json
import os
import select
import socket
import sys
from pathlib import Path

import orchestrate
from agent_names import canonical_agent

SOCKET = "gizmo-rpc.sock"
MAX_COMMAND = 256 * 1024
MAX_CLIENTS = 8


def authorized(directory, state):
    return (
        directory.parent == orchestrate.ROOT / "runtime"
        and state.get("id") == directory.name
        and canonical_agent(state.get("agent")) in ("pi","gremlin")
        and not state.get("restrictedGremlin")
        and (bool(state.get("workspace")) or canonical_agent(state.get("agent")) == "gremlin")
    )


def active(directory):
    state = json.loads((directory / "thread.json").read_text())
    return state.get("rpc") and state["state"] == "running" and authorized(directory, state)


def command(line):
    value = json.loads(line)
    if not isinstance(value, dict):
        raise ValueError("expected a chat command")
    kind = value.get("type")
    fields = {"type", "id"}
    if kind == "prompt":
        fields.update(("message", "streamingBehavior"))
        if not isinstance(value.get("message"), str) or not value["message"].strip():
            raise ValueError("prompt requires a message")
        # Another client's run may be streaming; queue rather than fail.
        if value.get("streamingBehavior", "followUp") not in ("steer", "followUp"):
            raise ValueError("streamingBehavior is steer or followUp")
    elif kind not in ("get_state", "get_messages", "abort"):
        raise ValueError("unsupported chat command")
    if value.keys() - fields or ("id" in value and not isinstance(value["id"], str)):
        raise ValueError("invalid chat command fields")
    return json.dumps(value, ensure_ascii=True).encode() + b"\n"


def error(message):
    return json.dumps({"type": "relay_error", "message": message}).encode() + b"\n"


def serve(request, session):
    inbox = request.server
    directory = inbox.directory
    if not active(directory) or not inbox.rpc_lock.acquire(blocking=False):
        return request.reply(403, {"error": f"Chat relay unavailable for {directory.name}"})
    try:
        # The supervisor works in its mode-0700 runtime directory. Use a short
        # relative path because macOS limits sockaddr_un to 104 bytes.
        path = Path(SOCKET)
        with socket.socket(socket.AF_UNIX) as listener:
            path.unlink(missing_ok=True)
            try:
                listener.bind(SOCKET)
                path.chmod(0o600)
                listener.listen(1)
                request.send_response(200)
                request.end_headers()
                request.wfile.flush()
                request.close_connection = True
                allowed = lambda: inbox.session is session and active(directory)
                if canonical_agent(json.loads((directory/"thread.json").read_text())["agent"]) == "gremlin":
                    import gremlin_chat
                    gremlin_chat.serve(request.connection,listener,inbox,allowed,command)
                else:
                    pump(request.connection,listener,allowed,lambda: inbox.mail_busy)
            finally:
                path.unlink(missing_ok=True)
    finally:
        inbox.rpc_lock.release()


class Client:
    def __init__(self, skip_partial):
        self.pending = bytearray()
        # Join Pi's stream at a JSONL boundary, even mid-way through a large record.
        self.skip_partial = skip_partial


def pump(guest, listener, allowed, mail_busy=lambda: False):
    clients = {}
    boundary = True
    guest.settimeout(2)

    def drop(peer):
        clients.pop(peer, None)
        peer.close()

    try:
        while allowed():
            ready, _, _ = select.select([guest, listener, *clients], [], [], 0.5)
            if guest in ready:
                chunk = guest.recv(65536)
                if not chunk:
                    return
                boundary = chunk.endswith(b"\n")
                for peer, client in list(clients.items()):
                    data = chunk
                    if client.skip_partial:
                        _, newline, data = data.partition(b"\n")
                        client.skip_partial = not newline
                    if data:
                        try:
                            peer.sendall(data)
                        except OSError:
                            drop(peer)
            for peer in [p for p in ready if p in clients]:
                client = clients[peer]
                try:
                    chunk = peer.recv(65536)
                    if not chunk:
                        drop(peer)
                        continue
                    client.pending.extend(chunk)
                    while b"\n" in client.pending:
                        line, _, rest = client.pending.partition(b"\n")
                        client.pending = bytearray(rest)
                        if len(line) > MAX_COMMAND:
                            raise ValueError("command too large")
                        try:
                            record = command(line)
                            if mail_busy() and json.loads(record)["type"] in ("prompt", "abort"):
                                raise ValueError("Pi is handling a mail turn; retry when idle")
                        except (ValueError, RecursionError) as exc:
                            peer.sendall(error(str(exc)))
                            continue
                        if not allowed():
                            return
                        try:
                            guest.sendall(record)
                        except OSError:
                            # A partial record cannot be resumed on the same Pi stream.
                            return
                    if len(client.pending) > MAX_COMMAND:
                        raise ValueError("command too large")
                except (OSError, ValueError):
                    drop(peer)
            if listener in ready:
                peer, _ = listener.accept()
                peer.settimeout(1)
                if len(clients) >= MAX_CLIENTS:
                    with peer, contextlib.suppress(OSError):
                        peer.sendall(error(f"{MAX_CLIENTS} clients are already attached"))
                else:
                    clients[peer] = Client(skip_partial=not boundary)
    finally:
        for peer in clients:
            peer.close()


def attach(directory):
    if not active(directory):
        raise ValueError("RPC requires the running Pi workspace in RPC mode")
    os.chdir(directory)
    with socket.socket(socket.AF_UNIX) as peer:
        try:
            peer.connect(SOCKET)
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            raise ValueError("Pi RPC is starting or disconnected") from exc
        inputs = [peer, sys.stdin.buffer]
        while True:
            ready, _, _ = select.select(inputs, [], [])
            if peer in ready:
                data = peer.recv(65536)
                if not data:
                    return
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            if sys.stdin.buffer in ready:
                data = os.read(0, 65536)
                if data:
                    peer.sendall(data)
                else:
                    inputs.remove(sys.stdin.buffer)
