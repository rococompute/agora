import {readFileSync} from "node:fs";

export default function sonicPi(pi) {
    const [endpoint, token] = readFileSync("/etc/kykeon/thread", "utf8").trim().split(/\s+/);
    pi.registerTool({
        name: "sonic_pi", label: "Sonic Pi",
        description: "DJ on your two Sonic Pi decks. List track filenames, preload a track, play on deck a or b, change gain, crossfade toward the selected deck, or stop that deck. Start is a fraction of track duration. Beats and bpm set the fade duration. Play the incoming deck at gain 0 before crossfading. A timeout leaves playback state unknown.",
        parameters: {type: "object", additionalProperties: false, required: ["action"], properties: {
            action: {type: "string", enum: ["list", "preload", "play", "gain", "crossfade", "stop"]},
            deck: {type: "string", enum: ["a", "b"]}, track: {type: "string"},
            gain: {type: "number", minimum: 0, maximum: 1},
            start: {type: "number", minimum: 0, maximum: 0.999999},
            rate: {type: "number", minimum: 0.125, maximum: 4},
            beats: {type: "number", minimum: 0, maximum: 256},
            bpm: {type: "number", minimum: 20, maximum: 400}
        }},
        async execute(_id, params) {
            const response = await fetch("http://" + endpoint + "/sonic-pi", {
                method: "POST", headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
                body: JSON.stringify(params), signal: AbortSignal.timeout(120000)
            });
            const result = await response.json();
            if (!response.ok) throw Error(result.error || "Sonic Pi request failed");
            return {content: [{type: "text", text: JSON.stringify(result)}], details: result};
        }
    });
}
