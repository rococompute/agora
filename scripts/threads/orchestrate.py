"""The orchestrator: one thread per compute host that can run Agora itself.

A thread made with `--orchestrator` holds its host's orchestrator lease. Its guest's `agora` command posts
argv to the thread inbox, and the host runs the matching operation from the
fixed list below with its own `./agora`, never a shell. Everything the new
threads and markets run still executes in their own guests.

Each registry reserves at most one orchestrator per compute host.

What the orchestrator may do:

- read anything: `ls`, `status`, `snapshot`, `group`, `source`, and a
  thread's `plan` or `pending`;
- create threads and markets (`--repo` is a sibling checkout's name or a
  guest directory, sent as files);
- start, stop, restart, tear down, merge, reject and set any thread or
  market, itself included. Operations on itself run detached once the reply
  is sent, since stopping it ends the session that asked.
It runs in a unikernel; the fixed list keeps it from running anything on the
host beyond these Agora operations.
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import delegation
from agent_names import canonical_agent
import databases

ROOT = Path(os.environ.get("AGORA_HOME", ".agora")).resolve()
SOURCE = Path(__file__).resolve().parents[2]
LEASE = ROOT / "group" / "orchestrator.json"
OUTPUT = 256 * 1024
NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
AGENTS = ("claude", "codex", "muse", "grok", "pi", "opencode", "prime", "gremlin", "sh")

_group = None


def group():
    global _group
    if _group is None:
        spec = importlib.util.spec_from_file_location(
            "agora_group", SOURCE / "scripts/group/cli.py"
        )
        _group = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_group)
    return _group


def lease_for(thread):
    return next((held for held in group().orchestrators().values() if held["thread"] == thread), None)


def lease_path(host):
    if host == "local":
        return LEASE  # Existing local leases and C12's Gizmo lookup.
    return LEASE.parent / "orchestrators" / (hashlib.sha256(host.encode()).hexdigest() + ".json")


def claim(thread, host, generation):
    g = group()
    with g.locked():
        held = g.orchestrators().get(host)
        if held and held["thread"] != thread:
            raise ValueError(f"thread {held['thread']} is this agora's orchestrator on {host}; "
                             f"tear it down first: agora thread teardown {held['thread']}")
        write({"host": host, "thread": thread, "generation": generation, "created": (held or {}).get("created", [])})


def release(thread):
    with group().locked():
        held = lease_for(thread)
        if held:
            lease_path(held.get("host", "local")).unlink(missing_ok=True)


def write(value):
    path = lease_path(value.get("host", "local"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(value, f, indent=2)
    os.replace(f.name, path)


def note_created(thread, kind, ident):
    with group().locked():
        held = lease_for(thread)
        entry = f"{kind}:{ident}"
        if held and entry not in held["created"]:
            held["created"].append(entry)
            write(held)


def forget_created(kind, ident):
    with group().locked():
        for held in group().orchestrators().values():
            if f"{kind}:{ident}" in held["created"]:
                held["created"].remove(f"{kind}:{ident}")
                write(held)


USAGE = """\
agora compute hosts                       registered compute host IDs (JSON)
agora ls                                  markets and threads
agora status ID                           run context, including thread timing and placement
agora snapshot                            the service catalog (JSON)
agora group status|members                this agora's group
agora workspace files ID [PARTICIPANT]    list saved workspace files
agora workspace read ID [PARTICIPANT] PATH  read a saved workspace file
agora db query NAME SQL                   query a database granted to this run
agora db create|grant|revoke|grants ...    administer databases as group orchestrator
agora work submit ID REPO research|coding "GOAL"  submit under this thread's host grant
agora work status ID                      read this request's worker and result
agora source live-ls REPO [PATH] | live-cat REPO PATH    current stack source
agora source repos                        sibling checkouts
agora source ls REPO [PATH]               files at HEAD
agora source cat REPO PATH                a file at HEAD
agora source log REPO [-n N]              recent commits
agora gremlin new --repo REPO|./DIR --goal FILE [--id ID]    thread using gremlin
agora thread new --repo REPO|./DIR --goal FILE --agent AGENT [--id ID]
                 [--host ID] [--ci CMD] [--browser | --no-browser | --browser-host ID] [--self-merge on|off]
