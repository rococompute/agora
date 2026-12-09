"""Git object plumbing. Guest paths never select a host destination."""

import base64
import os
import subprocess
import tempfile
from pathlib import Path


def git(repo, *args, data=None, env=None):
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", repo, *args],
        input=data,
        capture_output=True,
        check=True,
        env=env,
    ).stdout


def path_ok(name):
    if (
        not name
        or any(ord(c) < 32 or c in ":\\" for c in name)
        or any(
            part.rstrip(" .").casefold() in ("", ".git", ".jj") or part.startswith("~")
            for part in name.split("/")
        )
        or name.split("/")[0].casefold() in ("plan.md", "instructions.md", "goal.md")
    ):
        raise ValueError(f"unsupported or reserved workspace path: {name!r}")
    return name


def head(repo):
    return git(repo, "rev-parse", "refs/heads/main").decode().strip()


def snapshot(repo, commit):
    entries = []
    for record in git(repo, "ls-tree", "-rz", commit).split(b"\0"):
        if not record:
            continue
        meta, name = record.split(b"\t", 1)
        mode, kind, oid = meta.split()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise ValueError(f"unsupported Git mode {mode!r} for {name!r}")
        entries.append((path_ok(name.decode()), int(mode, 8), oid))
    blobs = git(
        repo, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, _, oid in entries)
    )
    cursor = 0
    files = {}
    for name, mode, oid in entries:
        end = blobs.index(b"\n", cursor)
        size = int(blobs[cursor:end].split()[2])
        cursor = end + 1
        files[name] = {
            "mode": mode,
            "data": base64.b64encode(blobs[cursor : cursor + size]).decode(),
        }
        cursor += size + 1
    return files


def materialize(files, desk):
    # desk is new, private and empty. Refuse case and normalization aliases on macOS.
    for name, entry in files.items():
        dest = desk / path_ok(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as f:
            f.write(base64.b64decode(entry["data"], validate=True))
        dest.chmod(entry["mode"] & 0o777)


def commit_changes(repo, base, changes, title, note):
    if not isinstance(changes, dict) or not changes:
        raise ValueError("no changes to land")
    with tempfile.TemporaryDirectory() as temp:
        env = dict(
            os.environ,
            GIT_INDEX_FILE=str(Path(temp) / "index"),
            GIT_AUTHOR_NAME="Agora",
            GIT_AUTHOR_EMAIL="thread@localhost",
            GIT_COMMITTER_NAME="Agora",
            GIT_COMMITTER_EMAIL="thread@localhost",
        )
        git(repo, "read-tree", base, env=env)
        rows = bytearray()
        for name, entry in sorted(
            changes.items(), key=lambda pair: pair[1] is not None
        ):
            path_ok(name)
            if entry is None:
                mode, oid = "0", "0" * len(base)
            else:
                mode = format(entry["mode"], "o")
                if mode not in ("100644", "100755"):
                    raise ValueError("expected regular file")
                oid = (
                    git(
                        repo,
                        "hash-object",
                        "-w",
                        "--stdin",
                        data=base64.b64decode(entry["data"], validate=True),
                    )
                    .decode()
                    .strip()
                )
            rows.extend(f"{mode} {oid}\t{name}\0".encode())
        git(repo, "update-index", "-z", "--index-info", data=rows, env=env)
        tree = git(repo, "write-tree", env=env).strip().decode()
        if tree == git(repo, "rev-parse", base + "^{tree}").decode().strip():
            raise ValueError("empty landing")
        return (
            git(repo, "commit-tree", tree, "-p", base, "-m", title, "-m", note, env=env)
            .decode()
            .strip()
        )
