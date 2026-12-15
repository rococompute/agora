"""Preflight loose Git objects before allowing a gremlin landing to write them."""
import base64
import os
from pathlib import PurePosixPath

import repository


LIMIT = 32 * 1024 * 1024


def allocation(size, block):
    # A loose object includes its Git header and a zlib stream. Round up to
    # the filesystem allocation unit and reserve a fan-out directory block.
    raw = size + 64
    compressed = raw + (raw >> 12) + (raw >> 14) + (raw >> 25) + 13
    return ((compressed + block - 1) // block + 1) * block


def reserve(gitdir, base, changes, title, note, remaining):
    """Bound every blob, affected ancestor tree, and the final commit.

    Called while holding the thread lock. A crash can retain the reservation
    but cannot permit the same bytes to be spent twice.
    """
    if not isinstance(changes, dict) or not changes:
        raise ValueError("no changes to land")
    block = max(4096, os.statvfs(gitdir).f_frsize)
    needed = allocation(len(title.encode()) + len(note.encode()) + 1024, block)
    trees = {"": set()}
    for name, entry in changes.items():
        if not isinstance(name, str) or len(name.encode()) > 4096 or name.count("/") > 128:
            raise ValueError("unsupported gremlin landing path")
        repository.path_ok(name)
        if entry is not None:
            if entry["mode"] not in (0o100644, 0o100755):
                raise ValueError("expected regular file")
            size = len(base64.b64decode(entry["data"], validate=True))
            needed += allocation(size, block)
        parts = PurePosixPath(name).parts
        for index, part in enumerate(parts):
            parent = "/".join(parts[:index])
            trees.setdefault(parent, set()).add(part)
        if needed + len(trees) * block > remaining:
            raise OverflowError("gremlin Git object budget exceeded")

    paths = list(trees)
    queries = "".join(f"{base}:{path}\n" for path in paths).encode()
    rows = repository.git(gitdir, "cat-file", "--batch-check=%(objecttype) %(objectsize)", data=queries)
    for path, row in zip(paths, rows.splitlines(), strict=True):
        old_size = int(row[5:]) if row.startswith(b"tree ") else 0
        # Include one additional tree entry per changed child, even when it
        # replaces an entry already included in old_size. Allow SHA-256 IDs.
        growth = sum(len(name.encode()) + 42 for name in trees[path])
        needed += allocation(old_size + growth, block)
    if needed > remaining:
        raise OverflowError("gremlin Git object budget exceeded")
    return needed
