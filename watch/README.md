# Agora on Apple Watch

The app source is `agora_watch.soma`. It uses Soma Mobile's checked graph
declaration. The host feed reads the same Agora registry as C12 and runs D3-force
using C12's radial layout and edge avoidance. The watch draws the resulting
positions. Labels start visible. Double-tap the graph, use the watch's double-tap
hand gesture (supported hardware with watchOS 11+), or tap the tag control.

The Running agents complication counts participant workers across this Agora
registry, including workers placed on remote runners. It uses Agora's process
liveness rule (running supervisor or still-live orphan child). Browsers and
builds have their own nodes. The foreground app polls every 10 seconds. WidgetKit
schedules its own refreshes while the app is closed. An unavailable count is
shown as a dash. Zero means that the feed successfully counted no live workers.

## Simulator

From the directory containing the Agora, Soma, and C12 checkouts:

```sh
node agora/watch/feed.cjs
```

In a second terminal:

```sh
soma/_build/install/default/bin/soma watch agora/watch/agora_watch.soma \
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
soma/_build/install/default/bin/soma watch agora/watch/agora_watch.soma \
  --feed-url "$FEED_URL" --device-project /tmp/AgoraWatch
```

Open the resulting Xcode project, select your signing team for both targets,
and run on the paired watch. A device project contains the endpoint in both
targets so the complication can fetch even when the watch app is closed.
