import assert from "node:assert/strict";
import test from "node:test";
import { registerMailbox } from "../scripts/threads/pi-mail.mjs";

test("busy arrival fires one hook, idle receipt wakes Pi, muted reply stays in history", async t => {
    let poll, busy = true, announced = false, enabled = true, receipt;
    const history = [], events = [], alerts = [], wakes = [], handlers = {}, tools = {};
    const item = {turn: "first", mid: "<first@test>", address: "peer@test", subject: "Answer",
        body: "reply", session: "s.jsonl", original: "<origin@test>"};
    const ctx = {isIdle: () => !busy, hasPendingMessages: () => false,
        sessionManager: {getSessionFile: () => "s.jsonl", getBranch: () => history,
            getHeader: () => ({}), getEntries: () => history},
        ui: {notify: (...args) => alerts.push(args)}};
    t.mock.method(globalThis, "setInterval", cb => { poll = cb; return 1; });
    const pi = {events: {emit: (...args) => events.push(args)},
        registerTool: tool => { tools[tool.name] = tool; },
        on: (name, fn) => { handlers[name] = fn; },
        sendMessage: (msg, options) => {
            history.push({type: "custom_message", ...msg});
            if (options.triggerTurn) wakes.push(msg.details.turn);
        }};
    async function post(op, data) {
        if (op === "notifications") { enabled = data.enabled ?? enabled; return {enabled}; }
        if (op === "arrival") return enabled && !announced ? item : {};
        if (op === "ack-arrival") { announced = true; return {}; }
        if (op === "next") return receipt === item.turn ? {} : {...item, notify: enabled, announced};
        if (op === "received") { receipt = data.turn; return {}; }
        assert.fail("unexpected mail operation " + op);
    }
    registerMailbox(pi, post, false);
    handlers.session_start({}, ctx);
    await poll(); await poll();
    assert.equal(events.length, 1);
    assert.equal(events[0][0], "agora.mail.received");
    assert.equal(alerts.length, 1);
    assert.deepEqual(wakes, []);
    busy = false;
    await poll(); await poll();
    assert.deepEqual(wakes, ["first"]);
    assert.equal(receipt, "first");
    await tools.mail_notifications.execute("test", {enabled: false});
    item.turn = "second";
    await poll();
    assert.equal(receipt, "second");
    assert.deepEqual(wakes, ["first"]);
    assert.equal(events.length, 1);
    assert.equal(history.filter(m => m.customType === "agora.email").length, 2);
});
