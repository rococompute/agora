"""A thread workspace the host keeps: a directory outside the runtime.

An ordinary thread's workspace is a copy of its repository that lasts one VM:
only landed work survives. A thread made with `--workspace DIR` instead
boots with DIR's files and writes them back to DIR at every checkpoint (the
guest's exit or timeout) and every `save`. DIR is outside `runtime/ID`, so
stopping, restarting, or tearing the thread down (closing it in C12) never
removes it.

DIR's `.git` and `.jj` stay on the host. `rococompute/` is rebuilt at each
boot from the sibling checkouts' documentation and never written back.
`PLAN.md` belongs to the thread's plan command; the host copies its canonical
plan into DIR. A file the operator changed on the host while the guest also
changed it keeps the operator's copy; the guest's goes to
`.conflicts/PATH` so nothing is lost.

Kykeon's workspace backend protocol (docs/WORKSPACE-PROTOCOL.md there):
length-prefixed field frames, `fetch` and `checkpoint`.
"""

import hashlib
import hmac
import os
import secrets
import shutil
import socketserver
import struct
import subprocess
import tempfile
import threading
from pathlib import Path, PurePosixPath

FRAME = 64 * 1024 * 1024
ENTRIES = 4096
TOTAL = 48 * 1024 * 1024
PER_FILE = 8 * 1024 * 1024
HOST_ONLY = (".git", ".jj", ".gremlin-sessions")
SOURCES = "rococompute"
CONFLICTS = ".conflicts"


def encode(fields):
    return struct.pack(">I", len(fields)) + b"".join(
        struct.pack(">I", len(f)) + f for f in fields
    )


def decode(blob):
    if len(blob) < 4:
        raise ValueError("short field frame")
    count = struct.unpack_from(">I", blob)[0]
    if count > 32768:
        raise ValueError("too many fields")
    pos, fields = 4, []
    for _ in range(count):
        if pos + 4 > len(blob):
            raise ValueError("short field length")
        size = struct.unpack_from(">I", blob, pos)[0]
        pos += 4
        if pos + size > len(blob):
            raise ValueError("short field")
        fields.append(blob[pos : pos + size])
        pos += size
    if pos != len(blob):
        raise ValueError("trailing fields")
    return fields


def checked(name):
    path = PurePosixPath(name)
    if (
        not name
        or path.is_absolute()
        or any(p in ("", ".", "..") for p in name.split("/"))
        or any(ord(c) < 32 for c in name)
    ):
        raise ValueError(f"unsafe workspace path: {name!r}")
    return name


def host_only(name):
    first = name.split("/")[0]
    return first in HOST_ONLY or first == SOURCES or name == "PLAN.md"


def digest(entry):
    return None if entry is None else hashlib.sha256(
        b"%o\0" % entry[0] + entry[1]
    ).hexdigest()


