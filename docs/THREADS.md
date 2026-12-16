# Threads: one durable agent, a plan file, no Market

Status: implemented. Create a thread with `agora thread new`, then run
`agora thread start ID` with the returned ID. New threads default to self-merge, including Gremlins. Use `--self-merge off` to require operator review, or set `AGORA_SELF_MERGE=off` in the creating process to make review its default. An explicit thread flag takes precedence. Delegated coding workers follow the merge policy in their delegation grant.
Operator plan edits default to on. Use `agora thread attach ID` for the
writable terminal, `agora thread watch ID` for read-only access, and
`agora thread panel ID` for plan progress and landing review. C12 opens the live PLAN.md file in its native Markdown viewer alongside the writable terminal. Pending landings have a separate review tab. Ctrl-] detaches a terminal.

A **Gremlin thread** runs the Gremlin coding agent (`--agent gremlin`). On the host or in Gizmo, create one with the normal repository and goal options:

```sh
id=$(agora thread new --agent gremlin --repo ./project --goal goal.md)
agora thread start "$id"
```

`agora gremlin new` remains a shorthand for the same command. Older configs using `mini-soma-agent` are accepted. The generated ID starts with `gremlin-`; `--id` supplies your own. The launcher uses the ARM64 image built by `./build image` in the sibling `gremlin` checkout.

New standard Gremlin threads have on-demand browser access. Pass `--no-browser` to disable it or `--browser-host ID` to prefer a browser host. Gremlin market participants also receive the on-demand browser by default. Starting the market with `BROWSER_HOST_ACCESS=off` disables its browser launch options. Chromium starts when the guest requests it with `browser`.

Use `--untrusted-provider` for a gremlin with fixed file tools. Repeat `--disclose PATH` for each tracked UTF-8 file the provider may see. The goal and explicitly disclosed files form the guest workspace. Choose `--gremlin-provider chatgpt|deepseek` at creation. Inspect the final diff with `agora thread pending ID`, then accept it with `agora thread merge ID N` or reject it. Gremlin console logs are limited to 8 MiB each and added Git objects have a 32 MiB reservation budget per thread.

Build Agora and Kykeon's guest image before starting a thread. The host
requires Python 3.10+, tmux, Git, Go and Zig. As with market CI, the
agent VM and CI VM must be able to run concurrently. For a model-free
exercise, run `python3 test/threads.py` from the Agora checkout.

The seed is the source repository's committed HEAD. A thread owns a bare Git
repository at `runtime/ID/repo`; inspect it with `git -C runtime/ID/repo log main`.
The checkout protocol carries regular files and their executable bits. The
root names PLAN.md, GOAL.md and INSTRUCTIONS.md belong to the thread.
A restart restores the last viable pending stack or main together with the
canonical plan. Unsubmitted edits live in the current VM.

The inbox uses Bearer authentication. Checkout and landing JSON encode file
contents as base64. A landing carries its base commit and the changed paths
(additions, replacements and deletions), title and note. The host constructs
the Git commit and review diff. Use `land --status N` for the result or
rejection reason. A refresh rebases local edits and reports conflicting files.
Each thread runs its own supervisor and private tmux socket. Only the local
terminal relay accepts operator keystrokes.

A **thread** is one long-running agent working toward a goal in a durable
Kykeon VM, the way an Amp thread works: you give it a goal, it plans, works,
and lands changes, and you can talk to it while it runs. There is no
Market in the loop: no coordinator nodes, chain, tasks, bids, attestations
or votes. In place of an agent's built-in TODO tools it keeps a **plan
file**, and in place of a Market merge it **lands** its work through a host
command that runs CI and obeys a **self-merge toggle**.

## Thread status and timing

Both the host and Gizmo can run `agora status ID` to inspect a retained thread.
It returns JSON with the goal, plan, state, completion summary, landings,
preferred host, observed remote host and browser settings. `elapsedSeconds`
measures wall time from the latest start request through stop or completion,
including provisioning. For a running thread it measures through the current
time. `totalRunSeconds` sums recorded runs and excludes stopped intervals.
Older retained threads can have estimated or missing timings. `timingBasis`
identifies the source. Teardown removes the runtime and its timing records.

