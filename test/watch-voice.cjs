// End-to-end check of watch/voice.cjs against a stand-in for Gizmo's RPC relay.
// Real TLS, real on-device transcription and real `say`; only Pi is faked.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const https = require("node:https");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { execFileSync, spawn, spawnSync } = require("node:child_process");
const { privateIPv4, sameSubnet, tailnetIPv4, tailnetOwner, textOf } = require("../watch/voice.cjs");

const VOICE = path.resolve(__dirname, "../watch/voice.cjs");
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agora-voice-"));
const home = path.join(tmp, "home");
const runtime = path.join(home, "runtime", "gizmo");
fs.mkdirSync(runtime, { recursive: true });
const thread = { id: "gizmo", agent: "pi", state: "running", rpc: true, orchestrator: true };
const writeThread = fields => fs.writeFileSync(path.join(runtime, "thread.json"), JSON.stringify({ ...thread, ...fields }));
writeThread({});

// The relay forwards Pi's JSONL both ways and admits one client.
const prompts = [];
let attached = false;
const relay = net.createServer(client => {
  if (attached) {
    client.end(JSON.stringify({ type: "relay_error", message: "a client is already attached" }) + "\n");
    return;
  }
  let buffer = "";
  client.on("data", chunk => {
    buffer += chunk;
    let nl;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const command = JSON.parse(buffer.slice(0, nl));
      buffer = buffer.slice(nl + 1);
      prompts.push(command.message);
      const send = value => client.write(JSON.stringify(value) + "\n");
      if (command.message.includes("while busy")) {
        send({ id: command.id, type: "response", command: "prompt", success: false, error: "Agent is already processing" });
        continue;
      }
      send({ type: "agent_start" });
      send({ id: command.id, type: "response", command: "prompt", success: true, data: { disposition: "started" } });
      if (command.message.includes("take forever")) continue;
      send({ type: "message_end", message: { role: "user", content: command.message } });
      send({ type: "message_end", message: { role: "assistant", content: [
        { type: "text", text: "Let me look." }, { type: "toolCall", name: "bash", arguments: {} }] } });
      send({ type: "message_end", message: { role: "toolResult", content: [{ type: "text", text: "ls output" }] } });
      // A U+2028 inside a JSON string is not a record boundary.
      send({ type: "message_end", message: { role: "assistant", content: [
        { type: "thinking", thinking: "count them" }, { type: "text", text: "Two threads are running. Both are healthy." }] } });
      send({ type: "agent_end" });
      send({ type: "agent_settled", aborted: false });
    }
  });
});

function free() {
  return new Promise(resolve => {
    const s = net.createServer().listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => resolve(port)); });
  });
}

function request(port, ca, { method = "POST", pathname = "/voice", type = "text/plain", body = "", key, turn }) {
  return new Promise((resolve, reject) => {
    const req = https.request({ host: "127.0.0.1", port, method, path: pathname, ca, agent:false, headers: {
      "Content-Type": type, ...(turn ? {"Idempotency-Key":turn} : {}), ...(key ? { Authorization: "Bearer " + key } : {}) } }, res => {
      const parts = [], spki = res.socket.getPeerX509Certificate().publicKey.export({ type: "spki", format: "der" });
      res.on("data", c => parts.push(c));
      res.on("end", () => resolve({ status: res.statusCode, json: JSON.parse(Buffer.concat(parts)),
        spki }));
    });
    req.on("error", reject);
    req.end(body);
  });
}

