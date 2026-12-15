"""The tmux pipe for gremlins. Only this process writes the active console."""
import os
import sys
from pathlib import Path

from state import locked


LOG_BYTES = 8 * 1024 * 1024


def capture(directory, source, limit=LOG_BYTES):
    with (directory / "console.log").open("ab", buffering=0) as out:
        remaining = max(0, limit - os.fstat(out.fileno()).st_size)
        while True:
            chunk = source.read1(min(65536, remaining + 1))
            if not chunk:
                return
            out.write(chunk[:remaining])
            if len(chunk) > remaining:
                with locked(directory) as state:
                    if state["state"] == "running":
                        state["state"] = "stopped"
                        state["summary"] = f"Gremlin console exceeded its {limit}-byte limit."
                return
            remaining -= len(chunk)


if __name__ == "__main__":
    capture(Path(sys.argv[1]), sys.stdin.buffer)