## Why not a monopoly market

A one-participant market is the closest thing today, but it is still a
market:

- The agent plays every role in turn. As leader it drafts a task, as
  implementer it bids a patch, as leader again it reviews its own diff, and
  Market merges after CI.
- Each request starts a fresh session (`prompts/monopoly.md`), so nothing
  carries from one step to the next except the repository.
- The operator only watches: `participant watch ID NAME --agent` attaches
  read-only.

A thread keeps the parts that work (the durable VM, tmux session,
maintenance restarts, workspace service, CI guest, C12 layout) and drops the
ceremony.

## What a thread is

- **One durable VM**, as in `lib/durable.ml`: the agent's interactive CLI
  in a tmux session on the `agora` server, restarted by maintenance if the
  VM dies. Its allow-list holds only its model route and one host endpoint,
  the thread inbox below. Every command it runs executes in the guest.
- **A goal** (`--goal FILE`) and a repository (`--repo DIR`), as for a
  market.
- **Instructions** from a new `prompts/thread.md`, written into the
  workspace as `INSTRUCTIONS.md`: work toward the goal, keep the plan
  current, land work in small checked steps, and say when the goal is done.
- **A plan file**, `PLAN.md`, kept with the `plan` command.
- **A `land` command** that hands a change to the host.
- **A writable pane** in C12, so the operator can type to the agent.

## The plan file

The plan is the agent's TODO list, kept in a file instead of inside its
session. Three things make a file better than in-session TODOs:

- **It survives restarts.** A restarted VM starts a fresh session with no
  context. The new session reads `PLAN.md` and carries on from where the
  last one stopped. The plan is the thread's memory.
- **The operator can see and steer it.** C12 shows it in the left pane, as
  it does a market's `runtime/ID/plan.md`. If operator edits are allowed,
  you can reorder, add or strike items mid-run, and the agent sees the change
  when it next reads the plan.
- **It is a record.** What was planned, what got done and why, kept next to
  the work.

### Format

Plain checkbox Markdown, so it reads well anywhere and C12 can count
progress:

```markdown
# Plan

Goal: one line restating the goal.

- [x] 1. Parse the config file
  Landed in a1b2c3d. Tests in test/config.sh.
- [ ] 2. Add the --dry-run flag
  Blocked on 3: the runner has no way to skip writes yet.
- [ ] 3. Give the runner a no-write mode
```

### The `plan` command

An agent rewriting a free-form file drifts: items get renumbered, notes get
lost, checkboxes change shape. A small in-guest command keeps the format
fixed:

```sh
plan                     # print the plan
plan add "text"          # append an item
plan add --after 2 "text"
plan done N              # check an item off
plan undo N              # uncheck it
plan note N "text"       # add a note under an item
plan move N --after M    # reorder
plan drop N "why"        # strike an item, keeping the reason
```

Each call edits `PLAN.md` and pushes it to the host right away. That
matters because the workspace is not a live mount: files reach the host only
at checkpoints (startup fetch and guest exit or timeout), so a plan edited
any other way would not show in C12 until the VM next checkpoints. The agent
can still edit `PLAN.md` by hand. A `plan push` sends whatever the file
holds, and the host rejects a file that no longer parses.

### Operator edits

If operator edits are allowed, C12's plan view becomes editable (or
`agora thread plan ID --edit` opens it in `$EDITOR`). The host keeps the
canonical copy. The guest's next `plan` call fetches it first, so an
operator edit is never silently overwritten. If both changed the same item
since the guest last fetched, the call fails with a message telling the
agent to run `plan` and redo its change.

## Landing work and the self-merge toggle

The thread has its own governed repository on the host,
`runtime/ID/repo`, created from `--repo`. The guest can't write it. It gets
its checkout through the workspace service and hands changes back with
`land`:

```sh
land --title "Add the --dry-run flag" "what changed and how it was checked"
```