async function main() {
  assert.ok(privateIPv4("192.168.1.77") && privateIPv4("10.0.0.2") && privateIPv4("172.20.1.1"));
  assert.ok(!privateIPv4("100.101.102.103") && !privateIPv4("8.8.8.8") && !privateIPv4("172.32.0.1"));
  assert.ok(sameSubnet("192.168.1.20", "192.168.1.77", "255.255.255.0"));
  assert.ok(!sameSubnet("192.168.2.20", "192.168.1.77", "255.255.255.0"));
  assert.equal(textOf([{ type: "text", text: " a " }, { type: "image" }, { type: "text", text: "b" }]), "a \nb");

  // Over Tailscale only this Mac's own user's devices are answered.
  assert.ok(tailnetIPv4("100.64.0.1") && tailnetIPv4("100.127.255.254"));
  assert.ok(!tailnetIPv4("100.128.0.1") && !tailnetIPv4("100.63.0.1") && !tailnetIPv4("192.168.1.77"));
  const peers = { "100.100.1.1": 7, "100.100.1.2": 8 };
  let calls = 0;
  const fake = async (_, args) => {
    calls++;
    if (args[0] === "status") return { stdout: JSON.stringify({ Self: { UserID: 7 } }) };
    if (!(args[2] in peers)) throw new Error("no such peer");
    return { stdout: JSON.stringify({ UserProfile: { ID: peers[args[2]] } }) };
  };
  const owner = tailnetOwner({ tailscale: "tailscale" }, fake);
  assert.equal(await owner("100.100.1.1"), true);
  assert.equal(await owner("100.100.1.2"), false, "another user's shared device");
  assert.equal(await owner("100.100.1.3"), false, "unknown peer");
  const before = calls;
  assert.equal(await owner("100.100.1.1"), true);
  assert.equal(calls, before, "answers are cached");

  const port = await free();
  const env = { ...process.env, AGORA_HOME: home, AGORA_VOICE_DIR: path.join(tmp, "voice"),
    AGORA_VOICE_BIND: "127.0.0.1", AGORA_VOICE_PORT: String(port), AGORA_VOICE_TIMEOUT: "3" };
  delete env.AGORA_VOICE_KEY;

  for (const bind of ["100.101.102.103", "8.8.8.8", "0.0.0.0"]) {
    const refused = spawnSync(process.execPath, [VOICE, "--info"], { env: { ...env, AGORA_VOICE_BIND: bind }, encoding: "utf8" });
    assert.equal(refused.status, 2, bind);
    assert.match(refused.stderr, /private IPv4/);
  }

  const offTailnet = spawnSync(process.execPath, [VOICE, "--info"], { env: { ...env, AGORA_VOICE_TAILNET: "192.168.1.9" }, encoding: "utf8" });
  assert.equal(offTailnet.status, 2);
  assert.match(offTailnet.stderr, /Tailscale IPv4/);
  const tailInfo = JSON.parse(execFileSync(process.execPath, [VOICE, "--info"],
    { env: { ...env, AGORA_VOICE_TAILNET: "100.101.102.103" }, encoding: "utf8" }));
  assert.equal(tailInfo.tailnetUrl, `https://100.101.102.103:${port}/voice`);

  const info = JSON.parse(execFileSync(process.execPath, [VOICE, "--info"], { env, encoding: "utf8" }));
  assert.equal(info.url, `https://127.0.0.1:${port}/voice`);
  assert.equal(info.tailnetUrl, null);
  const key = fs.readFileSync(info.keyFile, "utf8").trim();
  assert.match(key, /^[0-9a-f]{64}$/);
  assert.equal(fs.statSync(info.keyFile).mode & 0o777, 0o600);
  const ca = fs.readFileSync(info.certificate);
  // The certificate and key survive a restart; the pin stays the same.
  assert.equal(JSON.parse(execFileSync(process.execPath, [VOICE, "--info"], { env, encoding: "utf8" })).pin, info.pin);

  await new Promise(resolve => relay.listen(path.join(runtime, "gizmo-rpc.sock"), resolve));
  const notesKey = crypto.randomBytes(32).toString("hex");
  fs.writeFileSync(path.join(env.AGORA_VOICE_DIR, "clients.json"),
    JSON.stringify([{id:"watch-notes",thread:"notes",key:notesKey}]), {mode:0o600});
  const notes = path.join(home, "runtime", "notes");
  fs.mkdirSync(notes);
  fs.writeFileSync(path.join(notes,"thread.json"), JSON.stringify({id:"notes",agent:"pi",state:"running",rpc:true}));
  const notesRelay = net.createServer(client => relay.emit("connection",client));
  await new Promise(resolve => notesRelay.listen(path.join(notes,"gizmo-rpc.sock"),resolve));
  const server = spawn(process.execPath, [VOICE], { env, stdio: ["ignore", "ignore", "pipe"] });
  let log = "";
  await new Promise((resolve, reject) => {
    server.stderr.on("data", c => { log += c; if (log.includes("listening")) resolve(); });
    server.on("exit", code => reject(new Error(`voice exited ${code}: ${log}`)));
  });
  try {
    const ask = opts => request(port, ca, { key, ...opts });

    let r = await request(port, ca, { body: "hi" });
    assert.equal(r.status, 401);
    assert.equal("sha256/" + crypto.createHash("sha256").update(r.spki).digest("base64"), info.pin);
    assert.equal((await request(port, ca, { body: "hi", key: "0".repeat(64) })).status, 401);
    assert.deepEqual((await ask({ method: "GET", pathname: "/voice/health" })).json, { gizmo: "running", rpc: true });
    assert.equal((await ask({ type: "image/png", body: "x" })).status, 415);
    assert.equal((await ask({ body: "   " })).status, 422);

    r = await ask({ body: "What is running?" });
    assert.equal(r.status, 200, JSON.stringify(r.json));
    assert.equal(r.json.heard, "What is running?");
    assert.equal(r.json.reply, "Two threads are running. Both are healthy.");
    const audio = Buffer.from(r.json.audio.data, "base64");
    assert.equal(r.json.audio.type, "audio/mp4");
    assert.equal(audio.subarray(4, 8).toString(), "ftyp");
    assert.equal(prompts.at(-1), "🎙 What is running?");

    r = await ask({ body: "No audio please", pathname: "/voice?speak=0" });
    assert.equal(r.status, 200);
    assert.equal(r.json.audio, undefined);

    const named = {key:notesKey,turn:"same",body:"Notes question",pathname:"/voice?speak=0"};
    const legacy = {...named,key,body:"Gizmo question"};
    const beforeTurns = prompts.length;
    const [one,two] = await Promise.all([ask(named),ask(legacy)]);
    assert.equal(one.status,200);
    assert.equal(two.status,200);
    assert.deepEqual(await ask(named),one);
    assert.equal(prompts.length,beforeTurns + 2);
    assert.equal((await ask({...named,body:"changed"})).status,409);
    fs.writeFileSync(path.join(notes,"thread.json"),JSON.stringify({state:"stopped"}));
    const stopped = await ask({...named,turn:"next"});
    assert.equal(stopped.status,503);
    assert.equal(stopped.json.stage,"agent");
    assert.equal(stopped.json.heard,named.body);
    assert.match(stopped.json.error,/notes/);

    const recording = path.join(tmp, "question.m4a");
    execFileSync("say", ["-o", recording, "--data-format=aac", "Gizmo, which threads are running right now?"]);
    r = await ask({ type: "audio/mp4", body: fs.readFileSync(recording) });
    assert.equal(r.status, 200, JSON.stringify(r.json));
    assert.match(r.json.heard, /threads are running/i);
    assert.ok(prompts.at(-1).endsWith(r.json.heard));

    r = await ask({ body: "Ask while busy" });
    assert.equal(r.status, 409);
    assert.match(r.json.error, /already processing/);

    r = await ask({ body: "This will take forever" });
    assert.equal(r.status, 504);
    assert.match(r.json.error, /still working/);

    attached = true;
    r = await ask({ body: "Anyone there?" });
    assert.equal(r.status, 503);
    assert.match(r.json.error, /already attached/);
    attached = false;

    writeThread({ rpc: false });
    r = await ask({ body: "Anyone there?" });
    assert.equal(r.status, 503);
    assert.match(r.json.error, /gizmo\/scripts\/start --rpc/);
    writeThread({});

    relay.close();
    r = await ask({ body: "Anyone there?" });
    assert.equal(r.status, 503);
    assert.match(r.json.error, /relay is unavailable/);
  } finally {
    server.kill();
    notesRelay.close();
    relay.close();
  }
  console.log("watch voice: all checks passed");
}

main().catch(e => { console.error(e); process.exitCode = 1; })
  .finally(() => fs.rmSync(tmp, { recursive: true, force: true }));
