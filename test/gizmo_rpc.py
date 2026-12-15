"""Exercise the local relay, authorization, and revocation with real guest VMs."""
import http.client
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
import time

AGORA = Path(__file__).resolve().parents[1] / "agora"


def wait(probe):
    end = time.monotonic() + 60
    while time.monotonic() < end:
        if result := probe():
            return result
        time.sleep(0.15)
    raise AssertionError("timed out waiting for guest or relay")


def main(tmp):
    registry = tmp / "registry"
    env = dict(os.environ, AGORA_DISCOVERY_DIR=str(tmp / "discovery"), AGORA_HOME=str(registry), KYKEON_JJ="0", TERM="xterm-256color")

    def cli(*args, check=True):
        return subprocess.run([AGORA, "thread", *args], env=env, capture_output=True,
                              text=True, check=check, timeout=90)

    def new(name, *flags):
        home = tmp / name
        home.mkdir(exist_ok=True)
        (home / "GOAL.md").write_text("Wait for operator input.\n")
        cli("new", "--id", name, "--workspace", home, *flags)
        return registry / "runtime" / name

    def endpoint(directory):
        argv = json.loads(next(directory.glob("tmp*/terminal.json")).read_text())
        return argv[argv.index("--thread-inbox") + 1]

    def status(address, token):
        conn = http.client.HTTPConnection(address, timeout=3)
        try:
            conn.request("POST", "/gizmo-rpc", headers={"Authorization": "Bearer " + token})
            return conn.getresponse().status
        finally:
            conn.close()

    def orchestration_status(directory):
        conn = http.client.HTTPConnection(endpoint(directory), timeout=10)
        try:
            token = (directory / "token").read_text().strip()
            conn.request("POST", "/agora", json.dumps({"args":["ls"]}),
                         headers={"Authorization":"Bearer " + token})
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def attach(path):
        peer = socket.socket(socket.AF_UNIX)
        peer.settimeout(8)
        peer.connect(str(path))
        return peer

    def query(peer, reader, kind, ident="q", **fields):
        peer.sendall(json.dumps(dict(type=kind, id=ident, **fields)).encode() + b"\n")
        while event := json.loads(reader.readline()):
            if event.get("type") == "relay_error" or event.get("id") == ident:
                return event

    second = new("other", "--agent", "pi")
    worker = new("worker", "--agent", "sh")
    gizmo = new("gizmo", "--agent", "pi", "--orchestrator")
    path = gizmo / "gizmo-rpc.sock"
    try:
        assert cli("start", "worker", "--rpc", check=False).returncode
        assert cli("rpc", "worker", check=False).returncode
        cli("start", "other", "--rpc")
        wait((second / path.name).is_socket)
        cli("start", "worker")
        cli("start", "gizmo", "--rpc")
        wait(path.is_socket)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        other_token = (worker / "token").read_text().strip()
        assert status(endpoint(gizmo), other_token) == 403
        assert status(endpoint(worker), other_token) == 403
        assert not (worker / path.name).exists()
        assert orchestration_status(second) == 409
        assert orchestration_status(gizmo) == 200
        with attach(path) as peer, peer.makefile("rb") as reader:
            assert query(peer, reader, "get_state")["success"]
            # A second client shares the stream: it sees the first client's response too.
            with attach(path) as other, other.makefile("rb") as output:
                assert query(peer, reader, "get_state")["success"]
                while (event := json.loads(output.readline())).get("id") != "q":
                    pass
                assert event["success"]
                assert query(other, output, "get_messages", ident="other")["success"]
            # Drop the other client's response from this client's view of the stream.
            while json.loads(reader.readline()).get("id") != "other":
                pass
            assert query(peer, reader, "bash", command="unused")["type"] == "relay_error"
            assert query(peer, reader, "prompt", message="x", extra="x")["type"] == "relay_error"
            assert query(peer, reader, "prompt", message="x", streamingBehavior="later")["type"] == "relay_error"
        with attach(path) as peer, peer.makefile("rb") as reader:
            assert query(peer, reader, "get_messages")["success"]
            # Revoking orchestration does not end a chat.
            (registry / "group/orchestrator.json").unlink()
            assert orchestration_status(gizmo) == 409
            assert query(peer, reader, "get_state")["success"]
        with attach(second / path.name) as peer, peer.makefile("rb") as reader:
            assert query(peer, reader, "get_messages")["success"]
    finally:
        for name in ("worker", "other", "gizmo"):
            cli("teardown", name)
        subprocess.run([AGORA, "service", "stop"], env=env, check=True, capture_output=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="gizmo-rpc-") as tmp:
        main(Path(tmp))
    print("Named Pi RPC guests and lease-independent chat passed")