`land` sends the guest's diff against the base it checked out, as
`market-inbox done` does today. The host then:

1. Rejects the diff if its base is no longer the repository's head, with a
   message telling the agent to run `land --refresh` (fetch the new head and
   rebase its edits) and try again.
2. Applies the diff to a branch `land/N` and records the landing. With
   `--ci`, `land` returns `land/N ci` and the host then runs that command in
   a CI guest. The agent reads the result with `land --status N` and does not
   land again while that landing is still `ci`. Without `--ci`, the same
   command returns the finished state.
3. If CI fails, `land --status N` reports the output, and the branch is
   dropped.
4. If CI passes, `land --status N` reports:
   - with self-merge **on**, that the host fast-forwarded `main` to the
     branch, and the commit;
   - with self-merge **off**, that the branch is a pending landing waiting
     for the operator. The agent can keep working on other plan items,
     stacked on its own pending work or not.

Every thread in a registry shares its CI slots: `AGORA_CI_SLOTS` CI
guests at a time (default 2; `0` for no limit), set in the environment
that runs Agora maintenance and thread commands. Landings take free slots
first come, first served, so a later landing never runs ahead of an
earlier one. Each check still gets its own fresh guest. While a landing
waits, it stays `ci` and `land --status N` prints its place in line, for
example `Waiting for a shared CI slot: 2 landings ahead.` The wait does not
count against the CI guest's time limit. Stopping or tearing down the
thread ends the wait and fails the landing; a finished thread's last
landing keeps its place. `agora thread ci-queue` prints the slot count and
how many checks are running and waiting. The queue lives in
`AGORA_HOME/ci-queue`; point `AGORA_CI_QUEUE` at one directory to share
slots between registries on the same host. A supervisor that dies gives
back its place and its slot.

The operator handles pending landings:

```sh
agora thread pending ID          # list pending landings with their diffs
agora thread merge ID N          # merge one
agora thread reject ID N "why"   # reject one; the reason goes to the agent
```

C12 can show the same thing as a list with Merge and Reject buttons.

The toggle is enforced on the host, never by the prompt. The guest has no
write access to the governed repository, so with self-merge off the agent
cannot merge whatever its instructions say. The toggle can be flipped while
the thread runs:

```sh
agora thread set ID --self-merge on|off
```

Flipping it on does not merge pending landings. They still wait for
`thread merge`.

## Talking to the agent

This is what makes it feel like a thread rather than a market. Today C12's
agent pane attaches read-only, because markets are hands-off. A thread pane
attaches writable, so the operator can type prompts, answer questions, or
interrupt. Only the terminal goes through the host's tmux. The agent and
every command it runs stay in the guest, so the rule that nothing an agent
runs executes on the host still holds.

Read-only viewers stay possible (`agora thread watch ID`), for a second
screen or for someone else.

## The thread inbox

The guest reaches one host endpoint for `plan` and `land`, served like the
Market inbox: an HTTP server on the vmnet gateway, one token per thread,
and the VM's allow-list holding only its model route and this port. It
answers:

- `GET /plan`, `PUT /plan`: fetch and push the plan;
- `GET /checkout`: the repository at head, for `land --refresh`;
- `POST /land`: a diff, a title and a note. The response is the recorded
  landing. With `--ci` its state is `ci` until the check finishes;
- `GET /land/N`: a landing's state (`ci`, failed, merged, pending, rejected).

- `POST /save`: a kept workspace's files (below);
- `POST /agora`: an orchestrator's request (below).

The guest side is one `thread` command in Kykeon's image, next to
`market-inbox`, with `plan`, `land`, `save` and `agora` as its
subcommands (or as short aliases).

## Lifecycle

```sh
agora thread new --repo DIR --goal FILE --agent claude \
  [--ci 'sh test.sh'] [--self-merge on|off] [--operator-edits on|off]
agora thread start ID
agora thread stop ID
agora thread teardown ID      # delete everything, as market teardown does
agora ls                      # threads listed with markets, marked as threads
```

