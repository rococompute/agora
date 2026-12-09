# Agora on Apple Watch

The app source is `Agora.soma`. It uses Soma Mobile's checked graph
declaration. The host feed reads the same Agora registry as C12 and runs D3-force
using C12's radial layout and edge avoidance. The watch draws the resulting
positions as an unlabeled map. Hold the map for half a second to feel a tap
and see it briefly shrink, expand, and settle. Reduce Motion keeps the map still. VoiceOver can read the graph’s node names.

The Running agents complication counts participant workers across this Agora
registry, including workers placed on remote runners. It uses Agora's process
liveness rule (running supervisor or still-live orphan child). Browsers and
builds have their own nodes. The foreground app holds a conditional HTTP request open for graph changes.
C12 journal updates wake the feed, and a three-second reconciliation covers
changes without a journal event. Older snapshot feeds refresh every ten seconds. WidgetKit
schedules its own refreshes while the app is closed. An unavailable count is
shown as a dash. Zero means that the feed successfully counted no live workers.

## Simulator

From the directory containing the Agora, Soma, and C12 checkouts:

```sh
node agora/watch/feed.cjs
```

In a second terminal:

```sh
soma/_build/install/default/bin/soma watch agora/watch/Agora.soma --bundle-id org.soma.agora-watch \
  --feed-url http://localhost:18767/graph --output /tmp/Agora.app
xcrun simctl install <watch-simulator-udid> /tmp/Agora.app
xcrun simctl launch <watch-simulator-udid> org.soma.agora-watch
```

To display the count, add **Running agents** in a circular, inline, or rectangular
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
soma/_build/install/default/bin/soma watch agora/watch/Agora.soma --bundle-id org.soma.agora-watch \
  --feed-url "$FEED_URL" --device-project /tmp/AgoraWatch
```

Open the resulting Xcode project, select your signing team for both targets,
and run on the paired watch. A device project contains the endpoint in both
targets so the complication can fetch even when the watch app is closed.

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
areas, panel titles and focus. The complication still counts Agora workers.

The mirror uses the C12 sidebar model for both nodes and links, including
thread plans and landing reviews, magenta builds and remote compute, and
violet browsers. Without a C12 window, the registry feed shows each thread's
plan, its agent while running, and reviews while landings are pending.

The watch icon uses Phosphor's regular Share Network glyph in Solarized
base2 on a solid base03 background. Soma packages the adjacent
`Agora.watch-icon.png` as the primary icon for both build types.
[Phosphor Icons](https://github.com/phosphor-icons/core) provides the glyph
under the [MIT license](Phosphor-LICENSE).
