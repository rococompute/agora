# Threads: one durable agent, a plan file, no Market

Status: implemented. Create a thread with `agora thread new`, then run
`agora thread start ID` with the returned ID. Gremlins require independent landing review. Other agents default to self-merge.
Operator plan edits default to on. Use `agora thread attach ID` for the
writable terminal, `agora thread watch ID` for read-only access, and
`agora thread panel ID` for plan progress and landing review. C12 opens the live PLAN.md file in its native Markdown viewer alongside the writable terminal. Pending landings have a separate review tab. Ctrl-] detaches a terminal.

A **gremlin** is a thread whose agent is `mini-soma-agent`. On the host or in Gizmo, create one with the normal repository and goal options:

```sh
id=$(agora gremlin new --repo ./project --goal goal.md)
agora thread start "$id"
```

This is an alias for `agora thread new --agent mini-soma-agent`. The generated ID starts with `gremlin-`; `--id` supplies your own. The launcher uses the ARM64 image built by `./build image` in the sibling `mini-soma-agent` checkout.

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
- `rococompute/` in DIR is rebuilt at each boot from the committed Markdown
  of each checkout beside Agora, and never written back.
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

The thread holds the agora's orchestrator lease from `thread new` until
teardown, so there is one per agora, and none on a group member
([GROUPS.md](GROUPS.md)).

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

The workspace supplies a nonempty `GOAL.md` for the system prompt. The local client reads and writes Pi JSONL. Send `{"type":"get_messages","id":"history"}` on reconnect to read that running session’s history. Each thread has a separate socket in its private runtime directory. Clients attached to the same socket share that thread’s events. A relay grants chat access. The coordinator’s lease still governs ordinary orchestrator commands.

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