- **Restarts.** If the VM dies, maintenance starts a new session as it does
  for durable participants. The new session reads `INSTRUCTIONS.md` and
  `PLAN.md` and continues. The dead session's screen is kept in
  `durable-previous.log`.
- **Delayed browsers.** When a browser request returns pending and Chromium
  becomes ready later, Agora can send the same interactive Codex session a
  follow-up after its terminal reports the turn is done. The guest input
  poller acknowledges the allocation ID. A guest that already retrieved
  the endpoint can continue directly. This requires the updated guest poller
  and thread supervisor.
- **Finishing.** When the agent believes the goal is met, it runs
  `thread done "summary"`. Codex, Claude Code, Grok and Muse thread sessions
  get one reminder when they try to end a turn: read the saved plan, check off
  completed items with `plan done N`, and finish the thread if the goal is met.
  An agent that needs operator input can report the blocker and end its turn
  with the thread still open. The shell agent has no turn-end hook.
  Finishing the thread stops its VM and keeps the repository,
  plan and history. The Markdown heading changes to `# Done` on completion and
  returns to `# Plan` when the thread starts again. With self-merge off, pending landings stay pending until
  the operator handles them. `thread start` on a finished thread starts a new
  session with the same plan, for follow-up work.
- **No turn budget.** As with standing markets, a thread runs until it says
  it is done or the operator stops it.

On a Windows/WSL2 runner with a terminal-capable x86_64 Kykeon image,
Codex, Claude Code, Grok, Muse, Pi, and Prime goal threads show their native
chat interfaces in the C12 terminal pane. The keyboard and pane size travel
through the authenticated thread inbox. OpenCode uses a read-only chat view
that displays the prompt, OpenCode's formatted tool activity, and the reply.
Prime uses the same read-only view on ARM, backed by its daemonless print
mode. Both read-only views keep the completed turn on screen until the thread
stops or is removed. Use `agora thread watch ID` to view a running thread from another terminal.
Older x86_64 images retain the single-prompt launch modes.

## Kept workspaces and the orchestrator

An ordinary thread's workspace is a copy of its repository that lasts one
VM: only landed work survives. Two options make a thread that keeps its own
files and runs Agora. [gizmo](../../gizmo) is one.

```sh
agora thread new --id gizmo --agent pi --workspace ~/rococompute/gizmo \
  --orchestrator [--browser] [--pi-provider chatgpt] [--pi-model MODEL]
```

**`--workspace DIR`** keeps DIR as the workspace
([scripts/threads/keep.py](../scripts/threads/keep.py)). The supervisor
serves it as a Kykeon workspace backend: the guest boots with DIR's files and
writes them back when it exits (stopping the thread asks the agent to quit
first: Ctrl-C twice, or `exit` for `sh`) and whenever it runs `save`. DIR is
outside `runtime/ID`, so a VM restart, `thread stop` and `thread teardown`
(closing the thread in C12) never remove it; `thread new` with the same DIR
brings the agent back with everything it kept. `--repo` and `--goal` become
optional: GOAL.md and INSTRUCTIONS.md are DIR's own, the plan is seeded from
DIR's PLAN.md and copied back there, and there is no governed repository, so
`land` is refused. With `--agent pi`, DIR is also Pi's home
(`KYKEON_PI_HOME`): MEMORY.md, skills/, prompts/ and sessions/.

- DIR's `.git` and `.jj` stay on the host.
- Each boot refreshes `rococompute/` in DIR from the sibling projects’ Markdown.
  Orchestrator workspaces receive current working-tree docs, including the local
  SQLite service guide. Other kept workspaces receive committed docs. The host
  owns this copy across guest checkpoints.
- If the operator changed a file on the host that the guest also changed,
  the operator's copy stays and the guest's goes to `.conflicts/PATH`.
- One thread per DIR. The guest workspace limits apply (4096 files, 8 MiB
  each, 48 MiB total).
- The guest also reaches the backend's port on the gateway.

