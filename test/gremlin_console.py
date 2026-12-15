"""Check exact boundaries, append accounting, and durable guest stop state."""
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/threads"))
from console_quota import capture, rotate

with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    state = directory / "thread.json"
    state.write_text(json.dumps({"state": "running"}))
    log = directory / "console.log"
    capture(directory, io.BytesIO(b"123"), limit=4)
    capture(directory, io.BytesIO(b"4"), limit=4)
    assert log.read_bytes() == b"1234" and json.loads(state.read_text())["state"] == "running"
    capture(directory, io.BytesIO(b"x" * 5000), limit=4)
    assert log.read_bytes() == b"1234" and json.loads(state.read_text())["state"] == "stopped"

    log.write_bytes(b"previously unbounded")
    rotate(directory, limit=4)
    assert (directory / "durable-previous.log").read_bytes() == b"nded"
    assert not log.exists()
