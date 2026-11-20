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
    "participants": [{"name": "codex-1", "provider": "codex", "process": "missing"}]
  }]
}
```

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
it with Pantheon's `pantheon-cmux render-plan`, including for retained
prepared/stopped markets, without launching nodes or requiring a mux frontend.
The maintenance loop owns refresh; a rendering error never prevents node repair.

C12 uses this interface from a background client after native session restore.
Its window-local group/workspace bindings are independent of market state.
Each market occupies one workspace: the native Markdown panel on the left
half, and a two-row agent grid on the right, matching cmux's `layout_plan`.
An agent area contains agent output first/selected, then its node output.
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