**`--orchestrator`** (needs `--workspace`) gives the guest an `agora`
command ([scripts/threads/orchestrate.py](../scripts/threads/orchestrate.py)).
It posts argv to the inbox, and the host runs the matching operation from a
fixed list with its own `./agora`, never a shell: read state (`ls`,
`status`, `snapshot`, `group status|members`, any thread's `plan` and
`pending`), read committed sources (`source repos|ls|cat|log`), create
threads and markets (`--repo` names a checkout beside Agora, or `./DIR` in
the guest, sent as a new repository's first commit; `--goal` is a guest
file), and start, stop, restart, tear down, merge, reject or
`set --self-merge` any thread or market. That includes itself: the host runs
those steps in a detached process after replying, so `agora thread restart
ID` with its own ID loads an improved home in a fresh session (in RPC mode if
it ran in RPC mode). The list has no `--workspace`, `--orchestrator` or group
operations. `agora help` in the guest prints the list. Every command the new runs execute still runs in their own guests.

From a guest, `agora thread teardown ID [ID ...]` checks every target before
deleting any. If the list includes an orchestrator, the command returns its
thread ID and reserved host, along with a confirmation command. The calling
agent can decline by stopping there, or rerun the command with the supplied
`--confirm-orchestrators` token. Confirmation applies to the same caller and
set of thread instances. A confirmed batch containing the caller runs after
the reply, with the caller removed last.

An orchestrator reserves one compute host in its registry from `thread new`
until teardown, including while stopped. Supply `--host asahi` or `--host windows`
to reserve a registered runner. The default is `local`. Orchestrators wait for
their reserved host when it lacks capacity. Worker threads retain ordinary
placement fallback. Every orchestrator can administer the runs in its registry.
Joining a group preserves these registry-local permissions ([GROUPS.md](GROUPS.md)).

## C12

A thread workspace uses the market layout: the plan on the left, the
agent's pane on the right, with a progress count (3 of 7) taken from the
checkboxes. Differences from a market:

- the agent pane is writable;
- there is no Market node tab;
- pending landings are available in a Review landings tab alongside the Markdown plan.

## Implementation steps

1. **Thread registry and lifecycle** in agora: `thread new/start/stop/
   teardown`, with the governed repository and no Market nodes. Reuse
   `Durable.run` with a thread prompt and without `--market-inbox`.
2. **Thread inbox server** on the host, with plan storage and landing
   (diff, CI guest, branch, toggle).
3. **`thread` command in Kykeon's guest image** (`plan`, `land`, `done`),
   and an `agent.sh --thread-inbox` option that puts the inbox in the
   allow-list.
4. **`prompts/thread.md`.**
5. **Maintenance**: restart dead thread sessions; keep pending landings
   across agora restarts.
6. **C12**: thread workspaces, writable agent pane, plan progress, pending
   landings with Merge and Reject.
7. **Tests**: a model-free thread with a `sh` agent that runs `plan` and
   `land` against a CI command, covering self-merge on, off, reject, stale
   base, and a VM restart that resumes from the plan.

## Open questions

- **Several threads on one repository.** Each thread has its own governed
  repository here. Sharing one (several agents, each with its own plan,
  landing on the same `main`) would need the stale-base rule to carry more
  weight, and may be where threads and markets meet.
