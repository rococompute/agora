// Loaded explicitly in mail-enabled Pi workspaces.
import { existsSync, readFileSync } from "node:fs";
import { basename } from "node:path";

const mail = "agora.email";
const wake = "agora.email.resume";

export default function mailbox(pi) {
    const [endpoint, token] = readFileSync("/etc/kykeon/thread", "utf8").trim().split(/\s+/);
    async function post(op, data = {}) {
        const response = await fetch("http://" + endpoint + "/pi-mail/" + op, {
            method: "POST", headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
            body: JSON.stringify(data), signal: AbortSignal.timeout(15000)
        });
        if (!response.ok) throw Error((await response.json()).error || "Pi mailbox HTTP " + response.status);
        return response.json();
    }

    registerMailbox(pi, post, existsSync("/etc/agora-mail.send"));
}

export function registerMailbox(pi, post, canSend) {
    let timer, polling = false, active, lastError, retryAt = 0, delay = 3000;
    function snapshot(ctx) {
        const sm = ctx.sessionManager;
        return {
            turn: active, session: basename(sm.getSessionFile()),
            snapshot: [sm.getHeader(), ...sm.getEntries()].map(e => JSON.stringify(e)).join("\n") + "\n"
        };
    }

    pi.registerTool({
        name: "mail_notifications", label: "mail.notifications",
        description: "Check or set incoming mail notifications for this agent. Defaults to enabled. Mail is still delivered when muted.",
        parameters: {type: "object", additionalProperties: false, properties: {enabled: {type: "boolean"}}},
        async execute(_id, params) {
            const result = await post("notifications", params);
            return {content: [{type: "text", text: JSON.stringify(result)}], details: result};
        }
    });

    if (canSend) {
        pi.registerTool({
            name: "mail_send", label: "mail.send",
            description: "Send an email from this conversation. Reuse request_id when retrying. To continue an exchange, supply the received Message-ID as in_reply_to.",
            parameters: {type: "object", additionalProperties: false,
                properties: Object.fromEntries(["recipient","subject","body","request_id","in_reply_to"]
                    .map(key => [key,{type:"string"}])), required: ["recipient","subject","body","request_id"]},
            async execute(_id, params, _signal, _update, ctx) {
                const result = await post("send", {...params, ...snapshot(ctx)});
                return {content: [{type: "text", text: JSON.stringify(result)}], details: result};
            }
        });
    }

    // A wake starts inference from the already-journaled conversation. It is
    // never part of the model input, including when a guest resumes mid-turn.
    pi.on("context", e => ({messages: e.messages.filter(m => m.customType !== wake)}));

    function report(error) {
        if (lastError !== String(error)) console.error("Pi mail:", String(error));
        lastError = String(error);
    }
    async function finish(ctx) {
        const branch = ctx.sessionManager.getBranch();
        const index = branch.findIndex(e => e.customType === mail && e.details?.turn === active);
        if (index < 0) return false;
        for (const entry of branch.slice(index + 1)) {
            if (entry.type === "custom_message" && entry.customType !== wake || entry.message?.role === "user") break;
            const msg = entry.message;
            if (msg?.role === "assistant" && msg.stopReason === "stop") {
                const answer = msg.content.filter(p => p.type === "text").map(p => p.text).join("\n");
                if (answer.trim()) {
                    await post("finish", {...snapshot(ctx), answer});
                    active = undefined;
                    return true;
                }
            }
        }
        return false;
    }

    let announcedTurn;
    async function announce(item, ctx) {
        if (announcedTurn !== item.turn) {
            announcedTurn = item.turn;
            const notice = {turn: item.turn, messageId: item.mid, sender: item.address, subject: item.subject};
            pi.events.emit("agora.mail.received", notice);
            ctx.ui.notify("Mail from " + item.address + ": " + item.subject, "info");
        }
        await post("ack-arrival", {turn: item.turn});
    }

    async function poll(ctx) {
        if (polling) return;
        polling = true;
        try {
            const session = basename(ctx.sessionManager.getSessionFile());
            if (!ctx.isIdle() || ctx.hasPendingMessages() || Date.now() < retryAt) {
                const arrival = await post("arrival", {session});
                if (arrival.turn) await announce(arrival, ctx);
                return;
            }
            const item = await post("next", {session});
            if (!item.turn) { active = undefined; return; }
            if (item.notify && !item.announced) await announce(item, ctx);
            if (!ctx.isIdle() || ctx.hasPendingMessages()) return;
            if (active !== item.turn) delay = 3000;
            active = item.turn;
            const sm = ctx.sessionManager;
            if (item.session && item.session !== basename(sm.getSessionFile())) throw Error("Pi mail session changed");
            if (!item.original && await finish(ctx)) return;
            if (!sm.getBranch().some(e => e.customType === mail && e.details?.turn === active)) {
                pi.sendMessage({customType: mail, display: true, details: {turn: active},
                    content: "Email from " + item.address + "\nMessage-ID: " + item.mid + "\nSubject: " + item.subject + "\n\n" + item.body},
                    {triggerTurn: false});
            }
            if (!sm.getBranch().some(e => e.customType === mail && e.details?.turn === active)) return;
            if (item.original) {
                await post("received", snapshot(ctx));
                active = undefined;
                if (item.notify) {
                    pi.sendMessage({customType: wake, display: false, content: "", details: {turn: item.turn}},
                        {triggerTurn: true});
                }
                return;
            }
            await post("checkpoint", snapshot(ctx));
            if (!ctx.isIdle() || ctx.hasPendingMessages()) return;
            // Back off after provider failures; a settled answer is collected
            // immediately, while an unfinished turn can resume on a later poll.
            retryAt = Date.now() + delay;
            delay = Math.min(60000, delay * 2);
            pi.sendMessage({customType: wake, display: false, content: "", details: {turn: active}}, {triggerTurn: true});
            lastError = undefined;
        } catch (e) { report(e); }
        finally { polling = false; }
    }

    pi.on("turn_end", async (_event, ctx) => {
        if (active) await post("checkpoint", snapshot(ctx));
    });
    pi.on("agent_settled", (event, ctx) => {
        const last = ctx.sessionManager.getBranch().at(-1);
        if (active && !event.aborted && last?.message?.stopReason === "stop") retryAt = 0;
    });
    pi.on("session_start", (_event, ctx) => { timer = setInterval(() => poll(ctx), 3000); });
    pi.on("session_shutdown", () => { clearInterval(timer); });
}
