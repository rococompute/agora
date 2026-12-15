// Push-to-talk for the operator's watch: a recording in, Gizmo's spoken reply out.
//
// Home network first. The listener binds one private IPv4 address and answers
// only clients on that address's subnet. With AGORA_VOICE_TAILNET set to this
// Mac's Tailscale address it also listens there, for the watch away from home
// (through its iPhone's Tailscale), and answers only devices that `tailscale
// whois` says belong to this Mac's own Tailscale user. TLS uses a self-signed certificate
// the watch app pins (no trust settings on the watch), and every request
// carries a bearer key. Speech stays on this Mac: SpeechTranscriber hears,
// `say` speaks. Gizmo is reached through its RPC relay, so a voice turn is
// an ordinary Pi prompt and its final assistant message is the answer.
"use strict";
const crypto = require("node:crypto");
const fs = require("node:fs");
const https = require("node:https");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { execFile, execFileSync, spawnSync } = require("node:child_process");
const { promisify } = require("node:util");

const THREAD = "gizmo";
const MAX_BODY = 8 * 1024 * 1024;
const AUDIO = { "audio/mp4": ".m4a", "audio/m4a": ".m4a", "audio/x-m4a": ".m4a", "audio/aac": ".aac",
  "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/x-caf": ".caf" };
// Gizmo's INSTRUCTIONS.md says how to answer a message with this mark, so
// the chat shows only what was said.
const VOICE_MARK = "🎙 ";

class Refusal extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function settings(env = process.env) {
  const bind = env.AGORA_VOICE_BIND;
  if (!bind) throw new Error("Set AGORA_VOICE_BIND to this Mac's home Wi-Fi address (System Settings > Wi-Fi > Details), e.g. 192.168.1.20");
  if (!net.isIPv4(bind) || !privateIPv4(bind)) {
    throw new Error(`AGORA_VOICE_BIND=${bind} must be a private IPv4 address (10/8, 172.16/12, 192.168/16, or 127/8 for tests) so the endpoint stays on the home network`);
  }
  const iface = Object.values(os.networkInterfaces()).flat().find(i => i && i.family === "IPv4" && i.address === bind);
  if (!iface) throw new Error(`No network interface has ${bind}; check the Mac's current Wi-Fi address`);
  const tailnet = env.AGORA_VOICE_TAILNET || null;
  if (tailnet && !(net.isIPv4(tailnet) && tailnetIPv4(tailnet))) {
    throw new Error(`AGORA_VOICE_TAILNET=${tailnet} must be this Mac's Tailscale IPv4 address (100.64.0.0/10; tailscale ip -4)`);
  }
  const timeout = Number(env.AGORA_VOICE_TIMEOUT || 300);
  if (!(timeout > 0)) throw new Error("AGORA_VOICE_TIMEOUT is a number of seconds");
  return {
    bind, netmask: iface.netmask, tailnet,
    tailscale: env.AGORA_VOICE_TAILSCALE || "tailscale",
    port: Number(env.AGORA_VOICE_PORT || 18770),
    home: path.resolve(env.AGORA_HOME || path.resolve(__dirname, "../.agora")),
    dir: path.resolve(env.AGORA_VOICE_DIR || path.join(os.homedir(), "Library/Application Support/agora/voice")),
    key: env.AGORA_VOICE_KEY,
    timeout: timeout * 1000,
    voice: env.AGORA_VOICE_SAY_VOICE || "",
  };
}

