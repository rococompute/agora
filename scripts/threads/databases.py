"""Coordinator-side database catalog and authorization. SQL runs only in Solo5."""

import fcntl
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

PROJECT = Path(
    os.environ.get(
        "SOMA_SQLITE_DIR", Path(__file__).resolve().parents[3] / "soma-sqlite"
    )
)
NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
USAGE = (
    "db create NAME | db grant NAME --thread ID|--market ID --access read-only|read-write"
    " | db revoke NAME --thread ID|--market ID | db grants NAME | db query NAME SQL"
)


@lru_cache(maxsize=1)
def engine():
    spec = importlib.util.spec_from_file_location(
        "soma_sqlite_volume", PROJECT / "volume.py"
    )
    volume = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(volume)
    return volume


def identity(root, kind, name):
    if kind not in ("thread", "market") or not NAME.fullmatch(name):
        raise ValueError("invalid database grantee")
    directory = root / "runtime" / name
    if kind == "market":
        # These participant credentials are randomly generated for each market.
        stamp = hashlib.sha256(
            (directory / "capabilities.json").read_bytes()
        ).hexdigest()
    else:
        cfg = json.loads((directory / "thread.json").read_text())
        if cfg["id"] != name:
            raise ValueError("thread identity mismatch")
        stat = directory.stat()
        stamp = (
            cfg.get("createdAt")
            or f"{stat.st_dev}-{stat.st_ino}-{getattr(stat, 'st_birthtime', '')}"
        )
    return f"{kind}/{name}/{stamp}"


def database_metadata(root, args):
    """Local operator metadata. The guest command dispatcher cannot call this entry point."""
    root = root.resolve(strict=True)
    if root.stat().st_uid != os.getuid():
        raise ValueError("registry access denied")
    catalog = root / "databases"
    if catalog.is_symlink():
        raise ValueError("invalid database catalog")

    def visible(d):
        files = (d / "volume", d / "grants.json")
        return (
            NAME.fullmatch(d.name)
            and not d.is_symlink()
            and d.is_dir()
            and d.stat().st_uid == os.getuid()
            and all(not f.is_symlink() and f.is_file() for f in files)
        )

    if args == ["list"]:
        if not catalog.exists():
            return []
        return [{"id": str(d), "name": d.name} for d in sorted(catalog.iterdir()) if visible(d)]
    if len(args) == 2 and args[0] == "schema" and NAME.fullmatch(args[1]):
        d = catalog / args[1]
        if visible(d):
            with (d / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                result = engine().execute(
                    d / "volume",
                    "SELECT name FROM main.sqlite_schema WHERE type='table' "
                    "AND name NOT GLOB 'sqlite_*' ORDER BY name",
                    False,
                )
                return {"id": str(d), "tables": [row[0] for row in result["rows"]]}
    raise ValueError("database unavailable")


def command(root, args, principal=None, admin=False):
    if len(args) < 2 or not NAME.fullmatch(args[1]):
        raise ValueError(USAGE)
    op, name, *flags = args
    if op != "query" and not admin:
        raise ValueError("database administration requires the group orchestrator")
    catalog = root / "databases"
    d = catalog / name
    if op == "create" and not flags:
        lib = engine()
        if not lib.IMAGE.is_file():
            raise ValueError("build soma-sqlite with scripts/build first")
        catalog.mkdir(mode=0o700, exist_ok=True)
        stage = Path(tempfile.mkdtemp(dir=catalog, prefix=".create-"))
        try:
            with (stage / "grants.json").open("w") as acl:
                acl.write("{}")
                acl.flush()
                os.fsync(acl.fileno())
            with (stage / "volume").open("wb") as disk:
                disk.truncate(lib.CAPACITY)
                os.fsync(disk.fileno())
            lib.sync_directory(stage)
            stage.rename(d)
            lib.sync_directory(catalog)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        return {"database": name}
    if not d.is_dir():
        raise ValueError("database unavailable")
    with (d / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        grants = json.loads((d / "grants.json").read_text())
        if op == "query" and len(flags) == 1:
            access = grants.get(principal)
            if access not in ("read-only", "read-write"):
                raise ValueError("database access denied")
            return engine().execute(d / "volume", flags[0], access == "read-write")
        if op == "grants" and not flags:
            return grants
        if (
            op not in ("grant", "revoke")
            or len(flags) not in (2, 4)
            or flags[0] not in ("--thread", "--market")
        ):
            raise ValueError(USAGE)
        kind, run = flags[0][2:], flags[1]
        if not NAME.fullmatch(run):
            raise ValueError("invalid run ID")
        prefix = f"{kind}/{run}/"
        grants = {k: v for k, v in grants.items() if not k.startswith(prefix)}
        if op == "grant":
            if (
                len(flags) != 4
                or flags[2] != "--access"
                or flags[3] not in ("read-only", "read-write")
            ):
                raise ValueError(USAGE)
            grants[identity(root, kind, run)] = flags[3]
        elif len(flags) != 2:
            raise ValueError(USAGE)
        path = d / "grants.tmp"
        with path.open("w") as f:
            json.dump(grants, f)
            f.flush()
            os.fsync(f.fileno())
        path.replace(d / "grants.json")
        engine().sync_directory(d)
        return {"database": name, "grants": grants}


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--operator"]:
            print(json.dumps(database_metadata(Path(sys.argv[2]), sys.argv[3:])))
            sys.exit(0)
        root, market, stamp = sys.argv[1:]
        principal = identity(Path(root), "market", market)
        if principal != f"market/{market}/{stamp}":
            raise ValueError("market incarnation changed")
        args = json.load(sys.stdin)
        if not isinstance(args, list) or not all(isinstance(v, str) for v in args):
            raise ValueError(USAGE)
        print(json.dumps(command(Path(root), args, principal)))
    except (ValueError, OSError, subprocess.SubprocessError, ImportError) as exc:
        sys.exit(str(exc))
