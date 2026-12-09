const {test} = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const {graphUpdates} = require("../watch/graph-updates.cjs");

test("a workspace change wakes waiting watches and preserves snapshot clients", async t => {
  let focus = "first", wake, observed;
  const ready = new Promise(resolve => { observed = resolve; });
  const handle = graphUpdates(async () => JSON.stringify({focus}), notify => {
    wake = notify;
    observed();
    return () => { wake = null; };
  }, 60_000);
  const server = http.createServer(handle);
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => { server.closeAllConnections(); server.close(); });
  const url = "http://127.0.0.1:" + server.address().port;
  const first = await fetch(url);
  assert.equal((await first.json()).focus, "first");
  const tag = first.headers.get("etag");
  const headers = {"If-None-Match": tag, Prefer: "wait=20"};
  const waiting = fetch(url, {headers, signal: AbortSignal.timeout(2000)});
  await ready;
  await new Promise(resolve => setImmediate(resolve));
  focus = "second";
  wake();
  const next = await waiting;
  assert.equal(next.status, 200);
  assert.notEqual(next.headers.get("etag"), tag);
  assert.equal((await next.json()).focus, "second");
  assert.equal(wake, null);
  const unchanged = await fetch(url, {headers: {"If-None-Match": next.headers.get("etag")}});
  assert.equal(unchanged.status, 304);
});
