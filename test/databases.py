"""Run with a built Agora, Kykeon, soma-sqlite and local vmnet service."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]


def exercise(tmp):
    root = tmp / "registry"
    seed = tmp / "seed"
    seed.mkdir()
    keep = tmp / "manager"
    keep.mkdir()
    (seed / "README.md").write_text("Fixture.\n")
    (keep / "GOAL.md").write_text("Exercise SQLite access.\n")
    env = dict(
        os.environ,
        AGORA_DISCOVERY_DIR=str(tmp / "discovery"), AGORA_HOME=str(root),
        KYKEON_DIR=str(SOURCE.parent / "kykeon"),
        KYKEON_JJ="0",
        KYKEON_BROKER_HOME=str(SOURCE.parent / "kykeon/build"),
    )

    def run(*args, check=True):
        p = subprocess.run(
            args, env=env, cwd=seed, capture_output=True, text=True, timeout=240
        )
        if check and p.returncode:
            raise AssertionError(f"{args}: {p.stderr} {p.stdout}")
        return p.stdout

    def cli(*args, **kwargs):
        return run(SOURCE / "agora", *args, **kwargs)

    def start(thread, marker):
        cli("thread", "start", thread)
        path = root / "runtime" / thread / "console.log"
        deadline = time.monotonic() + 100
        output = ""
        while time.monotonic() < deadline:
            if path.exists():
                output = path.read_text(errors="replace")
                if marker in output:
                    return output
            time.sleep(0.25)
        raise AssertionError(f"{thread}: {output[-2500:]}")

    run("git", "init", "-q")
    run("git", "add", ".")
    run(
        "git",
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@localhost",
        "commit",
        "-qm",
        "seed",
    )
    cli("init")
    cli(
        "market",
        "create",
        "study",
        "--disposable-agents",
        "--repo",
        seed,
        "--goal",
        keep / "GOAL.md",
        "--participant",
        "first=sh",
        "--participant",
        "second=sh",
    )
    cli(
        "thread",
        "new",
        "--id",
        "writer",
        "--agent",
        "sh",
        "--repo",
        seed,
        "--goal",
        keep / "GOAL.md",
        "--sh-command",
        'agora db query notes "CREATE TABLE sample(n)" && agora db query notes "INSERT INTO sample VALUES (42)" && echo WRITE_OK',
    )
    cli(
        "thread",
        "new",
        "--id",
        "manager",
        "--agent",
        "sh",
        "--workspace",
        keep,
        "--orchestrator",
        "--sh-command",
        "agora db create notes && agora db grant notes --thread writer --access read-write && "
        "agora db grant notes --market study --access read-only && echo GRANT_OK",
    )
    try:
        start("manager", "GRANT_OK")
        start("writer", "WRITE_OK")
        cli("market", "start", "study", "--no-agents")
        for participant in ("first", "second"):
            cli(
                "participant",
                "exec",
                "study",
                participant,
                'agora db query notes "SELECT n FROM sample" > rows && '
                'agora db query notes "DELETE FROM sample" > denied 2>&1; true',
            )
            assert json.loads(cli("workspace", "read", "study", participant, "rows"))[
                "rows"
            ] == [[42]]
            assert "authorized" in cli(
                "workspace", "read", "study", participant, "denied"
            )
        print(
            "Passed: lease-holder administration, thread writes, two market guests read and refused writes."
        )
    finally:
        cli("market", "stop", "study", check=False)
        for thread in ("writer", "manager"):
            cli("thread", "stop", thread, check=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="agora-db-test-") as directory:
        exercise(Path(directory))
