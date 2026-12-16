const assert = require("node:assert/strict");
const { graph } = require("../watch/feed.cjs");

const worker = (name, process, extra = {}) => ({ name, process, browsers: [], stoppedBrowsers: [], ...extra });
const snapshot = { version: 1, runs: [
  { id: "solo", state: ["running"], building: true, participants: [
    worker("codex", "running", { remoteHost: "runner", browsers: ["one", "two"], stoppedBrowsers: ["one"] }),
    worker("claude", "crashed"),
  ] },
  { id: "second", state: ["running"], participants: [worker("codex", "orphan")] },
  { id: "done", state: ["finished", "cleaned"], participants: [worker("old", "clean")] },
]};
const feed = graph(snapshot, () => true);
const nodes = new Map(feed.nodes.map(n => [n.id, n]));
assert.equal(feed.metrics.runningAgents, 2);
assert.equal(nodes.size, feed.nodes.length);
for (const node of nodes.values()) {
  assert.ok(Number.isFinite(node.x) && Number.isFinite(node.y));
  assert.ok(!node.parent || nodes.has(node.parent));
}
const agent = "market/solo/agent/codex";
assert.equal(nodes.get(agent).rgb, 0xd33682);
assert.equal(nodes.get(agent + "/browser/two").rgb, 0x6c71c4);
assert.equal(nodes.get(agent + "/browser/two").parent, agent);
assert.ok(!nodes.has(agent + "/browser/one"));
assert.ok(nodes.has("market/solo/build") && nodes.has("market/done/plan"));
assert.ok(!nodes.has("market/done/agent/old"));
assert.equal(graph({version: 1, runs: []}).metrics.runningAgents, 0);
assert.throws(() => graph({version: 1, runs: [{id: "broken", error: "unavailable"}]}));
assert.throws(() => graph({version: 1, runs: [{id: "old", state: [], participants: [{ name: "worker" }]}]}));

const {windowGraph} = require("../watch/c12-window.cjs");
const path = require("node:path");
const sidebar = path.resolve(process.env.C12_GRAPH_RESOURCES || path.join(__dirname, "../../c12/Resources/sidebar-graph"));
const render = window => windowGraph(window, require(path.join(sidebar, "graph.js")),
  require(path.join(sidebar, "vendor/d3.min.js")), require(path.join(sidebar, "radial-layout.js")),
  require(path.join(sidebar, "edge-avoidance.js")));
const identity = {root: "/state", market: "todo", participant: "codex"};
const surface = stream => ({id: stream, type: stream === "browser" ? "browser" : "terminal",
  title: stream, agoraObserver: {...identity, stream}, remoteCompute: true});
const sidebarGraph = {
  selectedId: "ws", theme: {muted:"#657b83", accent:"#268bd2", waiting:"#268bd2"},
  items: [{kind: "group", id: "folder", name: "Agora", members: [{id: "ws", panes: [{
    id: "pane", focused: true, surfaces: ["agent", "node", "browser"].map(surface),
  }]}]}],
};
const {nodes: mirrored, edges} = render({sidebar_graph: sidebarGraph});
assert.deepEqual(edges.map(e => [e.source, e.target]), [["folder","pane"], ["pane","agent"], ["pane","browser"]]);
assert.ok(edges.every(e => Number.isInteger(e.rgb) && e.width > 0));
assert.deepEqual(mirrored.map(n => n.id), ["folder", "pane", "agent", "browser"]);
assert.equal(mirrored.find(n => n.id === "browser").label, "codex browser");
assert.equal(mirrored.find(n => n.id === "browser").rgb, 0xd699b6);
assert.equal(mirrored.find(n => n.id === "agent").rgb, 0xd699b6);
assert.equal(mirrored.find(n => n.id === "pane").rgb, 0x268bd2);

// Focus and a request for attention may share a color but only the latter pulses.
assert.equal(mirrored.find(n => n.id === "pane").waiting, false);
const tabs = sidebarGraph.items[0].members[0].panes[0].surfaces;
tabs.find(s => s.id === "browser").waiting = true;
const waiting = render({sidebar_graph: sidebarGraph}).nodes.filter(n => n.waiting);
assert.deepEqual(waiting.map(n => n.id), ["browser"]);
assert.equal(waiting[0].rgb, 0x268bd2);

const thread = { id: "todo", kind: "thread", state: ["running"], participants: [{name:"codex"}], hasPendingLandings: true };
const threadFeed = graph({...snapshot, runs: [...snapshot.runs, thread]});
assert.equal(threadFeed.metrics.runningAgents, 3);
assert.deepEqual(threadFeed.nodes.filter(n => n.id.startsWith("thread/")).map(n => n.id),
  ["thread/todo", "thread/todo/plan", "thread/todo/review", "thread/todo/agent/codex"]);
assert.deepEqual(["waiting", "running", null].map(ci => graph({version:1, runs:[{...thread, ci}]}).nodes
  .filter(n => n.id === "thread/todo/ci").length), [1, 1, 0]);
const done = graph({version:1, runs:[{...thread, state:["completed"], hasPendingLandings:false}]});
assert.equal(done.metrics.runningAgents, 0);
assert.deepEqual(done.nodes.map(n=>n.id), ["agora","thread/todo","thread/todo/plan"]);

// The thread workspace includes a markdown plan, an optional landing review,
// and an agent. Build observers and ordinary tabs use the same C12 projection.
const threadWorkspace = {id:"thread", title:"Todo thread", panes:[
  {id:"planning", surfaces:[
    {id:"plan", type:"markdown", title:"PLAN.md", filePath:"/state/runtime/todo/PLAN.md"},
    {id:"review", type:"terminal", title:"Review landings"},
  ]},
  {id:"worker", surfaces:[{...surface("agent"), agoraObserver:{...identity, stream:"agent", thread:true}}]},
  {id:"build", surfaces:[{id:"build-tab", type:"terminal", title:"Build", agoraObserver:{...identity, stream:"builds"}}]},
]};
const threadMirror = render({sidebar_graph:{...sidebarGraph, selectedId:null,
  items:[{kind:"workspace", ...threadWorkspace}]}});
assert.deepEqual(threadMirror.nodes.map(n => n.id), ["thread", "planning", "plan", "review", "worker", "build"]);
assert.equal(threadMirror.nodes.find(n => n.id === "build").rgb, 0xe69875);
assert.deepEqual(threadMirror.edges.map(e => [e.source,e.target]),
  [["thread","planning"], ["planning","plan"], ["planning","review"], ["thread","worker"], ["thread","build"]]);

// A thread's CI and a registry's databases are nodes without a pane.
const ciMirror = render({sidebar_graph:{...sidebarGraph, selectedId:null, items:[{kind:"group", id:"agora", name:"Agora",
  databases:[{database:{id:"notes", name:"notes"}}],
  members:[{...threadWorkspace, ci:"running"}, {id:"other", title:"Other", panes:[]}]}]}});
const ci = ciMirror.nodes.find(n => n.id === "thread/ci");
assert.deepEqual([ci.parent, ci.label, ci.rgb], ["thread", "CI", 0xe69875]);
assert.ok(ciMirror.nodes.every(n => Number.isFinite(n.x) && Number.isFinite(n.y)));