agora thread start|stop|restart ID
agora thread teardown ID [ID ...] [--confirm-orchestrators TOKEN]
    If any target is an orchestrator, review its ID and host before confirming.
agora thread status|plan|pending ID
agora thread merge ID N | reject ID N WHY | set ID --self-merge on|off
agora market create ID --repo REPO|./DIR --goal FILE [--host ID] [--ci CMD]
                 [--participant NAME=PROVIDER]... [--durable] [--disposable-agents]
agora market start|stop|teardown ID       any market

REPO is a checkout beside Agora (see agora source repos). ./DIR or /DIR is a
directory in this guest; it is sent as a new repository's first commit.
Agents: claude, codex, muse, grok, pi, opencode, prime, sh.
"""


class Refused(ValueError):
    pass


def handle(thread, request):
    """Run one guest request. Returns {"status", "output"}."""
    args = request.get("args")
    if isinstance(args, list) and args[:1] == ["work"] and all(isinstance(a,str) for a in args):
        state = json.loads((ROOT / "runtime" / thread / "thread.json").read_text())
        if "createdAt" not in state:
            # Older thread registries predate creation timestamps. Its runtime
            # token file is replaced on boot; the directory survives restarts.
            born = (ROOT / "runtime" / thread).stat()
            generation = f"{born.st_dev}-{born.st_ino}-{getattr(born, 'st_birthtime', '')}"
        else:
            generation = str(state["createdAt"])
        owner = "guest:" + thread + ":" + generation
        outcome = delegation.request(ROOT, "guest:" + thread, owner, args[1:])
        return {"status": 0, "output": json.dumps(outcome) + "\n"}
    held = lease_for(thread)
    if isinstance(args, list) and args[:1] == ["db"] and all(isinstance(a,str) for a in args):
        admin = bool(held)
        principal = databases.identity(ROOT, "thread", thread)
        result = databases.command(ROOT,args[1:],principal,admin)
        return {"status":0,"output":json.dumps(result)+"\n"}
    if not held or held["thread"] != thread:
        raise Refused("this thread is not the agora's orchestrator")
    args = request.get("args")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise Refused("args must be a list of strings")
    try:
        return dispatch(thread, held, args, request)
    except Refused as e:
        return {"status": 2, "output": f"agora: {e}\n"}


def agora(*argv, timeout=600):
    proc = subprocess.run(
        [str(SOURCE / "agora"), *argv],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        env=dict(os.environ, AGORA_HOME=str(ROOT)),
        cwd=SOURCE,
    )
    out = (proc.stdout + proc.stderr).decode(errors="replace")
    if len(out) > OUTPUT:
        out = out[:OUTPUT] + "\n[output truncated]\n"
    return {"status": proc.returncode, "output": out}


def options(args, spec):
    """Parse --flag VALUE / --flag pairs against spec {flag: 'value'|'bool'|'many'}."""
    found, rest, i = {}, [], 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            kind = spec.get(a)
            if kind is None:
                raise Refused(f"unsupported option {a}; see agora help")
            if kind == "bool":
                found[a] = True
                i += 1
                continue
            if i + 1 >= len(args):
                raise Refused(f"{a} needs a value")
            if kind == "many":
                found.setdefault(a, []).append(args[i + 1])
            else:
                found[a] = args[i + 1]
            i += 2
        else:
            rest.append(a)
            i += 1
    return found, rest


def ident(value, what="id"):
    if not NAME.fullmatch(value or ""):
        raise Refused(f"invalid {what} {value!r}: lowercase letters, digits and hyphens")
    return value


def rpc_flag(name):
    """A thread started for the chat relay restarts in the same mode."""
    try:
        state = json.loads((ROOT / "runtime" / name / "thread.json").read_text())
    except (OSError, ValueError):
        return []
    return ["--rpc"] if state.get("rpc") else []


def on_self(thread, sub):
    """Stop or restart the orchestrator after this reply reaches it.

    Stopping the orchestrator ends the session that asked, so the host runs the
    steps in a detached process; a restart loads its improved home."""
    steps = {"stop": [["thread", "stop", thread]],
             "restart": [["thread", "stop", thread], ["thread", "start", thread, *rpc_flag(thread)]]}[sub]
    script = ("import json, subprocess, sys, time\ntime.sleep(2)\n"
              "for step in json.loads(sys.argv[2]):\n"
              "    if subprocess.run([sys.argv[1], *step]).returncode:\n        break\n")
    log = ROOT / "group" / "orchestrator-self.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w") as out:
        subprocess.Popen([sys.executable, "-c", script, str(SOURCE / "agora"), json.dumps(steps)],
                         cwd=SOURCE, env=dict(os.environ, AGORA_HOME=str(ROOT)), stdin=subprocess.DEVNULL,
                         stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    verb = {"stop": "stopping", "restart": "restarting"}[sub]
    return {"status": 0, "output": f"{verb} {thread} in a moment; this session ends. "
                                   f"Save first if anything is unsaved.\n"}


def checkouts():
    return sorted(
        p.name for p in SOURCE.parent.iterdir()
        if not p.name.startswith(".") and (p / ".git").exists()
    )


def checkout(name):
    if not REPO.fullmatch(name or "") or name not in checkouts():
        raise Refused(f"no checkout {name!r}; see agora source repos")
    return SOURCE.parent / name


def git(repo, *args):
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        capture_output=True,
    )
    if proc.returncode:
        raise Refused(proc.stderr.decode(errors="replace").strip() or "git failed")
    return proc.stdout


def tree_path(value):
    if value and (value.startswith("/") or ".." in value.split("/") or value.startswith("-")):
        raise Refused(f"invalid path {value!r}")
    return value


def source(args):
    if args and args[0] in ("live-ls", "live-cat"):
        return live_source(args)
    if args == ["repos"]:
        return {"status": 0, "output": "\n".join(checkouts()) + "\n"}
    if len(args) in (2, 3) and args[0] == "ls":
        path = tree_path(args[2]) if len(args) == 3 else ""
        spec = "HEAD:" + path if path else "HEAD"
        out = git(checkout(args[1]), "ls-tree", "--name-only", spec)
        return {"status": 0, "output": out.decode(errors="replace")}
    if len(args) == 3 and args[0] == "cat":
        out = git(checkout(args[1]), "show", "HEAD:" + tree_path(args[2]))
        if len(out) > OUTPUT:
            out = out[:OUTPUT] + b"\n[output truncated]\n"
        return {"status": 0, "output": out.decode(errors="replace")}
    if len(args) in (2, 4) and args[0] == "log":
        n = "20"
        if len(args) == 4:
            if args[2] != "-n" or not args[3].isdigit():
                raise Refused("usage: agora source log REPO [-n N]")
            n = str(min(int(args[3]), 200))
        out = git(checkout(args[1]), "log", "--format=%h %ad %s", "--date=short", "-n", n)
        return {"status": 0, "output": out.decode(errors="replace")}
    raise Refused("usage: agora source repos | ls REPO [PATH] | cat REPO PATH | log REPO [-n N]")


def workspace_path(path):
    parts = path.split("/")
    if any(p.casefold() in ("", ".", "..", ".git", ".jj") for p in parts) or any(ord(c) < 32 for c in path):
        raise Refused(f"invalid workspace path {path!r}")
    return parts


def read_regular(root, path, limit=OUTPUT):
    """Open each exact directory entry without following links, even during a rename."""
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(root, flags | os.O_DIRECTORY)
    try:
        parts = workspace_path(path)
        for i, part in enumerate(parts):
            if part not in os.listdir(fd):
                raise Refused("workspace file not found")
            directory = i < len(parts) - 1
            nxt = os.open(part, flags | (os.O_DIRECTORY if directory else os.O_NONBLOCK), dir_fd=fd)
            os.close(fd)
            fd = nxt
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("expected a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read(limit + 1)
    finally:
        os.close(fd)


def result(data):
    return {"status": 0, "output": data[:OUTPUT].decode(errors="replace") +
            ("\n[output truncated]\n" if len(data) > OUTPUT else "")}


def workspace(args):
    usage = "usage: agora workspace files ID [PARTICIPANT] | read ID [PARTICIPANT] PATH"
    if not args or args[0] not in ("read", "files"):
        raise Refused(usage)
    reading = args[0] == "read"
    if len(args) not in (2 + reading, 3 + reading):
        raise Refused(usage)
    run = ident(args[1])
    d = ROOT / "runtime" / run
    path = args[-1] if reading else None
    if reading:
        workspace_path(path)
    try:
        if len(args) == 3 + reading:
            participant = ident(args[2], "participant")
            caps = json.loads((d / "capabilities.json").read_text())
            if participant not in {p["name"] for p in caps}:
                raise Refused("unknown market participant")
            return agora("workspace", args[0], run, participant, *([path] if reading else []))
        cfg = json.loads((d / "thread.json").read_text())
        if cfg.get("workspace"):
            root = Path(cfg["workspace"])
            if reading:
                return result(read_regular(root, path))
            names = []
            for top, dirs, files in os.walk(root):
                dirs[:] = [n for n in dirs if n.casefold() not in (".git", ".jj") and not (Path(top)/n).is_symlink()]
                for n in files:
                    p = Path(top)/n
                    if stat.S_ISREG(p.lstat().st_mode) and n.casefold() not in (".git", ".jj"):
                        names.append(p.relative_to(root).as_posix())
        else:
            import repository
            from state import pending_base
            repo = d / "repo"
            head = repository.head(repo)
            base = next((v["commit"] for v in reversed(cfg["landings"])
                         if v["state"] == "pending" and pending_base(cfg, v["base"], head)), head)
            extras = {"GOAL.md": d / "GOAL.md", "PLAN.md": d / "PLAN.md",
                      "INSTRUCTIONS.md": SOURCE / "prompts/thread.md"}
            if reading:
                if path in extras:
                    return result(extras[path].read_bytes())
                return result(git(repo, "cat-file", "blob", base + ":" + path))
            names = [s.decode() for s in git(repo, "ls-tree", "-rz", "--name-only", base).split(b"\0") if s]
            names.extend(extras)
        return result("".join(n + "\n" for n in sorted(set(names))).encode())
    except (OSError, subprocess.CalledProcessError) as e:
        raise Refused("workspace unavailable; check the run ID, participant and file path") from e


def live_source(args):
    listing = args[0] == "live-ls"
    if len(args) not in ((2, 3) if listing else (3,)):
        raise Refused("usage: agora source live-ls REPO [PATH] | live-cat REPO PATH")
    repo = checkout(args[1])
    if args[1] == "agora":
        repo = SOURCE
    elif args[1] == "kykeon" and os.environ.get("KYKEON_DIR"):
        repo = Path(os.environ["KYKEON_DIR"]).resolve()
    # Only Git-tracked files and nonignored new source files are eligible.
    tracked = git(repo, "ls-files", "-z", "--cached").split(b"\0")
    new = git(repo, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0")
    suffixes = {".c", ".h", ".cc", ".cpp", ".m", ".mm", ".ml", ".mli", ".soma", ".swift",
                ".go", ".rs", ".py", ".sh", ".js", ".ts", ".tsx", ".cjs", ".v", ".zig", ".s", ".md"}
    names = {os.fsdecode(s) for s in tracked if s}
    names.update(os.fsdecode(s) for s in new if Path(os.fsdecode(s)).suffix.lower() in suffixes)
    path = args[2] if len(args) == 3 else ""
    if path:
        workspace_path(path)
    if listing:
        prefix = path + "/" if path else ""
        children = {n[len(prefix):].split("/", 1)[0] for n in names if n.startswith(prefix)}
        return result("".join(n + "\n" for n in sorted(children)).encode())
    if path not in names:
        raise Refused("no such source file")
    try:
        return result(read_regular(repo, path))
    except OSError as e:
        raise Refused("source file unavailable") from e


def seeded(found, request, work):
    """The --repo and --goal the host passes on: real paths it made itself."""
    repo = found.get("--repo")
    goal = request.get("goal")
    if not repo:
        raise Refused("--repo is required")
    if "--goal" not in found or not isinstance(goal, str) or not goal.strip():
        raise Refused("--goal FILE is required and must not be empty")
    if repo.startswith((".", "/")):
        files = request.get("repo_files")
        if not isinstance(files, dict) or not files:
            raise Refused(f"guest directory {repo} sent no files")
        seed = work / "seed"
        seed.mkdir()
        import base64
        for name, entry in files.items():
            tree_path(name)
            if any(p in ("", ".", "..", ".git") for p in name.split("/")):
                raise Refused(f"invalid path {name!r}")
            out = seed / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(base64.b64decode(entry["data"], validate=True))
            if int(entry.get("mode", 0o100644)) & 0o111:
                out.chmod(0o755)
        env = dict(os.environ, GIT_AUTHOR_NAME="gizmo", GIT_AUTHOR_EMAIL="gizmo@agora.invalid",
                   GIT_COMMITTER_NAME="gizmo", GIT_COMMITTER_EMAIL="gizmo@agora.invalid")
        for argv in (["init", "-q", "-b", "main"], ["add", "-A"],
                     ["commit", "-q", "-m", "Seed from the orchestrator's workspace"]):
            subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(seed), *argv],
                           check=True, capture_output=True, env=env)
        repo_path = seed
    else:
        repo_path = checkout(repo)
    goal_path = work / "GOAL.md"
    goal_path.write_text(goal)
    return str(repo_path), str(goal_path)


def dispatch(thread, held, args, request):
    if not args or args[0] in ("help", "--help", "-h"):
        return {"status": 0, "output": USAGE}
    cmd, rest = args[0], args[1:]
    if cmd == "compute" and rest == ["hosts"]:
        return agora("compute", "hosts")
    if cmd == "ls" and not rest:
        return agora("ls")
    if cmd == "status" and len(rest) == 1:
        return agora("status", ident(rest[0]))
    if cmd == "snapshot" and not rest:
        return agora("service", "snapshot", "--json")
    if cmd == "group" and rest in (["status"], ["members"]):
        return agora("group", *rest)
    if cmd == "workspace":
        return workspace(rest)
    if cmd == "source":
        return source(rest)
    if cmd == "gremlin" and rest[:1] == ["new"]:
        return threads(thread, held, "new", [*rest[1:], "--agent", "gremlin"], request)
    if cmd == "thread" and rest:
        return threads(thread, held, rest[0], rest[1:], request)
    if cmd == "market" and rest:
        return markets(thread, held, rest[0], rest[1:], request)
    raise Refused(f"unsupported command: agora {' '.join(args)}; see agora help")


def threads(thread, held, sub, rest, request):
    if sub == "new":
        found, extra = options(rest, {
            "--untrusted-provider": "bool", "--disclose": "many", "--gremlin-provider": "value",
            "--host": "value", "--repo": "value", "--goal": "value", "--agent": "value", "--id": "value",
            "--ci": "value", "--browser": "bool", "--no-browser": "bool", "--browser-host": "value", "--self-merge": "value",
        })
        if extra:
            raise Refused(f"unexpected arguments {extra}")
        found["--agent"] = canonical_agent(found.get("--agent"))
        if found["--agent"] not in AGENTS:
            raise Refused(f"--agent must be one of {', '.join(AGENTS)}")
        if found.get("--self-merge", "on") not in ("on", "off"):
            raise Refused("--self-merge is on or off")
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            repo, goal = seeded(found, request, Path(tmp))
            argv = ["thread", "new", "--repo", repo, "--goal", goal,
                    "--agent", found["--agent"]]
            if found.get("--untrusted-provider"):
                argv.append("--untrusted-provider")
            for path in found.get("--disclose", []):
                argv += ["--disclose", path]
            if "--gremlin-provider" in found:
                argv += ["--gremlin-provider", found["--gremlin-provider"]]
            if "--self-merge" in found:
                argv += ["--self-merge", found["--self-merge"]]
            if "--id" in found:
                argv += ["--id", ident(found["--id"])]
            if "--host" in found:
                argv += ["--host", found["--host"]]
            if found.get("--ci"):
                argv += ["--ci", found["--ci"]]
            if "--browser-host" in found:
                argv += ["--browser-host", found["--browser-host"]]
            if found.get("--no-browser"):
                if found.get("--browser") or "--browser-host" in found:
                    raise Refused("--no-browser conflicts with browser access")
                argv.append("--no-browser")
            elif found.get("--browser"):
                argv.append("--browser")
            result = agora(*argv)
        if result["status"] == 0:
            note_created(thread, "thread", result["output"].strip().splitlines()[-1])
        return result
    if sub in ("status", "plan", "pending") and len(rest) == 1:
        return agora("thread", sub, ident(rest[0]))
    if sub == "teardown":
        flags, targets = options(rest, {"--confirm-orchestrators": "value"})
        if not targets:
            raise Refused("thread teardown requires at least one thread ID")
        argv = ["thread", "_agent-teardown", thread, str(held.get("generation")),
                *(ident(target) for target in targets)]
        if flags:
            argv.append("--confirm-orchestrators=" + flags["--confirm-orchestrators"])
        return agora(*argv)
    if sub in ("start", "stop", "restart") and len(rest) == 1:
        name = ident(rest[0])
        if name == thread and sub != "start":
            return on_self(thread, sub)
        if sub == "restart":
            stopped = agora("thread", "stop", name)
            return stopped if stopped["status"] else agora("thread", "start", name, *rpc_flag(name))
        return agora("thread", sub, name, *(rpc_flag(name) if sub == "start" else []))
    if sub == "merge" and len(rest) == 2 and rest[1].isdigit():
        return agora("thread", "merge", ident(rest[0]), rest[1])
    if sub == "reject" and len(rest) == 3 and rest[1].isdigit():
        return agora("thread", "reject", ident(rest[0]), rest[1], rest[2])
    if sub == "set" and len(rest) == 3 and rest[1] == "--self-merge" and rest[2] in ("on", "off"):
        return agora("thread", "set", ident(rest[0]), *rest[1:])
    raise Refused(f"unsupported: agora thread {sub} {' '.join(rest)}; see agora help")


def markets(thread, held, sub, rest, request):
    if sub == "create":
        if not rest:
            raise Refused("usage: agora market create ID --repo REPO --goal FILE ...")
        market = ident(rest[0], "market id")
        found, extra = options(rest[1:], {
            "--host": "value", "--repo": "value", "--goal": "value", "--ci": "value", "--participant": "many",
            "--durable": "bool", "--disposable-agents": "bool",
        })
        if extra:
            raise Refused(f"unexpected arguments {extra}")
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            repo, goal = seeded(found, request, Path(tmp))
            argv = ["market", "create", market, "--repo", repo, "--goal", goal]
            if "--host" in found:
                argv += ["--host", found["--host"]]
            if found.get("--ci"):
                argv += ["--ci", found["--ci"]]
            for p in found.get("--participant", []):
                if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}=[a-z-]+", p):
                    raise Refused(f"invalid participant {p!r}: NAME=PROVIDER")
                argv += ["--participant", p]
            for flag in ("--durable", "--disposable-agents"):
                if found.get(flag):
                    argv.append(flag)
            result = agora(*argv)
        if result["status"] == 0:
            note_created(thread, "market", market)
        return result
    if sub in ("start", "stop", "teardown") and len(rest) == 1:
        result = agora("market", sub, ident(rest[0], "market id"))
        if sub == "teardown" and result["status"] == 0:
            forget_created("market", rest[0])
        return result
    raise Refused(f"unsupported: agora market {sub} {' '.join(rest)}; see agora help")
