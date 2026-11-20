# Prototype validation

The baseline is a native macOS/arm64 controller and Pantheon coordinator
processes, with actual Kykeon/MirageOS guests under Solo5/HVF. No model calls
are required by, or made in, these checks.

Compiler: the frozen installed Soma snapshot
`.cannon-completion/20261119/stable-soma-final1/_build/install/default`.
Its `bin/soma` SHA-256 is
`33ea17d3974627e6271fcc97769a0e3a875fd763d5c5b7750b24892c44c5b977`.
This avoids changing the concurrently developed Soma checkout or depending
on its working tree. Future Soma API changes may require Agora adjustments.

Pantheon source baseline:
`e9f3b54c0e05e134e85e3175b7384f9f1b6125cf`.
Tested `main.exe` SHA-256:
`11689f361615f35a660cf491d92e9c7ecc20c889014713f84ca5597b58c2cc29`.
Agora does not modify Pantheon.

Kykeon requires the generic optional workspace transport plus the
noninteractive-stdin fix (commits `66de65a` and `ad4bc5c`). It retains its original default VFS, terminal input,
and shell command stubs. See `../kykeon/docs/WORKSPACE-PROTOCOL.md`.

OCaml adapters use their own local switch, OCaml 5.3.0, Dune 3.24.2,
Irmin/irmin-fs 3.11.0. OSH is pinned to upstream
`9724612846dae3a2ee36ba3054d23ec14d245a7b`; its original source and MIT license
are preserved in `vendor/osh`.

`dune runtest` checks binary framing, snapshot validation, actual persisted
Irmin versions and no-change checkpoint evidence, cross-workspace separation,
actual OSH parsing/execution, status propagation, stdin and restricted reads.

`soma test --full test/policy.soma` kernel-checks 12 pure policy examples
through `test/policy.exp`: current completion versus stale/conflicting views,
finish marker boundaries, option lookup, provider invocation selection and
monopoly/oligopoly mode classification.

`python3 test/runtime.py` builds fresh model-free fixture repositories and
starts two independent real Pantheon networks. It checks port reservations,
committed status, capability rejection, fragmented RPC, actual Kykeon guest
writes, OSH command delegation with pipes/redirection, restart persistence,
workspace separation, direct OSH parsing, real Pantheon inbox answer/patch
transport via guest files, passing/failing CI status, and cleanup. Runtime
logs/reports remain under ignored `.agora/validation-*`.

The inbox fixture supplies a canned task and patch, explicitly as test input;
it is not a live model evaluation or a production fallback. These tests do
not establish that a full four-model market has completed coding work, or
that Agora's control plane can itself boot as a unikernel.

The first broad runtime attempt exposed a real stdin-contract defect: the
hook's callback returns a complete string rather than chunks, and inherited
terminal stdin has no EOF. The fix reads the callback once and opts only
Agora's noninteractive guest turns into null initial stdin. A subsequent
check exposed Irmin's normal omission of unchanged commits; checkpoint commits
now explicitly retain no-change command evidence as well.

Initial prototype verification: 21 adapter assertions, 12 kernel policy examples,
21 real runtime assertions. The original successful local report is
`.agora/validation-1795141894978923000/report.json`; test state remains ignored.

## Crash maintenance service

The service adds 12 kernel-checked maintenance examples (24 policy examples
in total). They cover healthy processes, clean exits, application halts,
untracked legacy nodes, crashes, orphans, missing infrastructure, cooldowns
and the persistent five-replacement limit. The expanded adapter suite passes
29 assertions, including supervisor ownership, fast-exit receipts, stale
generation protection, startup registration and backend-descendant cleanup.

`python3 test/maintenance.py --vm` passed 17 assertions using two real native
Pantheon networks and actual Kykeon/HVF shell guests. It kills a coordinator,
workspace server, inbox server, coordinator supervisor, and VM process group;
checks individual recovery and preservation of healthy PIDs, keys and Irmin
workspaces; restarts the daemon; verifies retry accounting persists; and
checks intentional market stops are not resurrected. The VM case restores a
claimed request and its checkpoint after replacing its worker. A fixture-only
provider shim runs shell guests, never a model or a canned market approval.

Successful crash-test report:
`.agora/maintenance-1795153951095133000/report.json`.
The original runtime regression also passed all 21 assertions after these
changes, including additional inbox checks for recovering a claimed request
and preserving a completed guest checkpoint during request preparation:
`.agora/validation-1795154056087586000/report.json`.
Both suites stop their markets and maintenance processes in cleanup. No model
calls were made. Fixture logs and earlier unsuccessful attempts are retained
locally under the ignored `.agora/` directory.

## Network-failure continuations

The continuation implementation is Agora-only. It uses Kykeon's existing
workspace protocol and profile launcher; it does not modify the concurrent
Pi/OpenCode work in the Kykeon checkout or change Pantheon/Soma sources.

The expanded adapter suite passes 47 assertions. New checks cover terminal
events for Claude, Codex, Pi and OpenCode, failed-process diagnostics for Grok
and Muse, automatic-retry success, user cancellation, ordinary tool failures,
idle prose mentioning network errors, terminal screen duplication, final-error
selection and durable request-bound context. They also verify that checkpointed
work is kept while a failed turn's draft reply must be rewritten, and that long
raw output uses bounded memory without terminating the guest.

There are 44 kernel-checked policy examples across `test/policy.soma`,
`test/maintenance.soma` and `test/recovery.soma`. Recovery examples cover all
six profiles, idle exclusion, VM-crash/application-timeout separation,
temporary rate limits, HTTP-less connection/DNS failures, quota/billing/auth
errors, explicit nonretryable responses, cancellation and unknown failures.

`python3 test/continuation.py` passed 32 assertions on the final recovery path.
It uses real native Pantheon monopoly markets, authenticated inboxes, Irmin and
Kykeon/HVF shell guests. Fixture-only provider shims emit the six protocols'
terminal failure records; **no real model CLI or provider is called**. Each
profile receives Continue on its original request, restores files and previous
output, retains its healthy coordinator, and receives no further nudge after
successful/idle output. Separate cases verify permanent quota failure and a
live quiet agent remain untouched.

Report: `.agora/continuation-1795155291476814000/report.json`.
The existing 21-assertion runtime suite also passed:
`.agora/validation-1795155432294270000/report.json`.
The 17-assertion native/VM crash regression passed as well:
`.agora/maintenance-1795155888519508000/report.json`. Its VM fixture now follows
the actually elected leader after the initial draw, rather than assuming the
first participant was selected, and accepts a replacement that has already
finished its short fixture turn.

These tests certify the recovery machinery against synthetic errors and
actual VMs, not live retries against all six providers. Continuation restores
the task from its original request, checkpoint and at most 128 KiB of prior
output; it is a fresh headless invocation rather than restoration of each
CLI's native conversation database. All fixtures are local, ignored by Git,
and stopped in cleanup.
