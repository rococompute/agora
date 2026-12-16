"""Host-owned workspaces and review handoff for restricted gremlins."""
import base64
import hashlib
import json
from pathlib import PurePosixPath

import repository
from state import locked, commit_landing, decide

FILE_BYTES = 32768
MAX_FILES = 16
REQUEST_BYTES = 4 * 1024 * 1024


def grant(repo, base, paths, goal):
    if len(paths) > MAX_FILES or len(set(paths)) != len(paths):
        raise ValueError("disclose at most 16 distinct tracked text files")
    files = []
    for name in paths:
        repository.path_ok(name)
        parts = [part.lower() for part in PurePosixPath(name).parts]
        if (any(part in (".ssh", ".aws", ".gnupg", ".kube", ".config", ".npmrc", ".netrc",
                         ".git-credentials", ".pypirc", "credentials.json", "auth.json",
                         "id_rsa", "id_ecdsa", "id_ed25519")
                or part.startswith(".env") for part in parts)
                or parts[-1].endswith((".key", ".pem", ".p12", ".pfx"))):
            raise ValueError("credential paths cannot be disclosed")
        row = repository.git(repo, "--literal-pathspecs", "ls-tree", "-z", base, "--", name)
        meta, _, found = row.rstrip(b"\0").partition(b"\t")
        if found != name.encode() or not meta.startswith((b"100644 blob ", b"100755 blob ")):
            raise ValueError(f"disclose requires a tracked regular file: {name}")
        oid = meta.split()[-1].decode()
        if int(repository.git(repo, "cat-file", "-s", oid)) > FILE_BYTES:
            raise ValueError(f"disclosed file exceeds 32768 bytes: {name}")
        text = repository.git(repo, "cat-file", "blob", oid).decode("utf-8")
        if "\0" in text or "PRIVATE KEY-----" in text:
            raise ValueError(f"unsupported disclosed content: {name}")
        files.append({"name": name, "text": text, "mode": int(meta.split()[0], 8)})
    return {"base": base, "goal": goal, "files": files}


def finish(directory, payload, token):
    with locked(directory) as state:
        if not state.get("restrictedGremlin") or (directory / "token").read_text().strip() != token:
            raise ValueError("expired restricted gremlin session")
        if not isinstance(payload, dict) or payload.keys() != {"base", "files"}:
            raise ValueError("expected base and files")
        manifest = json.loads((directory / "gremlin-grant.json").read_text())
        files = payload["files"]
        expected = {item["name"]: item for item in manifest["files"]}
        if payload["base"] != manifest["base"] or not isinstance(files, dict) or files.keys() != expected.keys():
            raise ValueError("submission does not match this workspace grant")
        changes = {}
        for name, text in files.items():
            if not isinstance(text, str) or len(text.encode()) > FILE_BYTES or "\0" in text:
                raise ValueError("invalid disclosed file content")
            if text != expected[name]["text"]:
                changes[name] = {"mode": expected[name]["mode"], "data": base64.b64encode(text.encode()).decode()}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        if digest == state.get("reviewDigest"):
            return {"landing": state["reviewLanding"]}
        if state["state"] != "running":
            raise ValueError("restricted gremlin is not running")
        number = None
        if changes:
            repo = directory / "repo"
            base = manifest["base"]
            if repository.head(repo) != base:
                raise ValueError("repository changed since the workspace was disclosed")
            title = "Gremlin workspace changes"
            commit = commit_landing(directory, state, base, changes, title, "Restricted workspace submission")
            number = len(state["landings"]) + 1
            repository.git(repo, "update-ref", f"refs/heads/land/{number}", commit)
            state["landings"].append({"id": number, "base": base, "commit": commit, "title": title,
                                      "note": "Restricted workspace submission", "output": "", "state": "pending"})
        summary = "Completed without changes."
        if number is not None:
            summary = f"Merged landing {number}." if state["self_merge"] else f"Pending review of landing {number}."
        state.update(state="finished", reviewDigest=digest, reviewLanding=number, summary=summary)
        if number is not None and state["self_merge"]:
            decide(directory, state, state["landings"][-1], "merge")
        return {"landing": number}
