"""Agora groups: several agoras joined around at most one coordinator.

An agora is on its own, a group's coordinator, or a member of one group.
Groups form only around a coordinator, and these rules keep any group to a
single coordinator however its agoras join, leave or restart:

- an agora that coordinates can't join a group;
- a coordinator admits no agora that reports a coordinator or members;
- a member can't start coordinating until it leaves;
- an agora holding the orchestrator lease (scripts/threads/orchestrate.py)
  can't join, and a member can't take it, so a group also has at most one
  orchestrator;
- joining and starting to coordinate take the same local lock, and the
  coordinator handles one join at a time, recording the member before it
  answers.

The coordinator keeps the member list. A member proves its membership with
the key the coordinator issued when it joined (kept only as a hash there).
Joining needs a one-time invite from the coordinator. The listener speaks
plain HTTP, so give it a Tailscale address (the default): the tailnet
encrypts and authenticates the hosts.
"""

import argparse
import contextlib
import fcntl
import hashlib
import hmac
import http.client
import http.server
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(os.environ.get("AGORA_HOME", ".agora")).resolve()
DIR = ROOT / "group"
STATE = DIR / "state.json"
PID = DIR / "serve.pid"
PORT = 18797
SCHEME = "agora-join://"
TIMEOUT = 10


class Refused(Exception):
    pass


def now():
    return int(time.time())


