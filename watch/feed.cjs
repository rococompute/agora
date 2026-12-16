// Read-only feed for graph clients. The watch receives settled D3 positions,
// so the physics simulation is shared by every observer of this snapshot.
const path = require("node:path");
const fs = require("node:fs");
const http = require("node:http");
const { promisify } = require("node:util");
const execFile = promisify(require("node:child_process").execFile);
const agora = path.resolve(__dirname, "../agora");
const resources = process.env.C12_GRAPH_RESOURCES || [
  path.resolve(__dirname, "../../c12/Resources/sidebar-graph"),
  "/Applications/c12.app/Contents/Resources/sidebar-graph",
].find(dir => fs.existsSync(path.join(dir, "radial-layout.js")));
if (!resources) throw new Error("Set C12_GRAPH_RESOURCES to C12's sidebar-graph directory");
const d3 = require(path.resolve(resources, "vendor/d3.min.js"));
const radial = require(path.resolve(resources, "radial-layout.js"));
const edgeAvoidance = require(path.resolve(resources, "edge-avoidance.js"));

function graph(catalog, hasPlan = () => false) {
  if (catalog.version !== 1 || !Array.isArray(catalog.runs)) throw new Error("Unsupported Agora catalog");
  const nodes = [], links = [];
  let runningAgents = 0;
  const conditions = new Set(["running", "orphan", "missing", "clean", "crashed"]);
  function add(id, parent, label, rgb, r, marketRole) {
    nodes.push({ id, parent, label, rgb, r, marketRole, marketParent: parent });
    if (parent) links.push({ source: parent, target: id });
  }
  add("agora", null, "Agora", 0x93a1a1, 8);
  for (const run of catalog.runs) {
    if (run.error) throw new Error("Incomplete Agora catalog");
    if (run.kind === "thread") {
      const thread = "thread/" + run.id;
      add(thread, "agora", run.id, 0x93a1a1, 10);
      add(thread + "/plan", thread, "PLAN.md", 0x93a1a1, 10, "plan");
      if (run.hasPendingLandings) add(thread + "/review", thread, "Review landings", 0x268bd2, 10);
      if (run.ci) add(thread + "/ci", thread, "CI", 0xd33682, 12);
      if (run.state.includes("running")) {
        for (const p of run.participants) {
          add(thread + "/agent/" + p.name, thread, p.name, 0xeee8d5, 12, "agent");
          runningAgents++;
        }
      }
      continue;
    }
    const market = "market/" + run.id;
    add(market, "agora", run.id, 0x93a1a1, 10);
    if (hasPlan(run.id)) add(market + "/plan", market, "plan.md", 0x93a1a1, 10, "plan");
    for (const p of run.participants) {
      // Mirrors Resources.alive: an orphan still has a live child process.
      if (!conditions.has(p.process)) throw new Error("Unknown Agora worker condition");
      const alive = p.process === "running" || p.process === "orphan";
      if (alive) runningAgents++;
      if (run.state.includes("finished") && !alive) continue;
      const agent = market + "/agent/" + p.name;
      add(agent, market, p.name, p.remoteHost ? 0xd33682 : alive ? 0xeee8d5 : 0x657b83, 12, "agent");
      const stopped = new Set(p.stoppedBrowsers);
      for (const id of p.browsers || []) {
        if (!stopped.has(id)) add(agent + "/browser/" + id, agent, p.name + " browser", 0x6c71c4, 14);
      }
    }
    if (run.building) add(market + "/build", market, "Build", 0xd33682, 12);
  }
  const clearance = n => n.r + 10 + Math.min(26, n.label.length * 1.4);
  radial(nodes, clearance);
  for (const n of nodes) { n.x = n.targetX; n.y = n.targetY; }
  const sim = d3.forceSimulation(nodes).stop()
    .force("link", d3.forceLink(links).id(n => n.id).strength(0.15)
      .distance(l => Math.hypot(l.source.targetX-l.target.targetX, l.source.targetY-l.target.targetY)))
    .force("charge", d3.forceManyBody().strength(-40))
    .force("collision", d3.forceCollide().radius(clearance))
    .force("edges", edgeAvoidance(d3).links(links))
    .force("x", d3.forceX(n => n.targetX).strength(0.35))
    .force("y", d3.forceY(n => n.targetY).strength(0.35))
    .alphaDecay(0.035);
  sim.tick(160);
  return { version: 1, metrics: { runningAgents }, nodes: nodes.map(({id,parent,label,x,y,rgb}) => ({id,parent,label,x,y,rgb})) };
}

