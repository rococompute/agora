"""Per-thread supervisor and local terminal transport."""

import fcntl
import hashlib
import json
import os
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tty
from pathlib import Path

import gizmo_rpc
import keep
import pi_mail
import repository
from inbox import Inbox, Keyboard
from state import atomic, locked
import console_quota

SOURCE = Path(__file__).resolve().parents[2]
COMMAND = Path(__file__).with_name("cli.py")


def tmux(d, *args, check=False):
    name = "thread-" + hashlib.sha256(os.fsencode(d)).hexdigest()[:20]
    return subprocess.run(
        ["tmux", "-L", name, "-f", "/dev/null", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=check,
    )


def running(d):
    with (d / "supervisor.lock").open("a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def launch(d):
    if not running(d):
        with (d / "supervisor.log").open("ab") as log:
            subprocess.Popen(
                [sys.executable, COMMAND, "_serve", d.name],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )


def stop_vm(d):
    tmux(d, "kill-server")


def serve(d):
    lease = (d / "supervisor.lock").open("a+")
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    cfg = json.loads((d / "thread.json").read_text())
    gateway = cfg["gateway"]
    inbox = Inbox(d, gateway)
    os.chdir(d)  # Short relative AF_UNIX names also work under long registry paths.
    keyboard = Keyboard(d, inbox)
    servers = [inbox, keyboard]
    if cfg.get("workspace"):
        plan = None if (d / "SYSTEM.md").is_file() else d / "PLAN.md"
        inbox.kept = keep.Kept(cfg["workspace"], plan, sources=SOURCE.parent)
        inbox.backend = keep.Backend(inbox.kept, gateway)
        servers.append(inbox.backend)
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        stop_vm(d)
        # CI belongs to this supervisor. Reconcile refs after an interrupted write.
        with locked(d) as state:
            if (d / "repo").is_dir():
                pending = set()
                for item in state["landings"]:
                    if item["state"] == "ci":
                        item.update(state="failed", output="CI interrupted; submit again")
                    elif item["state"] == "pending":
                        pending.add(f"refs/heads/land/{item['id']}")
                refs = repository.git(
                    d / "repo", "for-each-ref", "--format=%(refname)", "refs/heads/land/"
                ).decode()
                for ref in set(refs.splitlines()) - pending:
                    repository.git(d / "repo", "update-ref", "-d", ref)
        while json.loads((d / "thread.json").read_text())["state"] == "running":
            if cfg.get("rpc") and not gizmo_rpc.active(d):
                with locked(d) as state:
                    if state["state"] == "running":
                        state["state"] = "stopped"
                break
            atomic(d / "token", inbox.new_session() + "\n")
            vm(d, cfg, gateway + ":" + str(inbox.server_port), inbox)
            for _ in range(12):
                if json.loads((d / "thread.json").read_text())["state"] != "running":
                    break
                time.sleep(0.25)
    finally:
        stop_vm(d)
        for server in reversed(servers):
            server.shutdown()
            server.server_close()
        (d / "keyboard.sock").unlink(missing_ok=True)


def vm(d, cfg, endpoint, inbox=None):
    log = d / "console.log"
    if cfg.get("agent") == "mini-soma-agent":
        console_quota.rotate(d)
    elif log.exists():
        log.replace(d / "durable-previous.log")
    kept = getattr(inbox, "kept", None)
    with tempfile.TemporaryDirectory(dir=d) as tmp:
        stage = Path(tmp)
        desk = stage / "work"
        desk.mkdir()
        cache = stage / "overlay/home/agent/.thread"
        cache.mkdir(parents=True)
        if kept:
            if kept.plan is not None:
                shutil.copyfile(kept.plan, cache / "plan")
            workspace = [
                "--workspace-backend",
                cfg["gateway"] + ":" + str(inbox.backend.server_address[1]),
                "--workspace-token",
                inbox.backend.new_session(),
            ]
        else:
            workspace = ["--workspace-dir", str(desk)]
            if cfg.get("restrictedGremlin"):
                config_dir = stage / "overlay/etc/kykeon"
                config_dir.mkdir(parents=True)
                shutil.copyfile(d / "gremlin-grant.json", config_dir / "gremlin.json")
            else:
                stage_repository(d, desk, cache)
        provider = cfg["agent"]
        args = {
            "claude": ["--dangerously-skip-permissions"],
            "codex": ["--dangerously-bypass-approvals-and-sandbox"],
            "grok": [],
            "muse": ["--yolo"],
            "pi": [],
            "mini-soma-agent": [],
            "sh": [],
        }[provider]
        if kept and (d / "SYSTEM.md").is_file():
            prompt = stage / "overlay/etc/kykeon/gizmo-system.md"
            prompt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(d / "SYSTEM.md", prompt)
            args += ["--system-prompt", "/etc/kykeon/gizmo-system.md"]
            if (kept.root / "INSTRUCTIONS.md").is_file():
                args += ["--append-system-prompt", "/home/agent/work/INSTRUCTIONS.md"]
        elif provider != "sh" and not cfg.get("restrictedGremlin"):
            args += [
                "Read INSTRUCTIONS.md and GOAL.md, then run plan and continue the thread."
            ]
        elif cfg.get("sh_command"):
            args += ["-c", cfg["sh_command"]]
        env = dict(cfg.get("env") or {})
        if cfg.get("restrictedGremlin"):
            env["MINI_SOMA_TRUST"] = "untrusted"
            env["KYKEON_GREMLIN_PROVIDER"] = cfg.get("gremlinProvider", "chatgpt")
        elif not kept and provider != "sh":
            env["AGORA_THREAD_GOAL"] = "1"
        participant = d / "participants" / provider
        participant.mkdir(parents=True, exist_ok=True)
        env["AGORA_PLACEMENT_FILE"] = str(participant / "placement.json")
        env["AGORA_TARGET_HOST"] = cfg.get("targetHost", "auto")
        if kept and provider == "pi":
            # The kept directory is Pi's home: MEMORY.md, skills/, prompts/, sessions/.
            env["KYKEON_PI_HOME"] = "/home/agent/work"
        launch_vm(d, cfg, stage, tmp, log, provider, args, workspace, env, endpoint, inbox)


def stage_repository(d, desk, cache):
    with locked(d) as state:
        head = repository.head(d / "repo")
        # Restore the latest stack whose ancestors still await review.
        from state import pending_base

        base = next(
            (
                v["commit"]
                for v in reversed(state["landings"])
                if v["state"] == "pending" and pending_base(state, v["base"], head)
            ),
            head,
        )
        files = repository.snapshot(d / "repo", base)
        text = (d / "PLAN.md").read_text()
    repository.materialize(files, desk)
    (cache / "checkout").write_text(json.dumps({"base": base, "files": files}))
    (cache / "plan").write_text(text)
    (desk / "PLAN.md").write_text(text)
    shutil.copy(d / "GOAL.md", desk)
    shutil.copy(SOURCE / "prompts/thread.md", desk / "INSTRUCTIONS.md")


def launch_vm(d, cfg, stage, tmp, log, provider, args, workspace, env, endpoint, inbox):
    # Keep just the one session on a private tmux socket. Operator keys use
    # the inbox, so tmux bindings and the host shell never receive them.
    browser_args = []
    if cfg.get("rpc"):
        if not gizmo_rpc.active(d):
            raise ValueError("RPC requires a running Pi workspace")
        args = ["--mode", "rpc", *args]
    root = d.parent.parent
    if provider == "pi" and cfg.get("workspace") and (
            pi_mail.can_send(root, d.name) or (cfg.get("rpc") and pi_mail.enabled(root, d.name))):
        ext = stage / "overlay/etc/agora-mail.mjs"
        ext.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(__file__).with_name("pi-mail.mjs"), ext)
        if pi_mail.can_send(root, d.name):
            ext.with_suffix(".send").touch()
        args = ["-e", "/etc/agora-mail.mjs", *pi_mail.recover(root, cfg, inbox.kept), *args]
    if cfg.get("browser"):
        viewers = d / "participants" / provider / "browsers"
        browser_args = ["--browser-host-access", "viewer", "--browser-log-dir", str(viewers)]
    command = [
        *(["env", *(f"{k}={v}" for k, v in sorted(env.items()))] if env else []),
        cfg["launcher"],
        provider,
        "--run-dir",
        tmp,
        *workspace,
        "--rootfs-dir",
        str(stage / "overlay"),
        *browser_args,
        *(["--gizmo-rpc"] if cfg.get("rpc") else []),
        "--thread-inbox",
        endpoint,
        "--thread-token-file",
        str(d / "token"),
        "--logs",
        "warning",
        "--",
        *args,
    ]
    # A single sh agent without a script uses the thread's interactive guest shell.
    atomic(stage / "terminal.json", json.dumps(command))
    bridge = [
        sys.executable,
        str(Path(__file__).resolve()),
        str(d),
        str(stage / "terminal.json"),
    ]
    tmux(
        d,
        "new-session",
        "-d",
        "-s",
        "agent",
        "-x",
        "100",
        "-y",
        "32",
        "exec " + shlex.join(bridge),
        ";",
        "set",
        "status",
        "off",
        ";",
        "set",
        "prefix",
        "None",
        ";",
        "set",
        "prefix2",
        "None",
        ";",
        "unbind-key",
        "-a",
        "-T",
        "root",
        ";",
        "bind-key",
        "-n",
        "C-]",
        "detach-client",
        ";",
        "set-window-option",
        "remain-on-exit",
        "on",
        ";",
        "pipe-pane",
        "-t",
        "agent",
        (shlex.join([sys.executable, str(Path(__file__).with_name("console_quota.py")), str(d)])
         if provider == "mini-soma-agent" else "cat >>" + shlex.quote(str(log))),
        check=True,
    )

    def alive():
        r = tmux(d, "display-message", "-p", "-t", "agent", "#{pane_dead}")
        return r.returncode == 0 and r.stdout.strip() == b"0"

    while json.loads((d / "thread.json").read_text())["state"] == "running":
        if not alive():
            if cfg.get("restrictedGremlin"):
                with locked(d) as state:
                    if state["state"] == "running":
                        state.update(state="stopped", summary="Restricted guest exited before submitting a review.")
            break
        time.sleep(0.3)
    if getattr(inbox, "kept", None) and alive():
        if cfg.get("rpc"):
            # The relay closes Pi stdin on stop; let the guest save its workspace.
            deadline = time.monotonic() + 45
            while alive() and time.monotonic() < deadline:
                time.sleep(0.2)
        else:
            quit_agent(inbox, alive, provider)
    stop_vm(d)


def quit_agent(inbox, alive, provider, seconds=45):
    """Let a kept workspace's agent exit, so the guest checkpoints its files.

    Killing the VM would lose everything since the last save. Ctrl-C twice
    quits Pi and the other CLIs; the model-free shell takes exit."""
    session = inbox.session
    if not session:
        return
    for keys in [b"exit\r"] if provider == "sh" else [b"\x03", b"\x03"]:
        try:
            session[1].put(keys, timeout=1)
        except Exception:
            pass
        time.sleep(0.2)  # Pi exits on a second Ctrl-C within its short window.
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and alive():
        time.sleep(0.3)


def attach(d, writable):
    """On guest restart, wait for the replacement session and reattach."""
    if not sys.stdin.isatty():
        raise ValueError("thread terminal requires a TTY")
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    name = "thread-" + hashlib.sha256(os.fsencode(d)).hexdigest()[:20]
    while json.loads((d / "thread.json").read_text())["state"] == "running":
        if tmux(d, "has-session", "-t", "agent").returncode:
            time.sleep(0.25)
            continue
        args = ["tmux", "-L", name, "attach-session"]
        if not writable:
            args.append("-r")
        subprocess.run([*args, "-t", "agent"], env=env, check=False)
        if tmux(d, "has-session", "-t", "agent").returncode == 0:
            return


def terminal(directory, config):
    # Only this relay owns the pane's input. The VM tender reads its network
    # and block devices, while the in-guest TTY driver consumes keyboard bytes.
    os.chdir(directory)
    saved = termios.tcgetattr(0)
    tty.setraw(0)
    attributes = termios.tcgetattr(0)
    attributes[1] = saved[1]
    termios.tcsetattr(0, termios.TCSANOW, attributes)
    proc = subprocess.Popen(json.loads(config.read_text()), stdin=subprocess.DEVNULL)

    def end(signum, frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, end)
    try:
        while proc.poll() is None:
            if select.select([0], [], [], 0.2)[0]:
                data = os.read(0, 8192)
                if not data:
                    break
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.connect("keyboard.sock")
                    sock.sendall(data)
        return proc.poll() or 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()
        try:
            termios.tcsetattr(0, termios.TCSADRAIN, saved)
        except termios.error:
            pass


if __name__ == "__main__":
    sys.exit(terminal(Path(sys.argv[1]), Path(sys.argv[2])))