def digest(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


@contextlib.contextmanager
def locked():
    """Every change to this agora's group state, and a whole join, holds it."""
    DIR.mkdir(parents=True, exist_ok=True)
    with (DIR / "lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def identity():
    """This agora's id, made once: the first process to create the file wins."""
    path = DIR / "identity.json"
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        for _ in range(50):  # another process is writing it
            with contextlib.suppress(ValueError):
                return json.loads(path.read_text())
            time.sleep(0.01)
        raise
    made = {"id": secrets.token_hex(16), "name": socket.gethostname()}
    with os.fdopen(fd, "w") as f:
        json.dump(made, f)
    return made


def load():
    state = json.loads(STATE.read_text()) if STATE.exists() else {"role": "none"}
    state.update(identity())
    return state


def save(state):
    DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DIR, prefix=".state-")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


def orchestrator():
    """The thread holding this agora's orchestrator lease, if it still exists."""
    try:
        held = json.loads((DIR / "orchestrator.json").read_text())
    except (FileNotFoundError, ValueError):
        return None
    thread = held.get("thread", "")
    return thread if (ROOT / "runtime" / thread / "thread.json").is_file() else None


def describe_membership(state):
    m = state["member"]
    return f"group {m['group']} (coordinator {m['coordinator_name']} at {m['address']})"


# ---------------------------------------------------------------- coordinator


def coordinate(args):
    with locked():
        state = load()
        if state["role"] == "member":
            raise Refused(
                f"this agora is a member of {describe_membership(state)}; a member can't run a "
                "coordinator. Leave first: agora group leave"
            )
        if state["role"] == "coordinator":
            print(f"already coordinating group {state['coordinator']['group']}")
            return
        state["role"] = "coordinator"
        state["coordinator"] = {"group": "group-" + secrets.token_hex(6), "since": now(),
                                "members": {}, "invites": {}}
        save(state)
        print(f"coordinating group {state['coordinator']['group']}; "
              "start its listener with: agora group serve")


def uncoordinate(args):
    with locked():
        state = load()
        if state["role"] != "coordinator":
            raise Refused("this agora is not coordinating")
        members = state["coordinator"]["members"]
        if members:
            names = ", ".join(f"{m['name']} ({i})" for i, m in members.items())
            raise Refused(
                f"group {state['coordinator']['group']} still has members: {names}. They leave with "
                "agora group leave, or remove one here with agora group remove ID"
            )
        group = state["coordinator"]["group"]
        state["role"] = "none"
        state.pop("coordinator")
        save(state)
    stop_listener()
    print(f"stopped coordinating group {group}")


def serving():
    """The listener's address if its process is alive, else None."""
    try:
        pid, address = PID.read_text().split()
        os.kill(int(pid), 0)
        return address
    except (OSError, ValueError):
        return None


def stop_listener():
    try:
        pid = int(PID.read_text().split()[0])
        os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        pass


def tailscale_address():
    tool = shutil.which("tailscale")
    if tool:
        try:
            out = subprocess.run([tool, "ip", "-4"], capture_output=True, text=True, timeout=5).stdout
            return out.split()[0]
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
    raise Refused("no Tailscale address found; pass --listen HOST:PORT (an address the other agoras reach "
                  "over an encrypted network such as a tailnet)")


def invite(args):
    with locked():
        state = load()
        if state["role"] != "coordinator":
            raise Refused("only a coordinator invites; start one with agora group coordinate")
        address = serving()
        if not address:
            raise Refused("the listener isn't running; start it with agora group serve")
        token = secrets.token_urlsafe(24)
        invites = state["coordinator"]["invites"]
        for h, expires in list(invites.items()):
            if expires < now():
                del invites[h]
        invites[digest(token)] = now() + args.ttl
        save(state)
    print(f"{SCHEME}{address}/{token}")
    print(f"one use, valid {args.ttl // 60} minutes: on the other agora run  agora group join CODE",
          file=sys.stderr)


def members(args):
    state = load()
    if state["role"] != "coordinator":
        raise Refused("this agora is not coordinating")
    listed = state["coordinator"]["members"]
    if args.json:
        print(json.dumps([{"id": i, "name": m["name"], "joined": m["joined"]} for i, m in listed.items()],
                         indent=2))
        return
    if not listed:
        print("no members")
    for i, m in listed.items():
        print(f"{i}  {m['name']}  joined {time.strftime('%Y-%m-%d %H:%M', time.localtime(m['joined']))}")


def remove(args):
    with locked():
        state = load()
        if state["role"] != "coordinator":
            raise Refused("this agora is not coordinating")
        member = state["coordinator"]["members"].pop(args.member, None)
        if member is None:
            raise Refused(f"no member {args.member}; see agora group members")
        save(state)
    print(f"removed {member['name']} ({args.member})")


def admit(request):
    """A join request, under the coordinator's lock. Returns the reply."""
    state = load()
    if state["role"] != "coordinator":
        raise Refused("this agora is no longer coordinating")
    c = state["coordinator"]
    token = request.get("invite", "")
    expires = c["invites"].get(digest(token)) if isinstance(token, str) else None
    if expires is None or expires < now():
        raise Refused("the invite is unknown, used or expired; ask the coordinator for a new one "
                      "(agora group invite)")
    joiner = request.get("id")
    if not isinstance(joiner, str) or not joiner:
        raise Refused("the join request names no agora")
    if request.get("role") == "coordinator" or request.get("members"):
        raise Refused(f"{request.get('name', joiner)} runs a coordinator; a group has one coordinator, "
                      f"and this one is {state['name']} (group {c['group']})")
    if request.get("orchestrator"):
        raise Refused(f"{request.get('name', joiner)} runs an orchestrator; a group has one, on its "
                      "coordinator. Tear that thread down before joining")
    if joiner == state["id"]:
        raise Refused("an agora can't join its own group")
    # Already listed: a join whose answer was lost. A fresh invite re-admits it
    # with a new key, so a retry never leaves a member the joiner doesn't know of.
    key = secrets.token_urlsafe(32)
    del c["invites"][digest(token)]
    c["members"][joiner] = {"name": str(request.get("name", "?"))[:64], "joined": now(),
                            "key": digest(key)}
    save(state)
    return {"group": c["group"], "coordinator": state["id"], "coordinator_name": state["name"],
            "key": key}


def authenticated(request):
    state = load()
    if state["role"] != "coordinator":
        raise Refused("this agora is no longer coordinating")
    member = state["coordinator"]["members"].get(request.get("id", ""))
    key = request.get("key", "")
    if member is None or not isinstance(key, str) or not hmac.compare_digest(member["key"], digest(key)):
        raise Refused("not a member of this group")
    return state


def depart(request):
    state = authenticated(request)
    state["coordinator"]["members"].pop(request["id"])
    save(state)
    return {"left": state["coordinator"]["group"]}


def check(request):
    state = authenticated(request)
    return {"group": state["coordinator"]["group"], "member": True}


ROUTES = {"/join": admit, "/leave": depart, "/check": check}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        route = ROUTES.get(self.path)
        try:
            if route is None:
                raise Refused("unknown request")
            length = int(self.headers.get("content-length", "0"))
            if length > 64 * 1024:
                raise Refused("request too large")
            request = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(request, dict):
                raise Refused("malformed request")
            # one request at a time, under the same lock local commands take
            with locked():
                status, reply = 200, route(request)
        except Refused as e:
            status, reply = 409, {"error": str(e)}
        except (ValueError, KeyError) as e:
            status, reply = 400, {"error": f"malformed request: {e}"}
        body = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def serve(args):
    with locked():
        state = load()
        if state["role"] != "coordinator":
            raise Refused("only a coordinator listens; start one with agora group coordinate")
        if serving():
            raise Refused(f"the listener is already running at {serving()}")
        host, _, port = (args.listen or f"{tailscale_address()}:{PORT}").rpartition(":")
        server = http.server.HTTPServer((host, int(port)), Handler)
        address = f"{host}:{server.server_address[1]}"
        PID.write_text(f"{os.getpid()} {address}\n")
    print(f"listening for joins at {address}", flush=True)
    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        with contextlib.suppress(OSError):
            if PID.read_text().split()[0] == str(os.getpid()):
                PID.unlink()


# --------------------------------------------------------------------- member


def call(address, path, request):
    host, _, port = address.rpartition(":")
    connection = http.client.HTTPConnection(host, int(port), timeout=TIMEOUT)
    try:
        connection.request("POST", path, json.dumps(request), {"content-type": "application/json"})
        response = connection.getresponse()
        reply = json.loads(response.read() or b"{}")
    finally:
        connection.close()
    if response.status != 200:
        raise Refused(f"the coordinator refused: {reply.get('error', response.status)}")
    return reply


def parse_code(code):
    if not code.startswith(SCHEME) or "/" not in code[len(SCHEME):]:
        raise Refused(f"a join code looks like {SCHEME}HOST:PORT/TOKEN (from agora group invite)")
    address, token = code[len(SCHEME):].split("/", 1)
    return address, token


def join(args):
    address, token = parse_code(args.code)
    # Held across the request: this agora can't start coordinating mid-join.
    with locked():
        state = load()
        if state["role"] == "coordinator":
            raise Refused(
                f"this agora coordinates group {state['coordinator']['group']}, and a group has one "
                "coordinator. To join, stop coordinating first: agora group uncoordinate"
            )
        if state["role"] == "member":
            raise Refused(f"already a member of {describe_membership(state)}; leave first: agora group leave")
        held = orchestrator()
        if held:
            raise Refused(
                f"thread {held} is this agora's orchestrator, and a group has one, on its coordinator. "
                f"To join, tear it down first (a kept workspace stays): agora thread teardown {held}"
            )
        try:
            reply = call(address, "/join", {"invite": token, "id": state["id"], "name": state["name"],
                                            "role": state["role"], "members": 0,
                                            "orchestrator": False})
        except OSError as e:
            raise Refused(f"can't reach the coordinator at {address}: {e}")
        state["role"] = "member"
        state["member"] = {"group": reply["group"], "coordinator": reply["coordinator"],
                           "coordinator_name": reply["coordinator_name"], "address": address,
                           "key": reply["key"], "joined": now()}
        save(state)
    print(f"joined {describe_membership(state)}")


def leave(args):
    with locked():
        state = load()
        if state["role"] != "member":
            raise Refused("this agora is not a member of a group")
        m = state["member"]
        try:
            call(m["address"], "/leave", {"id": state["id"], "key": m["key"]})
        except (OSError, Refused) as e:
            if not args.force:
                raise Refused(
                    f"couldn't tell the coordinator ({e}). Retry when it is reachable, or forget the "
                    f"membership here with agora group leave --force and have the coordinator run "
                    f"agora group remove {state['id']}"
                )
        state["role"] = "none"
        state.pop("member")
        save(state)
    print(f"left group {m['group']}")


def status(args):
    state = load()
    report = {"id": state["id"], "name": state["name"], "role": state["role"]}
    report["orchestrator"] = orchestrator()
    if state["role"] == "coordinator":
        c = state["coordinator"]
        report.update(group=c["group"], members=len(c["members"]), listening=serving())
    elif state["role"] == "member":
        m = state["member"]
        report.update(group=m["group"], coordinator=m["coordinator_name"], address=m["address"])
        if args.check:
            try:
                call(m["address"], "/check", {"id": state["id"], "key": m["key"]})
                report["confirmed"] = True
            except (OSError, Refused) as e:
                report["confirmed"] = False
                report["problem"] = str(e)
    if args.json:
        print(json.dumps(report, indent=2))
        return
    line = f"{state['name']} ({state['id']}): "
    if state["role"] == "coordinator":
        line += (f"coordinating {report['group']} with {report['members']} member(s); listener "
                 + (f"at {report['listening']}" if report["listening"] else "not running"))
    elif state["role"] == "member":
        line += f"member of {describe_membership(state)}"
        if "confirmed" in report:
            line += "; confirmed" if report["confirmed"] else f"; NOT confirmed: {report['problem']}"
    else:
        line += "on its own"
    if report["orchestrator"]:
        line += f"; orchestrator: thread {report['orchestrator']}"
    print(line)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agora group", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("status", help="this agora's role and group")
    p.add_argument("--json", action="store_true")
    p.add_argument("--check", action="store_true", help="as a member, confirm with the coordinator")
    p.set_defaults(run=status)
    sub.add_parser("coordinate", help="start coordinating a new group").set_defaults(run=coordinate)
    sub.add_parser("uncoordinate", help="stop coordinating (refused while members remain)"
                   ).set_defaults(run=uncoordinate)
    p = sub.add_parser("serve", help="run the coordinator's join listener in the foreground")
    p.add_argument("--listen", help=f"HOST:PORT (default: this machine's Tailscale address, port {PORT})")
    p.set_defaults(run=serve)
    p = sub.add_parser("invite", help="print a one-time join code")
    p.add_argument("--ttl", type=int, default=3600, help="seconds the code stays valid")
    p.set_defaults(run=invite)
    p = sub.add_parser("members", help="list the group's members")
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=members)
    p = sub.add_parser("remove", help="remove a member")
    p.add_argument("member")
    p.set_defaults(run=remove)
    p = sub.add_parser("join", help="join a coordinator's group with a code from agora group invite")
    p.add_argument("code")
    p.set_defaults(run=join)
    p = sub.add_parser("leave", help="leave this agora's group")
    p.add_argument("--force", action="store_true", help="forget the membership even if the coordinator "
                   "can't be told")
    p.set_defaults(run=leave)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except Refused as e:
        print(f"agora group: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
