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
`27713f83bd1646fb40ac55515635bd67f5bab52b`.
Tested `main.exe` SHA-256:
`d1a467cfc4b3522f8c13a6d210aa358e03ec47202283c5a619c35ef2c96764e6`.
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

Completed verification: 21 adapter assertions, 12 kernel policy examples,
21 real runtime assertions. The successful local report is
`.agora/validation-1795141894978923000/report.json`; test state remains ignored.
