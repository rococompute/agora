# Groups: several agoras, one coordinator

Agoras on different machines can join one **group**. A group forms around
one agora, its **coordinator**, which keeps the member list. The others are
**members**. An agora that is in no group is on its own, and may coordinate
a group of its own.

The rule this exists for: **a group never has two coordinators.** It is
the place a group-wide capability that must be unique can live, such as the
one unikernel allowed to orchestrate threads and markets (not built yet).

## Commands

On the machine that coordinates:

```sh
./agora group coordinate      # start coordinating a new group
./agora group serve           # run the join listener (foreground)
./agora group invite          # print a one-time join code
./agora group members         # list members (--json)
./agora group remove ID       # remove a member that can't leave itself
./agora group uncoordinate    # stop coordinating; refused while members remain
```

On each machine that joins:

```sh
./agora group join agora-join://HOST:PORT/TOKEN
./agora group status --check  # role and group, confirmed with the coordinator
./agora group leave           # --force if the coordinator can't be reached
```

`./agora group status [--json]` works on any agora.

## The rules

1. **Groups form around a coordinator.** An agora joins by asking a
   running coordinator to admit it, with a one-time invite from that
   coordinator. Two agoras without a coordinator can't join each other.
2. **A coordinator can't join.** An agora that coordinates refuses to
   send a join. The coordinator also refuses any join request that reports
   a coordinator or members, so the rule holds even if the joiner's own
   check were skipped. A refused request doesn't use up the invite.
3. **A member can't start coordinating.** `group coordinate` is refused
   while the agora is a member. It has to leave first, and leaving removes
   it from the coordinator's list.
4. **No races.** Joining and starting to coordinate take the same lock on
   each agora (`AGORA_HOME/group/lock`), and a join holds it until it has
   recorded the membership. The coordinator handles one request at a time
   under its own lock and records a member before it answers.
5. **Stopping coordinating needs an empty group.** `group uncoordinate` is
   refused while members remain, so members are never left pointing at a
   coordinator that stopped being one.

6. **One orchestrator.** A thread made with `--orchestrator` (see
   [THREADS.md](THREADS.md#kept-workspaces-and-the-orchestrator)) takes
   this agora's orchestrator lease, `AGORA_HOME/group/orchestrator.json`,
   under the group lock. A member is refused the lease, and an agora
   holding it is refused a join (its request also reports it, and the
   coordinator refuses that too). With one coordinator per group, a group
   has at most one orchestrator: on its coordinator or on an agora on its
   own. Tearing the thread down frees the lease; `group status` shows it.

Two agoras that are not in the same group may each coordinate their own
group. The rules stop two coordinators from ending up in one group, not
from existing apart.

## Failures

- **Coordinator unreachable.** A member stays a member and still can't
  coordinate. `group leave` needs the coordinator. `group leave --force`
  forgets the membership locally, and the coordinator then removes the
  stale entry with `group remove ID`. A network split therefore never
  produces a second coordinator inside a group by itself; it takes an
  explicit forced leave.
- **A join whose answer was lost.** The coordinator has listed the member
  but the joiner didn't hear back and isn't a member. Joining again with a
  fresh invite re-admits it with a new key.
- **Invites** are single use and expire (`--ttl`, an hour by default).

## Identity and transport

Each agora makes a random id once, in `AGORA_HOME/group/identity.json`.
The coordinator gives each member a key when it joins and keeps only its
hash. A member proves its membership with that key (`status --check`,
`leave`). State is in `AGORA_HOME/group/state.json`, mode 0600.

The listener speaks plain HTTP. By default it binds this machine's
Tailscale address (port 18797), so traffic stays inside the tailnet,
which encrypts it and authenticates the hosts. Pass `--listen HOST:PORT`
for another address; only use one reachable over an encrypted network.

This is enforced by agora's own code. An administrator of a machine could
run a modified agora that ignores the rules on that machine. The trust
level is the same as Pooled Solo5 compute's runners.

## Not yet

- Members don't yet offer their machine as compute to the coordinator
  (Pooled Solo5 compute still uses `compute.json`).
- The coordinator's listener runs in the foreground; the maintenance
  service doesn't yet keep it running.
- C12 doesn't show groups.
- The orchestrator drives only its own agora; it can't yet place threads or
  markets on members.

## Verification

```sh
python3 test/group.py
python3 test/gizmo.py        # the orchestrator lease, with real VMs
```

It drives three agoras through the real CLI, each with its own
`AGORA_HOME`, and real listeners on localhost: joins, refusals in both
directions, single-use and expired invites, forced leave and removal,
re-admission after a lost answer, and the shared lock.