- **Handoff.** An Amp-style handoff (start a fresh thread seeded with this
  one's plan and a summary) could be `agora thread fork ID`.

## Named Pi conversations

Create each thread with its own kept workspace, then enable the relay when starting it.

```sh
agora thread new --id notes --agent pi --workspace /absolute/path/to/notes
agora thread start notes --rpc
agora thread rpc notes
```

The workspace supplies a nonempty `GOAL.md` for the system prompt. The local client reads and writes Pi JSONL. Send `{"type":"get_messages","id":"history"}` on reconnect to read that running session’s history. Each thread has a separate socket in its private runtime directory. Clients attached to the same socket share that thread’s events. A relay grants chat access. The calling thread’s host lease governs ordinary orchestrator commands.

## Delegated work

The host configures grants in `$AGORA_HOME/delegation.json`. A named repository is a sibling checkout accepted by Agora’s ordinary thread launcher. Example:

```json
{
  "guest:notes": {
    "repositories": ["homebrew-c11"],
    "workers": {"research":"pi", "coding":"codex"},
    "concurrency": 1,
    "self_merge": false
  }
}
```

Inside that guest, run:

```sh
agora work submit inspect-cask homebrew-c11 research "Identify the cask file."
agora work status inspect-cask
```

The thread inbox authenticates the requester. A new generation of a deleted thread has its own request namespace. Requests, worker identities, terminal summaries and lifecycle events are recorded in `$AGORA_HOME/delegation.sqlite`. Reuse an ID with the same payload to recover its original worker. Excess jobs wait in the queue. Maintenance rechecks grants before starting a queued job. Research workers can read and run tools in their guest and cannot land changes. Coding workers inherit the configured merge policy for their own governed repository.

## Optional SMTP transport

Route authenticated submissions from an existing mail server to `scripts/delegation-mail submit --principal NAME`, with the RFC 5322 message on stdin and the coordinator’s `AGORA_HOME` in the environment. Bind NAME to the server-verified account in the transport configuration. Create a `mail:NAME` grant with the same fields as a guest grant and an additional `address` for replies. The adapter obtains the reply address from that grant. The message needs one Message-ID and a single JSON body:

```json
{"id":"inspect-cask","repository":"homebrew-c11","capability":"research","goal":"Identify the cask file."}
```

Run `scripts/delegation-mail deliver` under the local service manager for periodic delivery through the system sendmail queue, or use `drain` for one pass. Both accept `--sendmail PATH`. Acceptance, worker start and terminal outcome each produce a separate message with the original Message-ID in In-Reply-To. A mail queue failure leaves the event pending. Delivery is at least once across a crash after handoff, with a stable Message-ID per event for downstream deduplication. Duplicate submissions create one job.

### Email conversations with named Pi sessions

Configure the coordinator's `$AGORA_HOME/pi-mail.json` with envelope addresses, named Pi workspace threads and authenticated MTA accounts. Each sender maps to its authorized return address. A sender needs no delegation grant to correspond with Pi.

```json
{
  "research@example.org": {
    "thread": "research",
    "senders": {"alice": "alice@example.org"}
  }
}
```

Route this mailbox through the existing local MTA transport. Pass the server-authenticated account and original envelope recipient as separate arguments, with the original message on stdin:

```sh
scripts/delegation-mail submit --principal alice --recipient research@example.org
```

Submission accepts a plain-text body (including a plain-text MIME alternative), a Message-ID and up to 64 KiB of mail. Success means the host committed the turn to SQLite. The target can be stopped. Start the named workspace with `agora thread start research --rpc`, or restart it in RPC mode after first enabling its mailbox. The running guest picks up the oldest pending message when idle. While Pi owns an email turn, interactive clients can read its stream and retry new prompts after the turn finishes. The mail body enters the conversation as text, including bodies beginning with a slash. Tools and delegation remain governed by the recipient thread's configuration.

Run `scripts/delegation-mail deliver` under the service manager for outbound mail, or run `drain` once. The reply uses the configured return address, the recipient mailbox as From, and the incoming thread's References and Message-ID. A duplicate delivery to the same mailbox by the same account reuses its turn. The queue and Pi session checkpoints survive a restart. Recreating a thread with the same name does not inherit its predecessor's queued mail. SMTP handoff is at least once if the adapter crashes after sendmail accepts a reply but before SQLite records success. Retries use the saved reply and identical outbound Message-ID.

### Sending email from a Pi conversation

Add a `recipients` allowlist to the sending mailbox in `$AGORA_HOME/pi-mail.json`. Each thread and destination pair must select exactly one sending mailbox. The receiving mailbox uses its usual authenticated MTA principal mapping. For example:

```json
{
  "a@example.org": {
    "thread": "alice",
    "recipients": ["b@example.org"],
    "senders": {"account-b": "b@example.org"}
  },
  "b@example.org": {
    "thread": "bob",
    "senders": {"account-a": "a@example.org"}
  }
}
```

Restart the sending Pi workspace after first enabling its tool. The guest displays **mail.send** and exposes the provider-compatible function name `mail_send` for interactive, RPC, and voice conversations. A tool call looks like this:

```json
{"recipient":"b@example.org","subject":"Release date","body":"Which date should I publish?","request_id":"release-date-1"}
```

The result contains `message_id` and `status: "queued"`. Reuse the request ID to retry the same operation in the same conversation. The host supplies both the From address and the envelope sender. Run the existing `scripts/delegation-mail deliver` worker and configure its local sendmail transport to submit as these mailboxes. SMTP credentials belong to that transport.

The worker retries temporary handoff failures with the saved Message-ID. A definitive rejection from sendmail creates a delivery-failure event in the originating conversation. A successful local handoff means the MTA accepted responsibility for delivery. Downstream bounces are subject to the MTA’s routing.

An authenticated reply referencing the original Message-ID is appended once when the originating Pi conversation is active again. This event can inform the next voice, chat or interactive turn. To continue the exchange, call `mail_send` with a fresh `request_id` and the received Message-ID in the optional `in_reply_to` field. Agora checks the correspondent and conversation, then sets In-Reply-To and References from the stored message. A different conversation in the same workspace cannot claim that reply.

### Connecting local registries

On a host running separate Agora registries, `scripts/pi-mail-bridge ENDPOINTS.json drain` hands mail between configured Pi mailboxes. Run it periodically as the host account that owns both registries. No SMTP listener or guest-side credentials are required. For example:

```json
{
  "requests@agents.localhost": {"registry": "/absolute/path/to/registry-a", "principal": "requester"},
  "orchestrator@agents.localhost": {"registry": "/absolute/path/to/registry-b", "principal": "coordinator"}
}
```

In the requesting registry, grant the sending mailbox the orchestrator address in `recipients` and map the `coordinator` sender to the orchestrator address. In the receiving registry, bind the orchestrator mailbox to the lease holder's Pi workspace and map the `requester` sender to the requesting address. An automatic answer to an accepted message uses its saved return address. Only independently initiated messages require an outbound grant. Reload a running Pi workspace in RPC mode after enabling its mailbox for the first time.

The bridge derives the submission principal from the host queue being drained. Both registries independently enforce their grants. Private messages are acknowledged after the destination commits them. The next drain retries deferred handoffs using the original Message-ID. Other destinations remain available to their configured mail transport. Protect the endpoint file and registry directories as host configuration.

For worker creation, the orchestrator can use a stable thread ID derived from the incoming Message-ID, check for an existing thread before creating it, and include that ID in its reply. An incomplete request can receive a clarification through the same conversation. Mail access does not change the orchestration lease or delegation grants.

### SQLite databases

Inside the orchestrator thread, use `agora db create NAME` and grant access with
`agora db grant NAME --thread ID --access read-write` or
`agora db grant NAME --market ID --access read-only`. Either scope accepts either
access mode. An authorized thread or market participant runs
`agora db query NAME 'SELECT ...'`. Use `agora db grants NAME` to inspect access
and `agora db revoke NAME --thread ID` or `--market ID` to remove a grant.
Build the sibling soma-sqlite project on the coordinator before provisioning a database.


### Incoming mail notifications

A thread explicitly bound to a mailbox in `pi-mail.json` starts with notifications
enabled. The preference belongs to that thread incarnation and survives guest
and host restarts. It applies to new arrivals. Muting also clears pending alerts.
Stored messages remain available, and Pi continues to answer ordinary incoming
requests.

In a named Pi workspace, use the `mail_notifications` tool with `{}` to read the
setting, `{"enabled":false}` to mute, or `{"enabled":true}` to enable it. The
tool is available to receive-only mailboxes too. Pi checks for arrivals on its
three-second mailbox poll, including while another turn is running. An enabled
arrival emits `agora.mail.received` on the Pi extension event bus and calls
`ctx.ui.notify`. Event data contains `turn`, `messageId`, `sender`, and
`subject`. Consumers can deduplicate by `turn` after a disconnect.
A correlated reply is journaled in its originating conversation and wakes Pi
when idle if notifications are enabled. Continuing the email exchange requires
an explicit send.

For a gremlin thread, bind its thread ID to an address and authorized
senders in the same file. Its active task checks for mail before each model
turn. A notice includes the sender, subject, and stable turn ID. The guest
acknowledges the notice after a successful model call. Mail that arrives while
the guest is offline remains available the next time the thread runs.

```sh
agora mail notifications       # show the current setting
agora mail notifications off
agora mail notifications on
agora mail inbox               # mini agent: latest 50 messages
agora mail read TURN           # mini agent: read a retained message
```

## Sonic Pi decks

Sonic Pi is off by default, including for orchestrators. An explicit host grant
adds the tool to one Pi thread and gives it two decks on the local Sonic Pi instance.
A Pi guest on a remote compute host uses the same authenticated thread inbox.
The coordinator needs Sonic Pi, and `ffmpeg` on its PATH for MP3 imports.
Only direct WAV and MP3 files in the selected host directory are listed. Keep
this music directory under the operator's control. MP3s are decoded once per
source revision into that thread's runtime cache, which teardown removes.

1. On the coordinator, enable incoming OSC in Sonic Pi's preferences, keep
   remote OSC input disabled, load `scripts/threads/sonic-pi-receiver.rb` in a
   buffer and press Run. One receiver serves multiple threads.
2. Configure a stopped Pi thread with the host CLI, then start it as usual.

   ```sh
   agora thread sonic-pi dj --library "$HOME/Music/DJ"
   agora thread start dj --rpc
   ```

   The default OSC port is 4560. Add `--port NUMBER` if Sonic Pi displays a
   different incoming port. Interactive Pi sessions can start without `--rpc`.

3. Ask Pi to list its tracks, play one on deck A, preload the next, start it
   muted on B, then crossfade toward B over eight beats at the chosen BPM.
   The `sonic_pi` tool accepts `list`, `preload`, `play`, `gain`, `crossfade`
   and `stop`. Cue offsets are fractions of track length. Playback rate is
   independent of the BPM used for fades. Each thread controls its own two
   decks. Only the operator chooses the library and runs Ruby on the host.
   A successful playback command means the receiver acknowledged it. If the
   receiver times out, check playback before repeating the command.

Stopping the thread asks the receiver to release its decks. To revoke access
before the next start, run `agora thread sonic-pi dj --off` while stopped.

### Listen over HTTP

On the audio host, route Sonic Pi's stereo output to an audio loopback device.
On macOS, for example, select a BlackHole device as the output and run
`scripts/sonic-pi-stream --device "BlackHole 2ch"`. On Linux, pass the
PulseAudio monitor source name. Choose a device carrying only the intended mix.
Alternatively, serve an existing mix with
`scripts/sonic-pi-stream --recording "/path/to/mix.wav"`.
Open `http://127.0.0.1:8788/mix.mp3` in a player. This optional FFmpeg process
serves one listener and exits on disconnect or Ctrl-C. For private remote
listening, forward that loopback port over SSH. Audio capture is started by
the operator independently of thread configuration.

## Desktop registry discovery

Starting an orchestrator publishes a user-owned JSON record in
`~/.local/share/agora/registries/`. Each registry has one record, keyed by the
SHA-256 of its canonical root path. The record contains the root, a display
name and the absolute Agora executable path used for local snapshot commands.
Set `AGORA_REGISTRY_NAME` when starting the orchestrator to choose the group
name. For isolated desktops or tests, give Agora and C12 the same
`AGORA_DISCOVERY_DIR`. Ordinary worker threads do not publish registries.

C12 reads these records alongside its default registry. Snapshot polling is
read-only. Stopping a service leaves the record and its group available for
reconnection. A thread's orchestrator reservation and live placement are
separate snapshot fields; placement is reported only while the tender holds
its lease.
