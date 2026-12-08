"""Exercise the disposable observer with a real resizable terminal."""
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

watch = Path(__file__).resolve().parents[1] / "scripts/watch-chat"
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    turns = root / "participant/turns"
    turn = turns / "one"
    turn.mkdir(parents=True)
    log = turn / "console.log"
    message = " ".join(f"word{i:02}" for i in range(20))
    log.write_text(json.dumps({"type": "item.completed", "item": {
        "id": "1", "type": "agent_message", "text": message}}) + "\n")
    tmux = ["tmux", "-S", str(root / "socket"), "-f", "/dev/null"]

    def run(*args):
        return subprocess.check_output([*tmux, *args], text=True)

    def capture(expected):
        for _ in range(50):
            text = run("capture-pane", "-p")
            if expected in text:
                return text
            time.sleep(.1)
        raise AssertionError(text)

    run("new-session", "-d", "-x", "72", "-y", "23",
        shlex.join([str(watch), str(turns.parent), "codex"]))
    try:
        narrow = capture("word19")
        run("resize-window", "-x", "99", "-y", "23")
        wide = capture("word19")
        assert narrow.splitlines() != wide.splitlines()
        for screen in (wide, narrow):
            assert message.replace(" ", "") in "".join(screen.split())
        next_turn = turns / "two"
        next_turn.mkdir()
        (next_turn / "console.log").write_text(json.dumps({"type": "item.completed", "item": {
            "id": "2", "type": "command_execution", "command": "echo resize-ok",
            "aggregated_output": "resize-ok", "exit_code": 0}}) + "\n")
        assert "Command" in capture("Output")
    finally:
        run("kill-server")
print("Passed: transcript reflow at 72 and 99 columns and live turn rotation")
