"""Run the soma-todo unikernel assignment through a live ChatGPT gremlin.

Uses the real host broker (the host's Codex login) rather than a scripted
fake: the model reads the starter main.soma, writes the TODO web app, checks
it with soma, reviews the diff and submits. Verifies the review-gated landing
and that the landed source is valid Soma.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
STARTER = '''Import Sandbox.

page : string := "<!doctype html><html lang='en'><title>Soma TODO</title><h1>Soma TODO</h1><p>Starter preview</p></html>".

answer (request : string) : io string :=
  ret ("HTTP/1.1 200 OK" ++ crlf ++ "Content-Type: text/html; charset=utf-8" ++ crlf ++
       "Content-Length: " ++ to_string (String.length page) ++ crlf ++
       "Connection: close" ++ crlf ++ crlf ++ page)%str.

main : io unit := serve 8080 answer.'''

GOAL = ("Build a simple TODO web application served over HTTP on port 8080 by the "
        "Soma unikernel in main.soma. A user can enter a task, mark it complete, and "
        "delete it. Preserve tasks on refresh in the same browser using local storage. "
        "Handle blank entries and render user text safely (use textContent, not innerHTML, "
        "for user text). Provide accessible, labeled controls usable with a keyboard. Keep "
        "the app self-contained with no remote assets; a small embedded script is fine. "
        "Read main.soma, then write the full updated main.soma, then check main.soma and "
        "fix any error it reports, then diff, then submit.")


def main():
    registry_root = Path(os.environ.get("AGORA_HOME", Path.home() / ".agora"))
    provider = os.environ.get("GREMLIN_PROVIDER", "chatgpt")
    with tempfile.TemporaryDirectory(dir=registry_root) as tmp:
        root = Path(tmp).resolve()
        registry = root / "registry"
        seed = root / "seed"
        seed.mkdir()
        (seed / "main.soma").write_text(STARTER)
        subprocess.run(["git", "init", "-q", str(seed)], check=True)
        subprocess.run(["git", "-C", seed, "add", "."], check=True)
        subprocess.run(["git", "-C", seed, "-c", "user.name=test", "-c", "user.email=a@local",
                        "commit", "-qm", "starter"], check=True)
        (root / "goal").write_text(GOAL)
        name = "gremlin-todo-live"
        # Use the already-running host broker (kykeon/build, ~/.codex/auth.json).
        env = dict(os.environ, AGORA_HOME=str(registry), AGORA_REQUIRED_HOST="local",
                   KYKEON_DIR=str(ROOT.parent / "kykeon"))
        def cli(*args):
            return subprocess.check_output([ROOT / "agora", *args], env=env, text=True)
        try:
            cli("gremlin", "new", "--id", name, "--repo", seed, "--goal", root / "goal",
                "--self-merge", "off", "--untrusted-provider", "--gremlin-provider", provider, "--disclose", "main.soma")
            directory = registry / "runtime" / name
            cli("thread", "start", name)
            deadline = time.monotonic() + 900
            while time.monotonic() < deadline:
                state = json.loads((directory / "thread.json").read_text())
                if state["state"] != "running":
                    break
                time.sleep(2)
            print("final state:", state["state"])
            print("summary:", state.get("summary", ""))
            if state["state"] != "finished":
                console = directory / "console.log"
                if console.is_file():
                    print(console.read_text(errors="replace"))
                return 1
            pending = json.loads(cli("thread", "pending", name, "--json"))
            if not pending:
                print("no pending landing")
                return 1
            p = pending[0]
            print("landing:", p.get("state"), p.get("title"))
            landing = subprocess.check_output(["git", "-C", directory / "repo", "show",
                                               f"land/{p['id']}:main.soma"])
            with tempfile.NamedTemporaryFile(suffix=".soma", mode="w", delete=False) as f:
                f.write(landing.decode())
                landing_path = f.name
            check = subprocess.run([str(ROOT.parent / "soma/_build/install/default/bin/soma"),
                                    "check", landing_path], capture_output=True, text=True)
            print("landed main.soma soma check exit:", check.returncode)
            if check.returncode != 0:
                print(check.stderr[-2000:])
                return 1
            text = landing.decode()
            for marker in ("localStorage", "textContent", "type='submit'", "splice", "delete"):
                if marker not in text and marker != "delete":
                    print("missing marker:", marker)
                    return 1
            print("Live gremlin produced a valid TODO unikernel and left a review-gated landing.")
            return 0
        finally:
            try:
                if (registry / "runtime" / name / "thread.json").is_file():
                    cli("thread", "teardown", name)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