function privateIPv4(address) {
  const [a, b] = address.split(".").map(Number);
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

// Tailscale hands out addresses from the CGNAT range 100.64.0.0/10.
function tailnetIPv4(address) {
  const [a, b] = address.split(".").map(Number);
  return a === 100 && b >= 64 && b <= 127;
}

// Whether a tailnet peer belongs to the Tailscale user this Mac is signed in
// as, so a device someone shared into the tailnet is refused. Answers are
// cached briefly; any failure to ask refuses.
function tailnetOwner(cfg, run = promisify(execFile)) {
  const cache = new Map();
  return async remote => {
    const hit = cache.get(remote);
    if (hit && hit.until > Date.now()) return hit.ok;
    let ok = false;
    try {
      const json = async args => JSON.parse((await run(cfg.tailscale, args, { timeout: 5000 })).stdout);
      const [self, peer] = await Promise.all([json(["status", "--json", "--peers=false"]), json(["whois", "--json", remote])]);
      ok = Boolean(self.Self && peer.UserProfile) && String(self.Self.UserID) === String(peer.UserProfile.ID);
    } catch {}
    cache.set(remote, { ok, until: Date.now() + 5 * 60 * 1000 });
    return ok;
  };
}

function sameSubnet(a, b, mask) {
  const n = s => s.split(".").reduce((v, part) => ((v << 8) | Number(part)) >>> 0, 0);
  return ((n(a) ^ n(b)) & n(mask)) === 0;
}

function bearerKey(cfg) {
  if (cfg.key) {
    if (!/^[0-9a-f]{64}$/.test(cfg.key)) throw new Error("AGORA_VOICE_KEY must be 64 lowercase hex characters (openssl rand -hex 32)");
    return { key: cfg.key, file: null };
  }
  const file = path.join(cfg.dir, "key");
  try {
    return { key: fs.readFileSync(file, "utf8").trim(), file };
  } catch (e) {
    if (e.code !== "ENOENT") throw e;
  }
  const key = crypto.randomBytes(32).toString("hex");
  fs.writeFileSync(file, key + "\n", { mode: 0o600, flag: "wx" });
  return { key, file };
}

// A self-signed P-256 certificate for exactly the bind address. A new address
// gets a new certificate, and the watch app needs the new pin.
function certificate(cfg) {
  const dir = path.join(cfg.dir, "tls");
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const certFile = path.join(dir, "cert.pem"), keyFile = path.join(dir, "key.pem");
  let cert;
  try {
    cert = new crypto.X509Certificate(fs.readFileSync(certFile));
    if (!cert.checkIP(cfg.bind)) cert = null;
  } catch {
    cert = null;
  }
  if (!cert) {
    const tmp = fs.mkdtempSync(path.join(dir, "new-"));
    try {
      execFileSync("openssl", [
        "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
        "-keyout", path.join(tmp, "key.pem"), "-out", path.join(tmp, "cert.pem"), "-days", "3650",
        "-subj", "/CN=Agora voice", "-addext", `subjectAltName=IP:${cfg.bind}`,
        "-addext", "extendedKeyUsage=serverAuth",
      ], { stdio: ["ignore", "ignore", "pipe"] });
      fs.chmodSync(path.join(tmp, "key.pem"), 0o600);
      fs.renameSync(path.join(tmp, "key.pem"), keyFile);
      fs.renameSync(path.join(tmp, "cert.pem"), certFile);
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
    cert = new crypto.X509Certificate(fs.readFileSync(certFile));
  }
  const spki = cert.publicKey.export({ type: "spki", format: "der" });
  return {
    cert: fs.readFileSync(certFile), key: fs.readFileSync(keyFile), certFile,
    pin: "sha256/" + crypto.createHash("sha256").update(spki).digest("base64"),
  };
}

// Compile the transcriber once per source version; older builds are removed.
function transcriber(cfg) {
  const source = path.join(__dirname, "transcribe.swift");
  const hash = crypto.createHash("sha256").update(fs.readFileSync(source)).digest("hex").slice(0, 12);
  const dir = path.join(cfg.dir, "bin");
  const bin = path.join(dir, "transcribe-" + hash);
  if (!fs.existsSync(bin)) {
    fs.mkdirSync(dir, { recursive: true });
    execFileSync("xcrun", ["swiftc", "-O", "-parse-as-library", source, "-o", bin + ".tmp"], { stdio: "inherit" });
    fs.renameSync(bin + ".tmp", bin);
  }
  for (const name of fs.readdirSync(dir)) {
    if (name.startsWith("transcribe-") && path.join(dir, name) !== bin) fs.rmSync(path.join(dir, name), { force: true });
  }
  return bin;
}

function run(file, args, timeout) {
  return new Promise((resolve, reject) => {
    execFile(file, args, { timeout, maxBuffer: 1024 * 1024 }, (error, stdout, stderr) => {
      if (error) reject(new Error(`${path.basename(file)} failed: ${(stderr || error.message).trim()}`));
      else resolve(stdout);
    });
  });
}

function threadState(cfg, thread = THREAD) {
  try {
    return JSON.parse(fs.readFileSync(path.join(cfg.home, "runtime", thread, "thread.json"), "utf8"));
  } catch {
    return null;
  }
}

// One Pi prompt through Gizmo's RPC relay. Resolves with the text of the last
// assistant message once Pi settles, so tool calls in between are not spoken.
function ask(cfg, message, thread = THREAD) {
  const state = threadState(cfg, thread);
  if (!state || state.state !== "running" || !state.rpc) {
    throw new Refusal(503, `${thread} isn't running in RPC mode; start it with ${thread === THREAD ? "gizmo/scripts/start --rpc" : "agora thread start " + thread + " --rpc"}`);
  }
  const id = "voice-" + crypto.randomBytes(6).toString("hex");
  return new Promise((resolve, reject) => {
    const sock = net.connect(path.join(cfg.home, "runtime", thread, "gizmo-rpc.sock"));
    let buffer = Buffer.alloc(0), accepted = false, settled = false, ownTurn = false, answer = "";
    const finish = (error, value) => {
      clearTimeout(timer);
      sock.destroy();
      if (error) reject(error); else resolve(value);
    };
    const timer = setTimeout(() => finish(new Refusal(504,
      `${thread} is still working; the answer will be in its chat`)), cfg.timeout);
    sock.on("connect", () => sock.write(JSON.stringify({ type: "prompt", id, message }) + "\n"));
    sock.on("error", e => finish(new Refusal(503, `${thread}'s chat relay is unavailable (${e.code || e.message})`)));
    sock.on("close", () => finish(new Refusal(503, `${thread}'s chat relay closed before it answered`)));
    sock.on("data", chunk => {
      buffer = Buffer.concat([buffer, chunk]);
      // Split on LF only: JSON strings may hold U+2028/U+2029.
      let nl;
      while ((nl = buffer.indexOf(10)) >= 0) {
        const line = buffer.subarray(0, nl).toString("utf8").replace(/\r$/, "");
        buffer = buffer.subarray(nl + 1);
        let event;
        try { event = JSON.parse(line); } catch { continue; }
        if (event.type === "relay_error") return finish(new Refusal(503, `${thread}'s chat relay refused: ${event.message}`));
        if (event.type === "response" && event.id === id) {
          if (!event.success) return finish(new Refusal(409, `${thread} didn't take the message: ${event.error}`));
          if (event.data && event.data.disposition === "handled") return finish(null, "");
          accepted = true;
        } else if (event.type === "message_end" && event.message?.role === "user") {
          if (ownTurn && textOf(event.message.content) !== message) settled = true;
          ownTurn = textOf(event.message.content) === message;
        } else if (ownTurn && event.type === "message_end" && event.message?.role === "assistant") {
          if (event.message.stopReason === "error" || event.message.stopReason === "aborted") {
            return finish(new Refusal(502, event.message.errorMessage || `${thread} could not finish the turn`));
          }
          const text = textOf(event.message.content);
          if (text) answer = text;
        } else if (ownTurn && event.type === "agent_settled") {
          settled = true;
        }
        if (accepted && settled) return finish(null, answer);
      }
    });
  });
}

function textOf(content) {
  if (typeof content === "string") return content.trim();
  return (Array.isArray(content) ? content : [])
    .filter(block => block && block.type === "text" && typeof block.text === "string")
    .map(block => block.text).join("\n").trim();
}

async function speak(cfg, text) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agora-voice-"));
  try {
    fs.writeFileSync(path.join(tmp, "reply.txt"), text);
    const out = path.join(tmp, "reply.m4a");
    // -f reads the text from a file, so a reply can't be taken for an option.
    await run("say", ["-o", out, "--data-format=aac", ...(cfg.voice ? ["-v", cfg.voice] : []),
      "-f", path.join(tmp, "reply.txt")], 120000);
    return fs.readFileSync(out);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

async function hear(bin, body, ext) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agora-voice-"));
  try {
    const file = path.join(tmp, "speech" + ext);
    fs.writeFileSync(file, body);
    return (await run(bin, [file], 120000)).trim();
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const parts = [];
    let size = 0;
    req.on("data", chunk => {
      size += chunk.length;
      if (size > MAX_BODY) {
        reject(new Refusal(413, "recording exceeds 8 MiB"));
        req.destroy();
      } else parts.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(parts)));
    req.on("error", reject);
  });
}

function equalKey(given, key) {
  const digest = s => crypto.createHash("sha256").update(s).digest();
  return crypto.timingSafeEqual(digest(given), digest("Bearer " + key));
}

function serve(cfg, { key, tls, bin, log = console.error, owner = cfg.tailnet ? tailnetOwner(cfg) : null }) {
  const busy = new Set();
  const clients = [];
  const clientsFile = path.join(cfg.dir, "clients.json");
  if (fs.existsSync(clientsFile)) {
    for (const client of JSON.parse(fs.readFileSync(clientsFile, "utf8"))) {
      if (client?.id === "default" && client.key === undefined) client.key = key;
      if (!client || typeof client.id !== "string" || typeof client.thread !== "string" ||
          (client.id === "default" ? client.key !== key : client.key === key) ||
          !/^[a-z][a-z0-9-]{0,63}$/.test(client.id || "") ||
          !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(client.thread || "") ||
          !/^[0-9a-f]{64}$/.test(client.key || "") ||
          clients.some(c => c.id === client.id || c.key === client.key)) {
        throw new Error("invalid or duplicate voice client");
      }
      clients.push(client);
    }
  }
  if (!clients.some(c => c.id === "default")) clients.push({id:"default", key, thread:THREAD});
  const turns = path.join(cfg.dir, "turns");
  fs.mkdirSync(turns, {recursive:true, mode:0o700});
  const reply = (res, status, value) => {
    const body = JSON.stringify(value);
    res.writeHead(status, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body),
      "Cache-Control": "no-store" });
    res.end(body);
  };
  const server = https.createServer({ cert: tls.cert, key: tls.key, minVersion: "TLSv1.2" }, async (req, res) => {
    try {
      const remote = (req.socket.remoteAddress || "").replace(/^::ffff:/, "");
      const local = (req.socket.localAddress || "").replace(/^::ffff:/, "");
      if (cfg.tailnet && local === cfg.tailnet) {
        if (!net.isIPv4(remote) || !tailnetIPv4(remote) || !(await owner(remote))) {
          throw new Refusal(403, "voice over Tailscale is only answered for this Mac's own Tailscale user");
        }
      } else if (!net.isIPv4(remote) || !sameSubnet(remote, cfg.bind, cfg.netmask)) {
        throw new Refusal(403, "voice is only answered on the home network");
      }
      const client = clients.find(c => equalKey(req.headers.authorization || "", c.key));
      if (!client) throw new Refusal(401, "missing or wrong voice key");
      const thread = client.thread;
      const url = new URL(req.url, "https://voice.invalid");
      if (req.method === "GET" && url.pathname === "/voice/health") {
        const state = threadState(cfg, thread);
        const status = state?.state || "absent";
        const health = thread === THREAD ? {gizmo: status} : {thread, state: status};
        return reply(res, 200, {...health, rpc: Boolean(state?.rpc)});
      }
      if (req.method !== "POST" || url.pathname !== "/voice") throw new Refusal(404, "POST /voice or GET /voice/health");
      let receipt;
      let heard;
      let stage = "transcription";
      const id = req.headers["idempotency-key"];
      if (id !== undefined && !/^[a-zA-Z0-9_-]{1,96}$/.test(id)) throw new Refusal(400, "invalid turn ID");
      const type = (req.headers["content-type"] || "").split(";")[0].trim().toLowerCase();
      if (type !== "text/plain" && !AUDIO[type]) {
        throw new Refusal(415, `send audio (${Object.keys(AUDIO).join(", ")}) or text/plain`);
      }
      const body = await readBody(req);
      const fingerprint = crypto.createHash("sha256").update(JSON.stringify([thread, type, url.searchParams.get("speak") !== "0"])).update(body).digest("hex");
      const record = id && path.join(turns, client.id + "." + id + ".json");
      if (record && fs.existsSync(record)) {
        const prior = JSON.parse(fs.readFileSync(record, "utf8"));
        if (prior.fingerprint !== fingerprint) throw new Refusal(409, "turn ID already used for another request");
        if (!prior.status) throw new Refusal(409, "turn already submitted; outcome pending");
        return reply(res, prior.status, prior.result);
      }
      if (busy.has(thread)) throw new Refusal(409, "another voice turn is in progress");
      busy.add(thread);
      try {
        if (record) {
          fs.writeFileSync(record, JSON.stringify({fingerprint}), {flag:"wx",mode:0o600});
          receipt = (status, result) => {
            fs.writeFileSync(record + ".tmp", JSON.stringify({fingerprint,status,result}), {mode:0o600});
            fs.renameSync(record + ".tmp", record);
          };
        }
        heard = type === "text/plain" ? body.toString("utf8").trim() : await hear(bin, body, AUDIO[type]);
        if (!heard) throw new Refusal(422, "no speech was recognized");
        stage = "agent";
        const answer = await ask(cfg, VOICE_MARK + heard, thread);
        const result = {heard, reply:answer};
        if (answer && url.searchParams.get("speak") !== "0") {
          try {
            result.audio = {type:"audio/mp4", data:(await speak(cfg, answer)).toString("base64")};
          } catch (e) {
            log("voice: audio synthesis failed: " + e.message);
            result.audioError = "Speech playback is unavailable";
          }
        }
        if (receipt) receipt(200, result);
        return reply(res, 200, result);
      } catch (e) {
        const result = {error:e.message, stage, ...(heard ? {heard} : {})};
        if (receipt) receipt(e.status || 500, result);
        return reply(res, e.status || 500, result);
      } finally {
        busy.delete(thread);
      }
    } catch (e) {
      if (!(e instanceof Refusal)) log("voice: " + e.message);
      if (!res.headersSent) reply(res, e.status || 500, { error: e.message });
    }
  });
  // A turn may wait on Gizmo for the whole timeout, then on speech synthesis.
  server.requestTimeout = cfg.timeout + 180000;
  return server;
}

