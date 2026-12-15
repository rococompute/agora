# Agora

A local prototype for starting and observing independent **markets**
with **Kykeon coding-agent unikernels** as their participants.

The controller is written in **Soma**. It owns command dispatch, lifecycle,
worker startup and shutdown, provider recovery, request handling, and recognition
of Market's committed completion. Market alone owns market rules, leader
decisions, contributions, checks, consensus, and merging. Agora never invents
approvals or implements a second market.

OCaml is restricted to the current foreign adapters: Irmin, OSH, workspace
transport, inbox HTTP, subprocesses and local VM provisioning. These adapters
are intended to shrink as Soma gains the necessary facilities. The tiny
`agora_host.ml` binding connects them to the Soma controller.

Single-agent [threads](docs/THREADS.md) run an interactive agent in a durable
Kykeon VM with a shared plan and CI-checked landings. Create one with
`./agora thread new --repo DIR --goal FILE --agent codex`, then use
`./agora thread start ID`. C12 opens its plan and writable agent terminal.

A thread can also keep a host directory as its workspace, surviving VM
restarts and teardown, and one per compute host in each registry can be an **orchestrator**,
whose guest runs Agora operations from a fixed list. The
[gizmo](../gizmo) folder is a Pi orchestrator built this way; see
[THREADS.md](docs/THREADS.md#kept-workspaces-and-the-orchestrator).

Agoras on several machines can join one [group](docs/GROUPS.md) around a
single coordinator: `./agora group coordinate` and `./agora group serve` on
one, `./agora group invite` there, and `./agora group join CODE` on each of
the others. A group never has two coordinators: an agora that coordinates
can't join one, and a member can't start coordinating until it leaves.

## Runtime layout

- One native Soma Agora controller, invoked through `./agora`.
- A real native Market coordinator for each participant, using Market's
  standalone integration and authenticated inboxes.
- One persistent Kykeon unikernel per participant by default. With
  `--disposable-agents`, each request boots a fresh VM.
- A versioned **Irmin filesystem store** with a private branch for each
  market/participant. Disposable guests restore and checkpoint their workspaces there.
- An OSH adapter, used only by the operator's `workspace shell`. Upstream's
  actual parser and command AST are vendored, pinned, and attributed in
  [vendor/osh/UPSTREAM.json](vendor/osh/UPSTREAM.json). Nothing an agent
  writes or runs executes on the host.

The control plane and coordinators currently run natively on macOS; Kykeon
agents run under Solo5/HVF. Agora itself is not yet a unikernel application.

## Build

Use sibling `../market`, `../kykeon` and `../soma` checkouts. Build Market's
`main.exe` and Kykeon's `unikernel/dist/agent.hvt` using their own instructions.
Kykeon needs the optional workspace transport described in
`../kykeon/docs/WORKSPACE-PROTOCOL.md`. Fetch its provider payloads and configure
its host authentication broker before starting model workers.

Install opam and an OCaml 5.3 system compiler, then:

```sh
scripts/setup                       # dedicated local opam switch; Irmin 3.11
scripts/build                       # uses ../soma/_build/install/default/bin/soma
./agora init
```

`SOMA=/absolute/path/to/soma scripts/build` selects a different compiler.
If it is an isolated compiler installation, also set its `ROCQLIB` and
`ROCQRUNTIMELIB`. `SOMA_OCAML_SWITCH` is set to Agora's local switch by the build
script; it does not install dependencies into Soma's or Kykeon's switches.
Native output is built in a stable staging directory and published atomically,
so rebuilding does not overwrite the executable mappings of running services
or workers. A service restart is still needed to load updated maintenance code.
Soma APIs are evolving independently. See [docs/VALIDATION.md](docs/VALIDATION.md)
for the compiler baseline used to validate this prototype.

## Start a market

The source must be a local Git repository. Agora clones its committed HEAD;
uncommitted source changes are not included. Use a fresh market id for each
new source snapshot. IDs are lowercase letters, digits and hyphens.

```sh
./agora market create calc \
  --repo ../market/.calc \
  --goal ../market/.calc/GOAL.md \
  --ci 'sh test.sh'
./agora market start calc
./agora status calc
./agora watch calc
./agora market stop calc
./agora market teardown calc
```

`market stop` stops a market and keeps it (`market start` resumes it).
`market teardown` ends it for good: it records `tearing-down` first, so
maintenance (which repairs only running markets) restarts nothing even if
teardown is interrupted (run it again), then stops the workers, coordinators,
services and durable sessions, ends any process whose command line names the
market's runtime directory (a VM or service that lost its supervisor), and
removes the market's registry entry, workspace histories and
`.agora/runtime/ID`. Nothing is archived. C12 closes the market's workspace on
its next refresh. Closing a managed market or thread workspace in C12 also
requests teardown. The sidebar confirmation covers the run’s local repository
and plan. Export any commits you want to keep before confirming. Quitting or
reinstalling C12 preserves the run, as does closing a window.

The default roster is `claude-1`, `claude-2`, `codex-1`, `codex-2`. Override it
with repeated `--participant NAME=PROVIDER` arguments during creation. Supported
providers for persistent participants are `claude`, `codex`, `grok`, `muse`, `pi`, and `gremlin`. In multi-participant markets Gremlin keeps one conversation across assignments for the lifetime of its VM. Pi uses a fresh conversation per assignment.
Use `--disposable-agents` for the older one-guest-per-request worker mode, which
also supports `opencode` and model-free `sh`. Market needs
at least one participant. A single participant is a **monopoly**, responsible
for contributions, self-review, checks and merging until done. For example,
add only `--participant codex-1=codex` when creating a market.
Two/three-node markets are **oligopolies** and require every
validator online. Two-node merges use leader review; three-node merges also
require one independent attestor. Four or more retain Market's BFT quorum
policy. Names have a 32-character limit.

`market start ID --no-agents` starts only coordinators and the workspace
service. It makes no model calls. A new market uses persistent agent VMs and is **completable** by default.
Market's genesis sets `finish=1`, so it finishes once every agent, as leader,
finds no more tasks, and its model workers have no turn budget, since a cap
would strand the goal part way. `market create ... --durable` keeps the market
and its persistent agents running until stopped. It sets
`finish=0`. The existing `--indefinite` spelling also disables completion and
can be combined with `--disposable-agents`. A standing market allows unlimited successful
guest turns and node requests. Provider holds and failure backoff apply to
each affected participant. Completable markets keep the 50-call node budget.
After committed completion, maintenance finalizes the plan, stops market
workers, browsers, coordinator nodes, inbox and workspace service, and
retains the project and its history. C12 shows the final plan in the market
workspace. In disposable-agent mode, a guest turn has a 240-second application timeout. A
failed answer never becomes an automatic approval. Explicit terminal agent
errors stop the worker; an ordinary unsuccessful patch turn can be honestly
skipped. Recognized transient network failures retain the request for the
maintenance service's continuation path below. Invalid replies or submission
errors stop the worker and are logged; a result for a request that expired
while the turn ran is dropped, and the worker waits for the next request.
Inspect `.agora/runtime/ID/logs/` and `participants/NAME/turns/*/console.log`
for errors. A turn keeps only its console log: its rootfs (~200 MB) is
deleted when the VM exits.

## Crash maintenance service

```sh
./agora service start               # background; monitors this AGORA_HOME
./agora service status
./agora service stop                # stops maintenance, leaves markets running
```

Desktop frontends can use `service ensure --json` to get or create the
single service for an `AGORA_HOME`, including under concurrent startup.
`service snapshot --json` reads the versioned retained-market/participant
catalog without starting anything. It contains no workspace capabilities.
`service watch` renders that catalog in a terminal;
`participant watch ID NAME` follows coordinator, worker and recent guest
output across log replacement. Closing these observers leaves the service,
markets and VMs running.
`participant watch ID NAME --agent` shows a read-only chat transcript for disposable Claude and Codex turns.
Messages, tool calls, and results wrap to the pane width. Opening a tab replays the
current turn, and the same tab follows subsequent turns.
For other disposable providers it follows worker and guest output.
`--node` follows only that participant's Market coordinator log.

The C12 fork uses these commands at startup to create its Agora workspace
group and restore one workspace per retained run, matching Market's cmux
plan layout: a native Markdown plan on the left and participant areas on the
right, each with an agent tab followed by its Market node tab. These are
read-only live output attachments, not interactive guest input connections.
Agora maintains `runtime/ID/plan.md` through Market's shared, headless plan
renderer, preserving its `<details>`/`<summary>` disclosure blocks for C12's
native Markdown reader. A view rendering failure does not block crash
maintenance. The desktop integration restores
observers; stopped, prepared and finished markets are not restarted for display.

`service run` runs in the foreground; `service once [ID]` performs one pass.
The Soma service monitors markets marked `running` and repairs individual
crashed native coordinators, workspace/inbox services, and model workers.
A crashed Kykeon VM causes its worker to stop; maintenance replaces the worker
and boots a new VM for its still-open request, restoring the latest Irmin
checkpoint. Healthy peers keep running. Node homes, keys, chain, repositories,
and capabilities are retained.

A bid turn that leaves the files unchanged is Market's "won't bid": the
worker posts `/v1/skip` with the agent's note as the reason and keeps running,
as a native agent would (for example when the task already merged). A leader's
answer turn that fails, such as a turn timeout, is handled like a VM crash: no
answer is sent, maintenance replaces the worker, and the replacement retries the
request while it is open; Market's own timeout moves the market on otherwise.

Clean exits, application-error halts, exhausted workers, intentional market
stops and currently committed market completion are not restarted. Maintenance retries eligible failures indefinitely.
The delay doubles from two seconds to a maximum of 32 seconds per role.
Attempt counts and next retry times persist in `runtime/ID/restarts/`.
Start/stop operations and repairs
share a per-market lifecycle lock; only one maintenance daemon may run per
state directory.

This service recovers processes and VM crashes. It does not detect hangs or
restart the host OS. Agora and Market coordinators remain native processes;
Kykeon guests remain per-turn unikernels. As with all guest restarts, writes
after the latest checkpoint can be lost. Older markets without coordinator
exit receipts are observed while healthy but not automatically relaunched
after an unknown exit; stop/start them to enable recorded supervision.

The daemon is opt-in; `market start` alone does not launch it. Use the same
`AGORA_HOME` and working directory for service and market commands. Stop a
foreground `service run` with Ctrl-C.

### Continue after a terminal network failure

With maintenance running, all six coding-agent profiles can receive a bounded
**Continue** after an explicit network/provider error terminates their turn.
Claude, Codex, Pi and OpenCode use structured terminal events. Grok and Muse
use the final error diagnostic together with an unsuccessful process exit.
Normal completion, idle output, quiet live processes, tool errors and a
provider SDK's own in-progress retries are left alone. Silence is never a
signal to send Continue.

The service recognizes temporary provider HTTP failures and connection/stream
errors. Authentication, billing/quota exhaustion, cancellation, context limits,
explicit nonretryable responses and unknown failures do not receive Continue. A guest's
240-second application timeout is not classified as a provider network error.

Recovery boots a **new invocation** of the same coding-agent profile
for the same still-open Market request. It restores the checkpointed files
and supplies the original request plus recent prior output in the private
`.agora-worker/previous-turn.txt` (capped at 128 KiB). This restores task context;
it does not restore a CLI's native conversation/session database. Pi uses JSON
one-shot mode; OpenCode uses headless `run --format json`. Their Kykeon payloads
must be installed using Kykeon's profile instructions.

The continued agent must write a fresh reply. Draft replies from a failed turn
remain in Irmin history but are removed from the resumed working snapshot.
Transient failures follow the same per-role retry schedule. Temporary rate limiting can retry, while exhausted credits cannot.
Continuation metadata is retained in
`runtime/ID/participants/NAME/continuation.json`, with the original turn logs.

Agora uses `~/.agora` by default. Running `agora init` from an ordinary directory
initializes that shared registry. To create a project registry, use
`agora --project DIR init` in an existing directory. Commands inside that project
discover the closest ancestor containing an initialized `.agora`. Selection order
is `--project DIR`, `AGORA_HOME` (an exact state directory), `AGORA_PROJECT`
(a project directory), nearest initialized project, then the home registry.
With `--project`, relative command arguments resolve inside the selected directory.
An existing checkout registry can be selected directly with
`AGORA_HOME=/absolute/path/to/checkout/.agora`.

### Portable macOS controller

On the build machine, run `scripts/build-portable --profile codex` after building
Agora, Market, Kykeon and the Solo5 tenders. The packager needs Go, Zig and Python
3.11+. The resulting `_build/portable/agora` is a single Apple Silicon executable.
Copy it to a directory on PATH, such as `~/.local/bin`. The first invocation
extracts its runtime into `~/.local/share/agora/runtimes`. Projects share each
installed runtime. Keep those directories while projects still reference them.
`AGORA_RUNTIME_HOME` overrides the runtime installation directory.

The base build includes the model-free shell and its ARM64 and x86_64 guest
images. Repeat `--profile` to include Codex or Claude payloads for both architectures.
The host needs macOS 26 or newer, Python 3, Git and tmux. Model-backed runs
also need a configured Kykeon broker. A new installation stores broker state in
`~/.local/share/agora/broker`; set `KYKEON_BROKER_HOME` to reuse an existing
broker on the same port. Remote compute registration is per registry.

```sh
agora init
agora guest run sh -- -c 'echo hello'
mkdir -p ~/Projects/demo
agora --project ~/Projects/demo init
agora --project ~/Projects/demo status
```

For C12, `C12_AGORA_EXECUTABLE` selects the binary. `AGORA_PROJECT` or
`AGORA_HOME` selects the registry when launching the desktop app.

Different markets have separate chains, coordinator directories, workspace
branches, capabilities, and logically reserved ports. Port reservations are
not OS-level leases: an unrelated process can still take a reserved port before
startup. Market ids and their source snapshots are immutable; a failed partial
creation is retained for inspection, so use a fresh id after correcting it.

Inspect persisted work without booting a guest:

```sh
./agora workspace files calc codex-1
./agora workspace read calc codex-1 README.md
./agora workspace history calc codex-1
```

For a model-free roster, `participant exec ID NAME 'SCRIPT'` boots a real shell
guest. `workspace shell ID NAME 'echo hello > message.txt'` is an operator
tool that edits the workspace with OSH on the host; use it only while that
participant has no active guest/worker.

## Workspace and command contract

Irmin is authoritative at checkpoints: startup fetch and guest exit/timeout.
**Every command an agent runs executes in its Kykeon guest.** The workspace
service only stores files; it has no command operation. A program the guest
lacks (python3, node, ...) gets the shell's "command not found … nothing ran",
and nothing is delegated to the host. Kykeon's source imports neither Irmin
nor OSH.

This is **not a live POSIX mount**. A forced VM termination can lose writes since
the last checkpoint. v1 supports regular files and directories only, with
limits of 4096 entries, 8 MiB per file, 48 MiB total; symlinks and special files
fail explicitly. Every request gets a private Git base for producing a real
patch. Only Market's inbox may validate and submit it. Accepted work remains
in Market's governed repository; workspace history is not acceptance evidence.

`.git` and `.agora-tmp` are reserved host metadata, never accepted in guest
snapshots. A participant lease prevents overlapping guest turns and manual OSH
edits; stop a model worker before editing its workspace directly.

OSH has a deliberately small grammar: whitespace-separated commands,
redirection, parallel `&`, `cd`, and `path`. It is not Bash. Its commands use
macOS `sandbox-exec`, with workspace-only writes, a system read allowlist and
no network; only the operator's `workspace shell` reaches it. The workspace RPC is capability
authenticated on the trusted local VM network and has no transport encryption;
keep it local. State, tokens, payloads, credentials and runtime logs are ignored
by Git. Real provider credentials remain in Kykeon's host broker.

### What a guest can reach

An agent guest reaches exactly two host endpoints, enforced outside the VM by
`solo5-vmnet --allow` (and again by the unikernel's own allow-list):

- **its model route**: Kykeon's broker, with a per-turn token bound to the one
  route its provider needs (`/anthropic` for claude, `/chatgpt` for codex,
  `/grok` for grok, `/meta` for muse). Any other route is refused, and the
  broker removes hosted web search/fetch, remote MCP and live search from every
  request, so the provider fetches nothing from the web for it. The agents'
  own web tools are turned off as well.
- **this participant's Agora endpoint** (the workspace service, with that
  participant's capability). Market's inbox stays on the host behind Agora:
  the worker reads requests and submits answers, so the guest never holds an
  inbox token and can't reach another participant's inbox or the internet.

A durable guest (below) reaches its model route and its own Market inbox
instead, with its own inbox token: no Agora endpoint.

There is no DNS (`--no-dns`), and other guests are unreachable because the
allow-list holds only those two gateway ports. A CI guest has no model route
and no endpoint at all.

New markets share the registry’s CI slots with thread landings. Set `AGORA_CI_SLOTS` to change the concurrency limit (default two).
The optional `--ci` command runs in a Kykeon shell guest, like an agent turn:
the bid's checkout is copied into the guest workspace (`agent.sh sh
--workspace-dir`), nothing comes back, and the guest's exit status is the
verdict (124 after its 180 s timeout). Only the command's output is reported.
The guest has 4 GiB; Market's memory-budget argument is not enforced, so
this CI must not be used to certify memory-size bids.

### Durable agents: diplomats in long-lived VMs

By default, each participant runs as its node's diplomat in a persistent VM.
Both voting markets and standing (`--durable`) markets use these sessions.

- **One VM per participant, for the whole market.** Its agent's CLI runs in
  interactive mode for multi-participant Claude, Codex, Grok and Muse markets.
  Gremlin in a multi-participant market runs its own inbox loop in one conversation.
  For Pi and single-participant markets, a resident inbox
  supervisor waits in the guest and starts a conversation for each claimed
  request. It retries an interrupted assignment while that request is open.
- **The agent works its own inbox** with Kykeon's in-guest `market-inbox`:
  `wait`, `reply`, `checkout` (the repository at the market's head, over
  HTTP), `done` (its changes as a git diff), `skip`. Nothing of the agent runs
  on the host. The inbox server listens on every address so VMs reach it at
  the vmnet gateway; each token sees only its own inbox, and each VM's
  allow-list holds only its model route and that inbox (`agent.sh
  --market-inbox`).
- **Its terminal is a tmux session** on the `agora` tmux server (`tmux -L
  agora ls`), 120x40, named `MARKET-NAME`. `participant watch ID NAME --agent`
  attaches read-only (c12's agent pane), and closing the viewer leaves the
  agent running. A Gremlin pane shows its last captured console while offline and follows the next VM automatically.
- **Its worker keeps the session.** If the VM exits, the worker records the
  screen in `participants/NAME/durable/console.log`, ends, and maintenance
  restarts it, moving that screen to
  `durable-previous.log`. A request the dead VM had taken comes back to the
  new session's first `market-inbox wait`. A VM can also hang without
  exiting (at boot, say), and then its pane looks alive: so the worker
  treats the agent as stuck, and ends the session the same way, when a
  request has waited five minutes in its inbox without being taken, the
  session is older than that, and the agent isn't busy with a request it
  took itself. An idle agent has nothing waiting, so it is never restarted
  for being quiet. Once Market says the market finished, the
  worker gives the agent a minute to see it, then ends the session. `market
  stop` ends every session.

In a one-participant market the durable VM starts a fresh session of the same
provider for each request. The leader drafts a task, the implementer submits
a bid, and the leader reviews its diff. Market checks the proposed merge
through CI. The leader then decides whether the goal needs more tasks. Each
session appears in the participant's existing terminal.

The agent's context lives in its session: a restarted VM starts over, with
the request it had taken still listed by `market-inbox list`. Answer
requests (drafting, picking, attesting) carry no checkout, so a diplomat
judges them from the prompt alone. Indefinite nodes use `--max-llm-calls unlimited`.

Claude's banner names the plan behind the broker's credential when
`KYKEON_CLAUDE_PLAN` (kykeon's `scripts/agent.sh`) is set in the maintenance
service's environment; durable sessions pass it through, and disposable turns
inherit it. Unset, claude shows "API Usage Billing".

## Verification

```sh
opam exec --switch="$PWD" -- dune runtest
SOMA_OCAML_SWITCH="$PWD" soma test --full test/policy.soma
python3 test/runtime.py
python3 test/maintenance.py          # native process crash/recovery
python3 test/maintenance.py --vm     # also kills/restores a real shell VM
python3 test/continuation.py         # six agent protocols, synthetic network failures
python3 test/desktop.py              # concurrent ensure, retained catalog, log following
python3 test/group.py                # three agoras, never two coordinators in a group
python3 test/gizmo.py                # kept workspace + orchestrator lease, real VMs
```

The runtime test uses actual native Market nodes, actual Irmin storage, OSH,
and actual Kykeon/HVF shell guests (including CI in a guest and a refused
`exec`), with **zero model calls**. It writes its
fixtures and report under ignored `.agora/validation-*`, stops its markets in
a `finally` block, and removes the directory when every check passes (a
failure keeps it). It does not certify a completed live model coding market.

`scripts/check` runs the build, adapters and Soma policy checks together;
`scripts/check --runtime` also boots the integration test. The validated
prototype includes process ownership/exit checks and separate kernel-checked
maintenance policy examples. The maintenance integration verifies individual
recovery, orphan cleanup, daemon restart and intentional shutdown. Its optional
VM case uses a test-only provider shim that boots real shell unikernels with
zero model calls. Logs and reports go to `.agora/maintenance-*`, kept only
when a check fails.
The continuation suite also uses actual shell VMs with fixture-only provider
shims. It checks all six terminal-error formats, request/context preservation,
healthy coordinators, successful/idle output, permanent errors and a quiet live
agent. Reports go to `.agora/continuation-*`, kept only when a check fails; it
makes no model calls.

Upstream dependencies: [Market](https://github.com/rococompute/market),
[Kykeon](https://github.com/rococompute/kykeon),
[Irmin](https://github.com/mirage/irmin),
[simple-ocaml-shell](https://github.com/jsthomas/simple-ocaml-shell).

### QA against a running Soma application

A host operator can publish a preview for a prepared market by running
`../soma/builder/scripts/serve-preview IMAGE --endpoint-file "$AGORA_HOME/runtime/$MARKET/browser-preview"`.
Use the market's actual state directory for `AGORA_HOME`. Start the preview
before the QA turn (before participant startup for durable sessions).
Both worker modes read this host-owned file at guest launch. Its sole line is
the app's numeric vmnet address and HTTP port. The agent keeps its usual
market endpoint and credentials. The preview process owns the file and
removes it on shutdown. Finish the QA turns before replacing their preview.

The participant runs `browser` to start Chromium on demand and obtain its CDP
WebSocket URI. Connect a CDP client inside the participant VM to that URI and
open `$BROWSER_PREVIEW_URL` in a page target. Set `KYKEON_VMNET` to an absolute path to
a Solo5 vmnet launcher with `--public-web`, `--tcp-owner`, `--serve-tcp` and `--connect-tcp`; set
`BROWSER_IMAGE` if the installed browser HVT predates TCP forwarding.
The browser can also navigate to public IPv4 HTTP and HTTPS sites. Set
`BROWSER_PUBLIC_WEB=0` in the market launch environment for preview-only QA.
Set `BROWSER_HOST_ACCESS=viewer` or `BROWSER_HOST_ACCESS=devtools` in the
market launch environment to request local access even without a project
preview. `agent` explicitly selects agent-only access. In
`agora service snapshot --json`, each market participant’s `browserAccess`
maps active browser IDs to their mode and loopback URLs. Host-side CDP
allows full control of that session.

The preview runner also needs the Solo5 switch's bin directory on PATH.

For a 12-image run, give the market workers, preview runner, accepted app
and CI the same `SOLO5_VMNET_POOL_DIR` and `SOLO5_VMNET_POOL_SIZE=12`.
The macOS launcher queues guests when all shared-mode slots are leased.
This count covers VMs using that pool and mode. A four-agent, four-browser
run with an accepted app and one candidate occupies ten slots.

### A shared host disk budget

[Bounded host storage](docs/HOST-STORAGE.md) covers registry data, console logs,
boot images and runner caches on macOS, Asahi Linux and Windows/WSL.

### A shared guest-memory budget on a compute Mac

Run these commands from the Agora checkout as the macOS account that runs
your markets. The first setup needs a configured sibling `solo5-mac/solo5`
build tree. Stop existing HVT guests and pause new launches for that first
setup. The installer builds the signed tender and uses sudo to create a
private directory for this account. The budget persists across reboots and
market/service restarts.

```sh
scripts/guest-memory set 16384   # 16 GiB for all managed HVT guests combined
scripts/guest-memory status     # live guests, reserved MiB, limit MiB
scripts/guest-memory off        # remove the ceiling, keep tracking guests
```

All markets on this Mac share the pool. Kykeon agents (including mini),
browser guests, CI builds, and Soma previews launched through the project
scripts use the tender in `/Library/Application Support/Solo5Compute`.
Direct HVT launches must also use that tender or another budget-aware build.
Legacy binaries and custom launchers can bypass this application-level cap.
Keep the pool directory and ledger in place while guests are running.
An over-budget launch exits with status 75 before allocating guest RAM.
A resize below current reservations is also refused. Normal termination and
crashes both free the guest's reservation. The vmnet image-count ceiling
continues to apply independently.

Set role sizes in the environment that starts Agora maintenance/workers,
and in the operator's environment for standalone preview/build launches.
Restart maintenance to pick up environment changes. New guests pick up new
sizes. The defaults are 4096 MiB for coding agents, shell/CI builders, and
browsers, and 32 MiB for Soma app boots and previews. The settings are
`KYKEON_AGENT_MEMORY_MIB`, `KYKEON_BUILD_MEMORY_MIB` (shell guests, defaulting
to the agent size), `BROWSER_MEMORY_MIB`, and `SOMA_APP_MEMORY_MIB`.
If four agents each reserve 4096 MiB, a 16 GiB pool has no room for QA or
CI. Size agents and simultaneous browser/build jobs together, and test your
chosen guest sizes with your providers and toolchain.

The ceiling measures configured guest RAM after HVT alignment. Leave host
headroom for macOS, tender overhead, Agora/Market processes and any
Simulator or Apple VM jobs. Those allocations and host CPU usage are outside
this budget.

### Pooled Solo5 compute

An Agora registry can use additional trusted, Tailscale SSH-accessible runners.
Configure a bounded Solo5 tender on each host (including the coordinator).
Install an identical copy of `scripts/compute-hvt` on each runner, executable
by the compute account, with Python 3.8+ and write access to the tender's
directory for private temporary guest files. Set a host budget using that
tender's `--memory-budget=MiB` option. Check it with `--memory-budget`.
Place `compute.json` in the coordinator's Agora state directory, for example:

```json
{
  "local": "/opt/agora/bin/solo5-hvt",
  "runners": [
    {
      "ssh": "compute@runner.example",
      "receiver": "/opt/agora/bin/compute-hvt",
      "tender": "/opt/agora/bin/solo5-hvt"
    }
  ]
}
```

Run `agora compute hosts` for a JSON array of registered host IDs and architectures.
Use `--host ID` with `agora thread new` or `agora market create` to try that host first for each guest
launch, including after restarts. Gizmo accepts the same commands. The default is
`auto`. Use `local` for the coordinator. Each remote runner can set an `id`
and `architecture` (for example `asahi` and `aarch64`), and defaults to its
`ssh` destination as its ID. An optional `ssh_port` selects OpenSSH with
batch authentication and strict host-key checking for a forwarded runner.
If the preferred host is busy, unreachable or incompatible, placement tries
the remaining hosts in automatic order. If none can accept the guest,
the selector waits and retries.

New Agora workers and CI use the pool automatically. For a standalone
Soma build or preview, export `AGORA_HOME` and point `AGORA_COMPUTE_HVT`
at the coordinator's `scripts/compute-hvt`. Custom launchers must pass
these variables through to Kykeon. Hosts are explicitly enrolled because a
runner receives the guest image, its private root archive, and its scoped
runtime credentials.

Each upgraded runner keeps verified kernels and immutable boot disk prefixes
in `image-cache/` beside its tender. It can also import matching bytes from
preinstalled `images/*.tar` and `images/*.hvt` in that directory. The
coordinator sends missing content on demand and sends the private workspace,
configuration and credentials for each launch. A different image digest gets
a separate cache entry. Older receivers still receive the full image.

The selector tries local capacity first and then the registered runners.
A guest must fit on one host and match its architecture and ELF page
alignment. Unsupported host devices and writable disks stay local. Each
tender enforces its own limit at launch. On remote placement, the selector
stages a private image and read-only input disks over SSH. It carries the
console and the coordinator's existing filtered network attachment over
the same connection. Market, C12 observers, browser frame decoding, and
the macOS vmnet network policy stay on the coordinator. A runner disconnect
ends the guest; already running guests are never migrated. If no eligible
host has capacity, placement waits. Active VMs consume their reservations
even when they are idle.

The [Soma Apple Watch app](watch/README.md) displays the Agora graph and offers
a watch-face complication showing the total number of live participant workers.