if (require.main === module) {
  // A forced C12 exit skips its normal shutdown. Release the listener so the
  // next C12 instance can serve requests with its own socket credentials.
  const owner = Number(process.env.AGORA_WATCH_PARENT_PID);
  if (owner > 0) setInterval(() => {
    if (process.ppid !== owner) process.exit(0);
  }, 1000).unref();
  const port = Number(process.env.AGORA_WATCH_PORT || 18767);
  // One address, or several separated by commas (the home Wi-Fi address and
  // this Mac's Tailscale address, for a watch away from home).
  const binds = (process.env.AGORA_WATCH_BIND || "127.0.0.1").split(",").map(s => s.trim()).filter(Boolean);
  const cli = process.env.AGORA_WATCH_C12_CLI;
  const key = process.env.AGORA_WATCH_C12_KEY;
  if (cli && !/^[a-f0-9]{64}$/.test(key || "")) throw new Error("Set AGORA_WATCH_C12_KEY to a random 32-byte hex value");
  const route = cli ? "/graph/" + key : "/graph";
  const model = cli && require(path.resolve(resources, "graph.js"));
  if (cli && typeof model !== "function") throw new Error("Point C12_GRAPH_RESOURCES at C12's watch-capable sidebar-graph directory");
  const {windowGraph} = require("./c12-window.cjs");
  async function readWindow() {
    const {stdout} = await execFile(cli, ["--id-format", "both", "rpc", "system.tree", JSON.stringify({scope: "window", include_sidebar_graph: true})],
      {timeout: 5000, maxBuffer: 8 * 1024 * 1024});
    const [window] = JSON.parse(stdout).windows;
    if (!window) throw new Error("No active C12 window");
    return windowGraph(window, model, d3, radial, edgeAvoidance);
  }
  async function snapshot() {
    const [windowModel, {stdout}] = await Promise.all([cli ? readWindow() : null, execFile(agora, ["service", "snapshot", "--json"], {
      cwd: path.dirname(agora), timeout: 8000, maxBuffer: 8 * 1024 * 1024
    })]);
    const catalog = JSON.parse(stdout);
    const feed = graph(catalog, market => fs.existsSync(path.join(catalog.root, "runtime", market, "plan.md")));
    if (windowModel) Object.assign(feed, windowModel);
    return JSON.stringify(feed);
  }
  function observe(changed) {
    // C12 appends focus and workspace events to its rotating local journal.
    // Re-read the selected window; the event's contents never leave the Mac.
    if (!cli) return () => {};
    const dir = process.env.C12_EVENTS_DIR || path.join(require("node:os").homedir(), "Library/Application Support/c11/events");
    try {
      const watcher = fs.watch(dir, (_, name) => { if (!name || name.endsWith(".ndjson")) changed(); });
      watcher.on("error", () => watcher.close());
      return () => watcher.close();
    } catch { return () => {}; }
  }
  const updates = require("./graph-updates.cjs").graphUpdates(snapshot, observe);
  const handler = (req, res) => {
    if (req.method !== "GET" || req.url !== route) { res.writeHead(404).end(); return; }
    updates(req, res);
  };
  binds.forEach((bind, index) => {
    const server = http.createServer(handler);
    const listen = () => server.listen(port, bind);
    server.on("listening", () => console.log("Agora watch feed listening on", bind, port));
    // The first address is required; a later one (Tailscale) may come and go.
    if (index > 0) server.on("error", e => {
      console.error(`Agora watch feed: ${bind}: ${e.message}; retrying in 30s`);
      setTimeout(listen, 30000).unref();
    });
    listen();
  });
}
module.exports = { graph };
