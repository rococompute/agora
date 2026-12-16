# Local desktop interface (version 1)

`agora service ensure --json` acquires the maintenance singleton for
`AGORA_HOME`. Concurrent callers serialize startup and return `created` once;
later calls return `existing`. It waits for the daemon's lifecycle lock before
returning. Foreground and background services are both recognized. It does not
prepare or start a market merely to show it.

`agora service snapshot --json` reads the catalog without starting a service.
Both commands return one JSON object on stdout:

```json
{
  "version": 1,
  "root": "/absolute/canonical/state-directory",
  "disposition": "existing",
  "service": {"running": true},
  "runs": [{
    "id": "calc",
    "state": ["stopped"],
    "participants": [{"name": "codex-1", "provider": "codex", "process": "missing", "browsers": [], "stoppedBrowsers": []}]
  }]
}
```

A run with CI configured or retained build logs reports `hasBuilds: true`.
Its market observer runs `agora market watch-builds MARKET` to follow the 32 most recently updated
local and remote build logs. Each invocation owns a separate text file under
`runtime/MARKET/verification/` named `market-build.ID` or `market-ci.ID`.
The run reports `building: true` while any runner holds an exclusive POSIX
record lock from byte zero through EOF on its log. A runner holds the lock
through completion. A process exit also releases it. Desktops show the
Builds panel only while the run is building.
Runners write their host, output and result there on the coordinator so a
desktop can follow builds after the VM exits or the desktop reconnects.

A thread run's `ci` is `"waiting"` while a landing waits for a shared CI
slot, `"running"` while its check runs, and `null` otherwise. The thread's
supervisor writes the phase to `runtime/THREAD/ci.lease` and holds the same
kind of lock on it, so a supervisor that dies reports no CI. Its output comes
with the landing, not as a log to follow, so desktops show it without a panel.

A participant’s optional `remoteHost` names its enrolled runner while its coordinator-local placement lease is held. Local, waiting, and ended agents omit a remote host.

Each participant's `browsers` array lists retained browser session IDs.
The optional `browserAccess` object maps live browser IDs to their host access
mode and `viewerURL`. DevTools sessions also include a `devtoolsURL` for CDP
discovery on the allocator’s loopback interface. Entries expire with the session.

The optional `stoppedBrowsers` array lists the subset whose launcher stopped, whose startup failed, or whose viewer closed.
Kykeon holds a per-session file lock while the viewer is alive, so Agora can
also detect an abrupt exit. A desktop closes those viewers on refresh. Keeping their IDs and logs
allows the desktop to reconcile restored tabs after a relaunch.

Snapshot reads use disposition `snapshot`. The catalog contains roster and
process facts, not capabilities, prompts, keys or source contents. Consumers
must validate the version, canonical registry identity and IDs before binding
UI state. A retained run with unreadable configuration includes an `error`
and an empty participant list rather than inventing a roster.

`agora service watch` renders service/run status in a terminal.
`agora participant watch ID NAME` follows the participant's coordinator,
worker, and latest guest output. Each viewer holds its own bounded cursor and
reattaches when log files change; closing it has no market-lifecycle effect.
These are read-only observers, not guest terminal input connections.
The optional `--agent` stream omits coordinator logs; `--node` includes only
the coordinator log. Both preserve independent bounded cursors and replacement
handling. Legacy invocations continue to show the combined output.

`runtime/ID/plan.md` is the market's live Markdown plan. Agora refreshes
it with Market's `market-cmux render-plan`, including for retained
prepared/stopped markets, without launching nodes or requiring a mux frontend.
The maintenance loop owns refresh; a rendering error never prevents node repair.

C12 uses this interface from a background client after native session restore.
Its window-local group/workspace bindings are independent of market state.
Each market occupies one workspace: the native Markdown panel on the left
half, and a two-row agent grid on the right, matching cmux's `layout_plan`.
An agent area contains agent output first/selected, then its node output.
When a participant opens its assigned QA browser, its catalog entry gains a
32-character lowercase hexadecimal ID in `browsers`. C12 adds a browser panel
beside that participant's terminal in the market workspace. Select
**PARTICIPANT / Browser ID** to watch the foreground Chromium page. The
participant keeps control of navigation and input.

Kykeon publishes a host-owned `ID.html` alongside `ID.log` under
`runtime/MARKET/participants/PARTICIPANT/browsers/`. The HTML displays a
session-specific loopback MJPEG feed. The guest captures a JPEG, waits
350 ms, then samples again. Capture and transport time also count toward
the frame interval. The relay keeps the latest frame in memory and ends
with the browser session. C12 opens the telemetry terminal for older
sessions that have only a log. Each new browser session gets its own ID.

Native observer descriptors reconnect restored panels; no saved shell command
is used to launch a coding agent or recreate a market.

Verification: `python3 test/desktop.py` passed 13 model-free checks, including
six simultaneous ensure callers, identity reuse, capability omission, retained
rosters, Markdown plan creation with disclosure blocks, separated agent/node streams,
log following/replacement, observer closure and stopped-service reads.
Report: `.agora/desktop-1795217795090783000/report.json`.
The normal build/check passes 47 adapter assertions and 44 kernel policy
examples. C12's contract/build and display-dependent validation are recorded
in its `docs/agora-validation.md`.
