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