class Kept:
    """The directory, the last state the guest saw, and the merge rules."""

    def __init__(self, root, plan, sources=None, working_docs=False):
        self.root = Path(root)
        self.plan = Path(plan) if plan is not None else None
        self.sources = sources
        self.working_docs = working_docs
        self.lock = threading.Lock()
        self.base = {}

    # -- host directory

    def files(self, everything=False):
        """Regular files under the root, as {name: (mode, data)}."""
        found = {}
        for top, dirs, names in os.walk(self.root):
            rel = os.path.relpath(top, self.root)
            prefix = "" if rel == "." else rel.replace(os.sep, "/") + "/"
            dirs[:] = [
                d for d in dirs
                if not os.path.islink(os.path.join(top, d))
                and (everything or not host_only(prefix + d))
                and (prefix + d).split("/")[0] not in HOST_ONLY
            ]
            for n in names:
                name = prefix + n
                full = os.path.join(top, n)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                if not everything and host_only(name):
                    continue
                st = os.stat(full)
                with open(full, "rb") as f:
                    found[name] = (0o755 if st.st_mode & 0o111 else 0o644, f.read())
        return found

    def target(self, name):
        path = self.root / checked(name)
        # Never follow a link out of the root.
        parent = path.parent
        while parent != self.root:
            if parent.is_symlink():
                raise ValueError(f"refusing to write through a link: {name}")
            parent = parent.parent
        return path

    def write(self, name, entry):
        path = self.target(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.is_dir():
            raise ValueError(f"refusing to replace {name}")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(entry[1])
        os.chmod(f.name, entry[0])
        os.replace(f.name, path)

    def remove(self, name):
        path = self.target(name)
        if path.is_file() and not path.is_symlink():
            path.unlink()
        parent = path.parent
        while parent != self.root:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent

    # -- protocol

    def fetch(self):
        with self.lock:
            if self.sources:
                refresh_sources(self.root / SOURCES, self.sources, self.root, self.working_docs)
            files = self.files(everything=True)
            for name in list(files):
                if name.split("/")[0] in HOST_ONLY:
                    del files[name]
            if self.plan is not None and self.plan.is_file():
                files["PLAN.md"] = (0o644, self.plan.read_bytes())
            if self.plan is None:
                files.pop("PLAN.md", None)
            self.base = {
                n: digest(e) for n, e in files.items() if not host_only(n)
            }
            if len(files) > ENTRIES or sum(len(e[1]) for e in files.values()) > TOTAL:
                raise ValueError(
                    f"{self.root} is over the guest workspace limit ({ENTRIES} files, "
                    f"{TOTAL >> 20} MiB); move something out of it"
                )
            fields = [b"workspace-v1"]
            dirs = set()
            for name in sorted(files):
                parts = name.split("/")
                for i in range(1, len(parts)):
                    dirs.add("/".join(parts[:i]))
            for d in sorted(dirs):
                fields += [d.encode(), b"493", b"directory", b""]
            for name in sorted(files):
                mode, data = files[name]
                if len(data) > PER_FILE:
                    raise ValueError(f"{name} is over {PER_FILE >> 20} MiB")
                fields += [name.encode(), str(mode).encode(), b"file", data]
            return encode(fields)

    def stage(self, directory):
        fields = decode(self.fetch())
        for i in range(1, len(fields), 4):
            name, mode, kind, data = fields[i:i + 4]
            dest = directory / checked(name.decode())
            if kind == b"directory":
                dest.mkdir(exist_ok=True)
            else:
                with dest.open("xb") as stream:
                    stream.write(data)
                dest.chmod(int(mode))

    def store(self, guest):
        """Write the guest's whole tree back. Returns the conflicting names."""
        with self.lock:
            guest = {checked(n): e for n, e in guest.items() if not host_only(n)}
            host = self.files()
            conflicts = []
            for name in sorted(set(self.base) | set(guest) | set(host)):
                mine, theirs = digest(guest.get(name)), digest(host.get(name))
                before = self.base.get(name)
                if mine == before or mine == theirs:
                    continue
                if theirs != before:
                    conflicts.append(name)
                    if name in guest:
                        self.write(CONFLICTS + "/" + name, guest[name])
                    continue
                if name in guest:
                    self.write(name, guest[name])
                else:
                    self.remove(name)
            # What the guest holds now: a file it lost a conflict over is
            # unchanged from here on, so a later checkpoint leaves the host's.
            self.base = {n: digest(e) for n, e in guest.items()}
            if self.plan is not None and self.plan.is_file():
                self.write("PLAN.md", (0o644, self.plan.read_bytes()))
            return conflicts

    def checkpoint(self, snapshot):
        fields = decode(snapshot)
        if not fields or fields[0] != b"workspace-v1" or (len(fields) - 1) % 4:
            raise ValueError("invalid workspace snapshot")
        tree = {}
        for i in range(1, len(fields), 4):
            path, mode, kind, data = fields[i : i + 4]
            if kind == b"file":
                tree[path.decode()] = (0o755 if int(mode) & 0o111 else 0o644, data)
        return self.store(tree)


def refresh_sources(dest, sources, workspace, working_docs=False):
    """Build the bounded documentation snapshot shipped to a kept workspace."""
    if working_docs:
        from orchestrate import read_regular
    sources = Path(sources).resolve()
    tmp = Path(tempfile.mkdtemp(dir=dest.parent, prefix=".rococompute-"))
    index = ["# rococompute\n", "Committed documentation of each checkout, refreshed at boot.\n"]
    if working_docs:
        index[1] = "Working-tree documentation; revisions identify each base commit.\n"
    total = 0
    try:
        for repo in sorted(sources.iterdir()):
            if (
                repo.name.startswith(".")
                or (working_docs and repo.is_symlink())
                or not repo.is_dir()
                or not ((repo / ".git").exists() or
                        (working_docs and repo.name == "soma-sqlite" and (repo / "README.md").is_file()))
                or repo.resolve() == Path(workspace).resolve()
            ):
                continue
            def git(*args):
                return subprocess.run(
                    ["git", "-c", "core.hooksPath=/dev/null", "-C", repo, *args],
                    capture_output=True, check=True,
                ).stdout
            try:
                head = git("log", "-1", "--format=%h %s").decode(errors="replace").strip()
                if working_docs:
                    names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard",
                                "--", "*.md").split(b"\0")
                else:
                    names = git("ls-tree", "-r", "-z", "--name-only", "HEAD").split(b"\0")
            except subprocess.CalledProcessError:
                if not (working_docs and repo.name == "soma-sqlite" and not (repo / ".git").exists()):
                    continue
                head, names = "local project", [b"README.md"]
            index.append(f"- {repo.name}: {head}\n")
            for raw in names:
                name = raw.decode(errors="replace")
                top = "/" not in name
                if not name.endswith(".md") or not (top or name.startswith("docs/")):
                    continue
                if working_docs:
                    try:
                        data = read_regular(repo, name, limit=512 * 1024)
                    except (ValueError, OSError):
                        continue
                else:
                    data = git("show", "HEAD:" + name)
                if len(data) > 512 * 1024 or total + len(data) > 8 * 1024 * 1024:
                    continue
                total += len(data)
                out = tmp / repo.name / name
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(data)
        (tmp / "INDEX.md").write_text("".join(index))
        old = dest.parent / (".rococompute-old-" + secrets.token_hex(4))
        if dest.exists():
            dest.rename(old)
        tmp.rename(dest)
        shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Backend(socketserver.ThreadingTCPServer):
    """Kykeon's workspace backend for one thread, on the vmnet gateway."""

    daemon_threads = True

    def __init__(self, kept, gateway):
        self.kept = kept
        self.gateway = gateway
        self.token = b""
        super().__init__(("", 0), _Request)

    def verify_request(self, connection, client_address):
        return connection.getsockname()[0] in (self.gateway, "127.0.0.1")

    def new_session(self):
        self.token = secrets.token_hex(32).encode()
        return self.token.decode()

    def dispatch(self, fields):
        if len(fields) < 2 or not self.token or not hmac.compare_digest(fields[1], self.token):
            return [b"error", b"invalid workspace capability"]
        if fields[0] == b"fetch" and len(fields) == 2:
            return [b"ok", self.kept.fetch()]
        if fields[0] == b"checkpoint" and len(fields) == 3:
            conflicts = self.kept.checkpoint(fields[2])
            return [b"ok", ("conflicts:" + ",".join(conflicts)).encode() if conflicts else b"kept"]
        return [b"error", b"this backend only fetches and checkpoints; it runs no commands"]


class _Request(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(60)
        try:
            size = struct.unpack(">I", _exact(self.request, 4))[0]
            if size > FRAME:
                raise ValueError("workspace frame too large")
            reply = self.server.dispatch(decode(_exact(self.request, size)))
        except (OSError, ValueError) as exc:
            reply = [b"error", str(exc).encode()]
        blob = encode(reply)
        self.request.sendall(struct.pack(">I", len(blob)) + blob)


def _exact(sock, count):
    result = bytearray()
    while len(result) < count:
        chunk = sock.recv(count - len(result))
        if not chunk:
            raise ValueError("short workspace request")
        result.extend(chunk)
    return bytes(result)
