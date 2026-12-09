// One shared refresh for all connected watches. A graph revision remains valid
// across reconnects and host restarts because it identifies the response bytes.
const {createHash} = require("node:crypto");

function graphUpdates(load, observe, reconcileMs = 3000) {
  let latest, active, stop, timer, debounce, dirty = false;
  const pending = new Map();

  function finish(res, state, code) {
    clearTimeout(pending.get(res)?.timeout);
    pending.delete(res);
    if (!res.destroyed) {
      const headers = {"Cache-Control": "no-store", "X-Soma-Graph-Wait": "20"};
      if (state) headers.ETag = state.tag;
      if (code === 200) headers["Content-Type"] = "application/json";
      res.writeHead(code, headers).end(code === 200 ? state.body : undefined);
    }
    if (!pending.size && stop) {
      stop();
      stop = undefined;
      clearInterval(timer);
      clearTimeout(debounce);
      debounce = undefined;
    }
  }
  function refresh() {
    if (active) { dirty = true; return; }
    active = true;
    load().then(body => {
      const tag = '"' + createHash("sha256").update(body).digest("hex") + '"';
      latest = {tag, body};
      for (const [res, item] of pending) {
        if (item.tag !== tag) finish(res, latest, 200);
        else if (!item.wait || item.expired) finish(res, latest, 304);
      }
    }).catch(() => {
      latest = undefined;
      for (const res of pending.keys()) finish(res, null, 503);
    }).finally(() => {
      active = false;
      if (dirty && pending.size) { dirty = false; refresh(); }
      else dirty = false;
    });
  }
  function changed() {
    if (debounce) return;
    debounce = setTimeout(() => { debounce = undefined; refresh(); }, 40);
  }
  return function handle(req, res) {
    const wait = req.headers.prefer === "wait=20";
    const item = {tag: req.headers["if-none-match"], wait};
    pending.set(res, item);
    res.once("close", () => { if (pending.has(res)) finish(res, null, 503); });
    if (wait && !stop) {
      stop = observe(changed);
      timer = setInterval(changed, reconcileMs);
    }
    if (wait) item.timeout = setTimeout(() => {
      item.expired = true;
      refresh();
    }, 20_000);
    refresh();
  };
}
module.exports = {graphUpdates};
