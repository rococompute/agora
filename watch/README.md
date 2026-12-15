# Agora on Apple Watch

The app source is `Agora.soma`. It uses Soma Mobile's checked graph
declaration. The host feed reads the same Agora registry as C12 and runs D3-force
using C12's radial layout and edge avoidance. The watch draws the resulting
positions as an unlabeled map. Tap the map to talk to Gizmo: a haptic and a red
Listening badge show that it is recording, and a second tap sends it (so do
the 60-second limit and leaving the app). Gizmo's answer plays and stays on screen until you tap
it (see [Talk to Gizmo](#talk-to-gizmo)). VoiceOver can read the graph’s node
names, and its Talk action starts and sends a recording.

The Agora complication shows the app logo in circular, inline, and rectangular
watch-face slots. Tinted slots use the transparent Share Network glyph. Inline
slots pair a small glyph with the name Agora so the face can display its
supported content. The logo is bundled with the widget and works offline.

The foreground app holds a conditional HTTP request open for graph changes.
C12 journal updates wake the feed, and a three-second reconciliation covers
changes without a journal event. Older snapshot feeds refresh every ten seconds.

## Simulator

From the directory containing the Agora, Soma, and C12 checkouts:

```sh
node agora/watch/feed.cjs
```

In a second terminal, run the voice endpoint on loopback, which the simulator
reaches:

```sh
AGORA_VOICE_BIND=127.0.0.1 node agora/watch/voice.cjs
```

In a third, build with `build.sh`. It passes the endpoint's URL, certificate pin
and key to `soma watch`:

```sh
AGORA_VOICE_BIND=127.0.0.1 agora/watch/build.sh http://localhost:18767/graph --output /tmp/Agora.app
xcrun simctl install <watch-simulator-udid> /tmp/Agora.app
xcrun simctl launch <watch-simulator-udid> org.soma.agora-watch
```

To display the logo, add **Agora** in a circular, inline, or rectangular
slot in the watch face editor. The feed uses Node.js and C12's bundled D3 assets.
Set `C12_GRAPH_RESOURCES` for a different sidebar-graph directory and
`AGORA_HOME` for a different registry. The feed listens on loopback by default
and only serves `GET /graph`.

## Physical watch

Use a feed URL the watch can resolve and reach. On a trusted Wi-Fi network,
set `AGORA_WATCH_BIND` to the Agora host's LAN IP when starting the feed.
Use that same IP in `FEED_URL`, for example `http://192.168.1.20:18767/graph`.
This avoids relying on the watch resolving a Bonjour name. If DHCP changes
the address, update the listener and rebuild the app with the new URL.
This opt-in makes the read-only graph available to clients that can reach that
interface. For a private HTTPS proxy, keep the feed on loopback. A tailnet host
can serve it at a dedicated unused HTTPS port, subject to its tailnet policy:

```sh
tailscale serve --https=18768 http://127.0.0.1:18767
```

Append `/graph` to the printed HTTPS URL. A watch on Wi-Fi with a gateway routing
to the tailnet, or a LAN HTTPS proxy with a WireGuard route, can reach the feed
without enrolling the watch itself. A paired iPhone's VPN is not a guaranteed
route for watch requests. For a device project:

```sh
AGORA_VOICE_BIND=192.168.1.20 agora/watch/build.sh "$FEED_URL" --device-project /tmp/AgoraWatch
```

Open the resulting Xcode project, select your signing team for both targets,
and run on the paired watch. The app target contains the feed endpoint. The
voice URL, pin and key go only into the app target. The project holds the key,
so keep it private, and rebuild after the endpoint gets a new address or key.

## Mirror the active C12 window

To show the laptop sidebar hierarchy on the watch, run a feed with
`AGORA_WATCH_C12_CLI` pointing to the C12 app's bundled CLI.
Set `C12_GRAPH_RESOURCES` to its watch-capable sidebar-graph directory.
Set `AGORA_WATCH_C12_KEY` to 64 random hexadecimal characters
(`openssl rand -hex 32`) and build the watch app with a feed URL ending in
`/graph/<key>`. Use the same key when restarting the feed. The URL grants
read access to workspace and tab labels. Use HTTPS outside a trusted LAN.

To restart the mirror automatically with C12, configure an executable launcher
that exports the feed settings above and uses `exec` to run Node with
`watch/feed.cjs`. Store the key in a private launcher or configuration file.
Set the launcher path once on the Mac:

```sh
defaults write com.stage11.c11.c12 agoraWatchFeedLauncher -string "/absolute/path/to/launcher"
```

C12 starts the launcher after session restoration and retries on its ten-second
Agora refresh if the feed exits. Remove the preference to disable automatic
launch on subsequent starts.

The feed reads the active window on demand and fits its graph to the watch.
The desktop's camera and manual node drags are local to that window.
Current C12 builds supply their sidebar model, including observer pairing,
theme and focus. Older builds supply the workspace tree with its groups,
areas, panel titles and focus.

The mirror uses the C12 sidebar model for both nodes and links, including
thread plans and landing reviews, magenta builds and remote compute, and
violet browsers. Without a C12 window, the registry feed shows each thread's
plan, its agent while running, and reviews while landings are pending.

## Talk to Gizmo

`watch/voice.cjs` is the Mac side of push-to-talk. It turns a recording into
a Gizmo prompt and answers with Gizmo's reply as text and speech. Speech stays
on the Mac: SpeechTranscriber (macOS 26) transcribes on device, and `say`
reads the reply. Gizmo must be running in RPC mode. The server connects to its
relay (`runtime/gizmo/gizmo-rpc.sock`), sends one Pi prompt, and speaks the
last assistant message once Pi settles. Narration between tool calls is not
spoken. The prompt is the transcript after a 🎙 mark. Gizmo's
`INSTRUCTIONS.md` tells it that such a message was spoken and that its answer
should be a few plain spoken sentences. The chat shows only what was said.

It answers on the home network, and optionally on your tailnet (below). It
binds one private IPv4 address and refuses clients outside that address's
subnet. Don't publish it with
`tailscale serve` or `funnel`, or forward its port. TLS uses a self-signed
P-256 certificate for that address. The watch app pins its public key, so no
certificate is installed on the watch. Every request also needs the bearer
key.

```sh
AGORA_VOICE_BIND=192.168.1.20 node agora/watch/voice.cjs --info      # URL, pin, key file
AGORA_VOICE_BIND=192.168.1.20 node agora/watch/voice.cjs             # serve in this terminal
AGORA_VOICE_BIND=192.168.1.20 node agora/watch/voice.cjs --install   # or keep it running
node agora/watch/voice.cjs --uninstall
```

`--install` writes and loads a per-user LaunchAgent
(`~/Library/LaunchAgents/org.rococompute.agora-voice.plist`) that starts the
endpoint at login with the current settings and restarts it if it exits, for
example while Wi-Fi is not up yet. It logs to
`~/Library/Logs/org.rococompute.agora-voice.log`. The plist names the key file
rather than holding the key, so `--install` refuses `AGORA_VOICE_KEY`. The
watch app is built for one address, port, certificate and key. `build.sh`
reads them from the same settings, so build and serve with the same
`AGORA_VOICE_*` variables.

The first run creates `~/Library/Application Support/agora/voice/` (override
with `AGORA_VOICE_DIR`) with the key (`key`, mode 0600), the certificate
(`tls/`) and the compiled transcriber (`bin/`). `--info` prints what the watch
build needs: the URL and the `sha256/` SPKI pin. A different bind address gets
a new certificate and pin, so reserve the Mac's address on the router.
`AGORA_VOICE_KEY` replaces the key file, `AGORA_VOICE_PORT` defaults to 18770,
`AGORA_VOICE_TIMEOUT` (seconds, default 300) bounds the wait for Gizmo, and
`AGORA_VOICE_SAY_VOICE` picks a `say -v` voice.

### Away from home, through the iPhone's Tailscale

Set `AGORA_VOICE_TAILNET` to the Mac's Tailscale address (`tailscale ip -4`)
to also serve on the tailnet. A watch off the home Wi-Fi sends its traffic
through the paired iPhone, so with Tailscale connected on the iPhone it can
reach the Mac there. The tailnet listener uses the same certificate, key and
turn lock, and answers only devices that `tailscale whois` says belong to the
Mac's own Tailscale user; a device shared into the tailnet gets 403. If
Tailscale isn't up yet it retries every 30 seconds without affecting the home
listener. `--install` records the Tailscale CLI's path
(`AGORA_VOICE_TAILSCALE`) for launchd.

```sh
AGORA_VOICE_BIND=192.168.1.20 AGORA_VOICE_TAILNET=100.97.110.81 node agora/watch/voice.cjs --install
```

The feed must listen there too: give it both addresses,
`AGORA_WATCH_BIND=192.168.1.20,100.97.110.81` (for C12's mirror, in the
launcher script that `agoraWatchFeedLauncher` names). Build the app with the
same `AGORA_VOICE_TAILNET`: `build.sh` then adds the tailnet feed and voice
URLs as fallbacks. The app keeps using the home addresses while they answer.
When they don't, it checks each address's health (a few seconds each) before
sending a recording, and keeps using whichever answered.

- `POST /voice` with `Authorization: Bearer KEY` and a recording
  (`audio/mp4`, `audio/aac`, `audio/wav` or `audio/x-caf`) or `text/plain`.
  The reply is `{"heard", "reply", "audio": {"type": "audio/mp4", "data":
  BASE64}}`. Add `?speak=0` to skip the audio when the watch speaks it
  itself.
- `GET /voice/health` returns `{"gizmo": STATE, "rpc": BOOL}`.

To route additional clients, put a JSON array in `$AGORA_VOICE_DIR/clients.json` (owner-readable only) and restart the gateway. Each entry has a unique `id`, a unique 64-character lowercase hex `key`, and the destination Pi `thread`. Provision each watch with its own bearer key. The existing key reaches Gizmo by default. Set an entry with `id: "default"` and a `thread` (omit `key`) to change its destination. Clients cannot override their route in a request.

Send `Idempotency-Key: TURN_ID` on POST (1–96 ASCII letters, digits, underscores or hyphens). An identical retry by that client returns its saved response. Reuse with a different payload or an outstanding turn returns HTTP 409. Receipts live in the private `turns/` directory across gateway restarts. If the gateway exits after dispatch and before storing a result, the receipt stays pending to prevent duplicate prompts; the target chat retains the conversation. Keep this directory together with the gateway configuration.

Named-target health includes `thread`, `state`, and `rpc`. Voice errors include an `error` message. Errors while processing a recording include `stage` (`transcription` or `agent`). An agent failure after transcription includes `heard`. If synthesis fails, the gateway returns the text reply with an `audioError`. A stopped target returns HTTP 503 with its name. `?speak=0` returns both text fields and skips synthesis.

`node test/watch-voice.cjs` checks TLS pinning, keys, transcription, speech
and every error path against a stand-in relay.

The watch icon uses Phosphor's regular Share Network glyph in Solarized
base2 on a solid base03 background. Soma packages the adjacent
`Agora.watch-icon.png` as the primary icon for both build types.
[Phosphor Icons](https://github.com/phosphor-icons/core) provides the glyph
under the [MIT license](Phosphor-LICENSE).