function setup(cfg) {
  fs.mkdirSync(cfg.dir, { recursive: true, mode: 0o700 });
  const { key, file } = bearerKey(cfg);
  const tls = certificate(cfg);
  return { key, keyFile: file, tls, url: `https://${cfg.bind}:${cfg.port}/voice`,
    tailnetUrl: cfg.tailnet ? `https://${cfg.tailnet}:${cfg.port}/voice` : null };
}

// A per-user LaunchAgent keeps the endpoint running across logins and
// restarts it after a crash or while the Wi-Fi address is not up yet.
function agentPaths(env = process.env) {
  const label = env.AGORA_VOICE_LABEL || "org.rococompute.agora-voice";
  return { label, domain: `gui/${process.getuid()}`,
    plist: path.join(os.homedir(), "Library/LaunchAgents", label + ".plist"),
    log: path.join(os.homedir(), "Library/Logs", label + ".log") };
}

function uninstall() {
  const agent = agentPaths();
  const stopped = spawnSync("launchctl", ["bootout", `${agent.domain}/${agent.label}`], { stdio: "ignore" }).status === 0;
  fs.rmSync(agent.plist, { force: true });
  console.error(`voice: ${stopped ? "stopped and removed" : "removed"} ${agent.label}`);
}

function install(cfg) {
  if (process.env.AGORA_VOICE_KEY) throw new Error("unset AGORA_VOICE_KEY: the LaunchAgent reads the key file so the key stays out of its plist");
  transcriber(cfg);  // Compile now, so a broken toolchain shows here rather than in the agent's log.
  const agent = agentPaths();
  const env = { AGORA_VOICE_BIND: cfg.bind, AGORA_VOICE_PORT: String(cfg.port), AGORA_HOME: cfg.home,
    AGORA_VOICE_DIR: cfg.dir, AGORA_VOICE_TIMEOUT: String(cfg.timeout / 1000), PATH: process.env.PATH || "/usr/bin:/bin" };
  if (cfg.voice) env.AGORA_VOICE_SAY_VOICE = cfg.voice;
  if (cfg.tailnet) {
    env.AGORA_VOICE_TAILNET = cfg.tailnet;
    // launchd's PATH may not reach the Tailscale CLI, so record where it is now.
    const found = spawnSync("/bin/sh", ["-c", 'command -v "$0"', cfg.tailscale], { encoding: "utf8" }).stdout.trim();
    if (!found) throw new Error(`no ${cfg.tailscale} on PATH; set AGORA_VOICE_TAILSCALE to the Tailscale CLI`);
    env.AGORA_VOICE_TAILSCALE = found;
  }
  const xml = v => String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const entries = Object.entries(env).map(([k, v]) => `    <key>${xml(k)}</key><string>${xml(v)}</string>`).join("\n");
  fs.mkdirSync(path.dirname(agent.plist), { recursive: true });
  fs.mkdirSync(path.dirname(agent.log), { recursive: true });
  fs.writeFileSync(agent.plist, `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>${xml(agent.label)}</string>
  <key>ProgramArguments</key>
  <array><string>${xml(process.execPath)}</string><string>${xml(__filename)}</string></array>
  <key>EnvironmentVariables</key>
  <dict>
${entries}
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardErrorPath</key><string>${xml(agent.log)}</string>
</dict>
</plist>
`);
  spawnSync("launchctl", ["bootout", `${agent.domain}/${agent.label}`], { stdio: "ignore" });
  // bootout returns before launchd lets go of the old job; bootstrap fails
  // with an I/O error until it has.
  for (let attempt = 1; ; attempt++) {
    const loaded = spawnSync("launchctl", ["bootstrap", agent.domain, agent.plist], { encoding: "utf8" });
    if (loaded.status === 0) break;
    if (attempt === 20) throw new Error(`launchctl bootstrap failed: ${(loaded.stderr || "").trim()}`);
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 500);
  }
  console.error(`voice: installed ${agent.label}; log ${agent.log}; remove with --uninstall`);
}

