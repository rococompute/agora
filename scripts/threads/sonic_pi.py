"""Translate a Pi thread's bounded deck commands into loopback Sonic Pi OSC events."""
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import tempfile
import time


def grant(library, port=4560):
    root = Path(library).expanduser().resolve(strict=True)
    if not root.is_dir() or not 1 <= port <= 65535:
        raise ValueError("choose a track directory and an OSC port between 1 and 65535")
    return {"library": str(root), "port": port, "session": secrets.token_hex(16)}


def tracks(library):
    return {p.name: p for p in library.iterdir()
            if p.suffix.lower() in {".mp3", ".wav"} and not p.is_symlink() and p.is_file()}


def sample_file(directory, path):
    if path.suffix.lower() == ".wav":
        return path
    # Older Sonic Pi builds only load PCM samples. Convert once per source revision.
    stamp = path.stat()
    key = hashlib.sha256(json.dumps([str(path), stamp.st_ino, stamp.st_size, stamp.st_mtime_ns]).encode()).hexdigest()
    cache = directory / "sonic-pi-cache"
    cache.mkdir(exist_ok=True)
    dest = cache / (key + ".wav")
    if not dest.exists():
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise ValueError("ffmpeg is required on the Agora coordinator for MP3 playback")
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            converted = Path(tmp) / "audio.wav"
            proc = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-protocol_whitelist",
                                   "file", "-f", "mp3", "-i", str(path), "-map", "0:a:0",
                                   "-ac", "2", "-c:a", "pcm_s16le", str(converted)],
                                  capture_output=True, timeout=90)
            if proc.returncode:
                raise ValueError("ffmpeg could not decode the selected MP3")
            converted.replace(dest)
    return dest


def osc_string(value):
    raw = value.encode() + b"\0"
    return raw + b"\0" * (-len(raw) % 4)


def packet(address, *args):
    tags = {str: "s", int: "i", float: "f"}
    return osc_string(address) + osc_string("," + "".join(tags[type(a)] for a in args)) + b"".join(
        osc_string(a) if isinstance(a, str) else struct.pack(">" + tags[type(a)], a) for a in args)


def send(config, *args, timeout=15):
    nonce = secrets.token_hex(16)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        message = packet("/agora/sonic", sock.getsockname()[1], nonce, config["session"], *args)
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            # A receiver loading a track can miss a cue. It remembers completed
            # nonces so a retransmit cannot start the same track twice.
            sock.settimeout(min(1, remaining))
            sock.sendto(message, ("127.0.0.1", config["port"]))
            try:
                response, peer = sock.recvfrom(4096)
            except TimeoutError:
                continue
            if peer[0] == "127.0.0.1":
                if response == packet("/agora/ack", nonce, "ok"):
                    return {"status": "acknowledged"}
                if response == packet("/agora/ack", nonce, "error"):
                    raise ValueError("Sonic Pi rejected the command. Check the decks and the Sonic Pi log.")
    raise ValueError("No Sonic Pi acknowledgement. Check the OSC port and run the Agora receiver. "
                     "Playback state is unknown.")


def number(data, key, default, low, high):
    value = data.get(key, default)
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"{key} must be between {low} and {high}")
    return float(value)


def command(directory, cfg, data):
    config = cfg.get("sonicPi")
    if cfg.get("agent") != "pi" or cfg.get("state") != "running" or not config:
        raise ValueError("Sonic Pi is disabled or this Pi thread is stopped")
    if not isinstance(data, dict):
        raise ValueError("expected a deck command")
    op = data.get("action")
    if op == "list":
        return {"tracks": sorted(tracks(Path(config["library"])))}
    if op not in ("play", "stop", "gain", "crossfade", "preload"):
        raise ValueError("unknown deck command")
    deck = data.get("deck")
    if op == "preload":
        deck = ""
    elif deck not in ("a", "b"):
        raise ValueError("choose deck a or b")
    path = ""
    if op in ("play", "preload"):
        track = data.get("track")
        files = tracks(Path(config["library"]))
        if not isinstance(track, str) or track not in files:
            raise ValueError("choose a track returned by list")
        path = str(sample_file(directory, files[track]))
    return send(config, op, deck, path, number(data, "gain", 1, 0, 1),
                number(data, "start", 0, 0, 0.999999), number(data, "rate", 1, 0.125, 4),
                number(data, "beats", 0, 0, 256), number(data, "bpm", 120, 20, 400))