function main(argv) {
  if (argv.includes("--uninstall")) return uninstall();
  const cfg = settings();
  const { key, keyFile, tls, url, tailnetUrl } = setup(cfg);
  const info = { url, tailnetUrl, pin: tls.pin, certificate: tls.certFile, keyFile: keyFile || "AGORA_VOICE_KEY" };
  if (argv.includes("--info")) {
    process.stdout.write(JSON.stringify(info, null, 2) + "\n");
    return;
  }
  if (argv.includes("--install")) return install(cfg);
  const bin = transcriber(cfg);
  const server = serve(cfg, { key, tls, bin });
  server.listen(cfg.port, cfg.bind, () => console.error(`voice: listening at ${url} (pin ${tls.pin}, key ${info.keyFile})`));
  const servers = [server];
  if (cfg.tailnet) {
    // Same handler, certificate and turn lock. Tailscale may come up after this
    // starts or drop for a while: keep trying instead of taking the home
    // listener down with it.
    const tail = https.createServer({ cert: tls.cert, key: tls.key, minVersion: "TLSv1.2" },
      (req, res) => server.emit("request", req, res));
    tail.requestTimeout = server.requestTimeout;
    const listen = () => tail.listen(cfg.port, cfg.tailnet);
    tail.on("listening", () => console.error(`voice: also listening at ${tailnetUrl} for this Mac's Tailscale user`));
    tail.on("error", e => {
      console.error(`voice: Tailscale listener: ${e.message}; retrying in 30s`);
      setTimeout(listen, 30000).unref();
    });
    listen();
    servers.push(tail);
  }
  for (const signal of ["SIGINT", "SIGTERM"]) {
    process.on(signal, () => Promise.all(servers.map(s => new Promise(r => s.close(r)))).then(() => process.exit(0)));
  }
}

module.exports = { ask, privateIPv4, sameSubnet, serve, settings, setup, tailnetIPv4, tailnetOwner, textOf, transcriber };

if (require.main === module) {
  try {
    main(process.argv.slice(2));
  } catch (e) {
    console.error("voice: " + e.message);
    process.exit(2);
  }
}
