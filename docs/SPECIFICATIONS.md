# ofplang.schedule — Specification (draft)

> **Status: draft.** This document captures the current design. The scheduling
> model, the execution environment schema (§5), the execution document schema that
> serves as both plan and status (§6, §7), the identifiers (§8), the schema-
> validator scope (§9), and the error-code catalog (§10) are settled.
>
> **Consumable resources and replenishment (§4.7) are implemented.** Replanning a
> run that has refilled is included: a finished refill folds into the levels, a
> running one is a fixed increase still to land.

## 1. Overview

`ofplang.schedule` is a scheduler for **Object-flow Programming Language v0**
(defined in [ofplang/spec](https://github.com/ofplang/spec)). It plans *when* the
work in a workflow runs.

It consumes:

- one or more **ofplang v0 workflows** (the logical dataflow graph), and
- an **execution environment definition** (devices, timing, transport), which
  supplies the physical layer the language deliberately omits,

and produces an **execution plan** (what runs where and when).

Several workflows may be planned **together** against one environment, as separate
**jobs** in a single solve (§6.11). They then compete for the same machines and draw
on the same consumable stocks, so a refill that neither needs on its own is planned
once for both. Jobs differ in when they may start (`release`) and in what an earlier
solve promised them (`bound`, which is the whole of the priority guarantee); what they
do not have is an objective of their own — what is minimised is stated once for the
document (§4.8).

It also supports **replanning**: given the workflows, an environment, and an
**execution status** describing what has happened so far, it produces an updated
plan for the remaining work.

## 2. Supported v0 subset

The scheduler targets a subset of v0. The following are **out of scope** for the
initial versions:

- **An atomic process with an Object-bearing Array port** — each element is an
  Object on a spot of its own, and a mode maps a port to one spot; traverse the
  Array with a `map` / `fold` instead.
- **Contracts / constraints** — a graph-time and runtime verification concern,
  ignored here.

In scope:

- Core dataflow: atomic and composite processes, node invocation bindings, ports,
  linear Object tracking, and the atomic `objects` section
  (`map` / `consume` / `create` / `transform`).
- **`map` and `fold` nodes** (`node_map`, `node_fold`) — expanded into their
  invocations before planning, so the schedulable graph is still a static DAG.
  Invocation `i` of a node `N` is under the node path `N, i` (§6.3). How many
  invocations there are — L, the common length of the node's `each` sources — has
  to be known before the run: from an Array of Objects at the boundary (as many
  elements as its `interface` binding lists spots, §6.8), from a Pure Data Array at
  the boundary whose length `expansion` states (§6.13), from a literal, or from
  another `map` / `fold`'s output. An `each` source whose length is a value only the
  run has — an atomic's output, a Pure Data entry input with no stated length — is
  planned at the L the others give and left for the runner to check, and known lengths
  that differ are refused (`each_length_mismatch`). An inner Array of a nested entry
  input has the length `expansion` states for it (`index`, §6.13); an entry input with
  no stated length alone gives no L (`array_length_unknown`). A traversal whose every
  `each` source is a value made during the run -- an atomic's output, or what a region
  decided during the run hands on -- has its L decided during the run (design.md D70):
  it is planned at the L the run has stated (§6.13) and until then at **one**, assumed;
  nothing of it starts before those values exist, whichever L is planned, as nothing of
  a branch starts before its condition does; the plan marks the wait with a
  `decision` (§6.14); and one invocation more is checked without a solve (§9.3). A
  traversal over what such a one gathered has the same L and waits for the same. A
  `fold` of that kind hands each carried Object on through a holding gate of its own
  (§6.15) and keeps its last invocation's spots until it does (§6.16), so what follows
  is in the same place however many invocations there turn out to be, none included.
  An Array of Objects such a traversal makes is a final output only unbound
  (`interface_shape_mismatch` if `interface.outputs` lists its spots). A `map`'s invocations are independent and ordered by
  nothing; a `fold`'s are ordered by its carry alone — invocation `i + 1` reads
  invocation `i`'s carry outputs — so the parts of one invocation that do not read
  the carry are not held back by the previous one. The same workflow with a longer
  list is a different graph, with a different fingerprint (§6.11).
- **`branch` nodes whose arm is known before the run** (`node_branch`) — expanded
  with that one arm, as though the branch node invoked the arm's process: an atomic
  arm is the activity at the branch's own path `P`, a composite arm's body is under
  `P` (§6.3), and an implicit `else` passes its Object arguments through untouched.
  The node exposes what v0 20.1 / 20.3 say: its `common` outputs, or by default the
  Object-bearing ones. Which arm is read off the condition's source: a literal decides
  it here; an entry input -- or one element of one, for a branch inside a `map` -- is
  a value only the run has, which states the arm in `expansion.arms` (§6.13). Every
  branch the expansion reaches has to be decided this way (`branch_arm_unknown`); one
  inside an arm not taken does not occur and needs nothing. A different arm is a
  different graph, with a different fingerprint.
- **`branch` nodes whose condition is produced during the run** — a value an atomic
  makes. Its arm is the one the run states in `expansion.arms` once the value exists
  (§6.13), and until then the one the scheduler **assumes**, which is `then`. Either
  way nothing of the branch starts before the condition exists: every activity of the
  arm and every move into the arm waits for the end of the condition's producer
  (§4.5). Everything the branch hands on -- what its arm made, and an argument it
  returns untouched alike -- leaves through one of its **gates** (§6.15), which start
  only after that producer has ended, so whatever reads past the branch waits for its
  decision by reading from a gate. The gates are part of the branch's shape whichever
  arm is expanded and whether or not the arm is stated yet, so a decision changes what
  is in the arm and never what surrounds it. The plan marks each branch still waiting
  with a `decision` (§6.14). The arm not planned is not solved; it is checked without
  a solve instead (§9.3, `arm_unplannable`).
- **`do_while` nodes** (`node_do_while`) — expanded invocation by invocation, as a
  `fold` is: invocation `i` of a loop `L` is under `L, i` (§6.3), with the node's
  `bind` values and the carry -- the node's `carry` bindings first, then the previous
  invocation's carry outputs. How many invocations there are is what the conditions
  decide so far: a literal condition decides here (`true` runs to a literal
  `max_iterations`); one the run has stated in `expansion.loops` (§6.13); and one
  settled only during the run is **assumed to end the loop** at the invocation it is
  in, the loop growing by one each time the run says it goes on. Nothing of the next
  invocation starts before an invocation's condition is settled (§4.5). Where the
  condition is settled only during the run, the loop has gates (§6.15): at the end of
  every invocation each carried Object is moved into a holding gate of that
  invocation, `[L, i, "@out", port]`, which waits for the invocation's condition -- the
  next invocation takes it from there, and so does what follows the loop -- and every
  Pure Data output (carried, collected, and `exhausted`) leaves through a gate of the
  loop's own, `[L, "@out", port]`, after the last condition. An invocation's own work
  runs before its condition is known, so an Object it made could otherwise leave for
  what follows. The plan marks the pending end with a `decision` (§6.14). Going on is
  not solved; it is checked, one invocation more, without a solve (§9.3). `exhausted`
  (v0 19.3) is the node's own value, read at the node's path `[L]`, which the run
  records. A count no condition settles and nothing states -- an entry input's, or a
  literal `true` up to a `max_iterations` that is not a literal -- is
  `loop_count_unknown`.
- **What a condition waits for.** A branch's or a loop's condition is settled when
  what it is read from has been made: an activity's output once that activity ends --
  and what a branch or loop not yet decided hands on once it has come out of that
  region's gate, which is after its decision. Nothing is carried on the value to say
  so: the value's producer *is* the gate (§6.15).
- **`python_script_processes`** — per v0 §22.1 these are Pure Data only (no
  Object-bearing ports, no `objects` section). They are treated as opaque
  Pure Data atomic steps: they take time but occupy no spot and are not
  transported. Their code is not executed by the scheduler.

### 2.1 What is guaranteed for regions decided during the run

A **region decided during the run** is a `branch` whose condition is produced during
the run, a `do_while` whose condition is settled only during the run, or a `map` /
`fold` whose length is a value made during the run (above). It is planned on its
assumed outcome with what every other outcome may need kept for it (§6.16) -- a map's
added invocations need nothing kept, going after everything -- and its other outcomes
are checked without a solve (§9.3).

- **First plan.** The solver plans it; so does the constructed planner, from an order
  of the work with the regions' spots kept (§6.16), and where the solver comes back
  without a proof the constructed plan is offered instead (§4.9). Where no such order exists the plan
  is refused before the solve (`reservation_deadlocked`, §10.4); where the search for one
  is stopped at its bound nothing is claimed.
- **Replan.** Where only durations moved, a branch was decided on either arm, a loop
  went on one invocation more, or a traversal's length was counted (D70), the previous
  plan with what the decision changed put in is a schedule (§4.9), so a replan of those
  always has a plan.
- **Not guaranteed** (planned by the solver, without that guarantee): a replan after
  the shape changed otherwise -- a machine out of service or back, a job arriving or
  leaving -- or with a planned chain (§6.4.1) still under way; the loop's stocks beyond
  one invocation more (`loop_stock_unchecked`).
- **Candidates.** What a branch may keep is its local plan and that plan carried over
  machines the region cannot tell apart, at most eight (§9.3). Another way through that
  is not such a copy is not a candidate, so a plan that needs one is refused as though
  none existed.

## 3. Inputs and outputs

| Artifact | Role | Nature |
| --- | --- | --- |
| ofplang workflow YAML | The logical DAG (what to do; data / Object flow). Several may be given, planned together against one environment as separate **jobs** (§6.11) | Logical, invariant |
| Execution environment YAML (§5) | Where / how long (capabilities, durations, transport, stocks a device can hold) | Physical, static, reusable |
| Execution document YAML (§6) | Input carrying the `interface` boundary constraint and the `inventories` starting levels and, on a replan, the prior status; also the output plan | Planning constraint / dynamic / result |

An execution document (§6) is the shared shape used for both the scheduler's
**input** (the `interface` boundary spots and the `inventories` starting levels,
plus the prior status on a replan) and its **output** (the plan). A document with
`now` is a replanning input; without `now` it is an initial-plan input (typically
carrying only `interface` and `inventories`).

Where the workflow's boundary Object-bearing material sits — the entry inputs'
start positions and the final outputs' delivery positions — is a **planning
constraint**, not run state: it is the boundary analog of an interior arc (an
interior Object-bearing port is constrained by its arc's transport; a boundary
port has no such arc, so `interface` supplies the equivalent). It is given in the
`interface` section of the execution document (§6.8), supplied for the initial
plan and carried through replans, not in the environment definition.

The consumable resource levels a run **starts** with (§6.10) sit there for the same
reason: how much stock is on hand is a property of the run, not of the machine, so
the environment declares only each resource's `capacity` (§5.2). Levels at any later
moment are derived from the history rather than supplied (§4.7.2), which is what
keeps the environment definition free of anything that changes as a run proceeds.

**The scheduler does not read values.** A Pure Data value — a temperature, a label —
orders work but occupies nothing, so no plan depends on what it is; the workflow's
values are the run's, and the scheduler is never given them. What a plan can depend
on is the **shape** a value gives the workflow: a `map` over a list of labels is as
many invocations as there are labels. That much, and no more, is given in the
`expansion` section of the execution document (§6.13) — the length, not the labels —
written by the run from the values it holds, and carried through replans so the same
workflow expands the same way each time.

## 4. Scheduling model

### 4.1 Time

Time is measured in non-negative integers. The granularity and meaning of one
unit come from the environment definition (`time.unit`).

### 4.2 What is scheduled

The scheduled units are **activities**, each with a start and an end. There are
three kinds: a **processing** activity for each atomic process invocation (composite
processes are structural and expand into their atomic invocations), a **transport**
activity for each Object-bearing arc (§4.5), and a **replenishment** activity
refilling a device's consumable resources (§4.7.1). Transport activities may be
joined by **relay** activities where a move is re-routed (§6.4.1), and a region
decided only during the run hands on what it makes through **gates** (§6.15):
zero-length activities the plan places like any other and nothing runs. While such a
region is open, the plan keeps the spots it may yet need for it (a **reservation**,
§6.16).

The first two come from the workflow — one per atomic node, one per Object-bearing
arc — so how many there are is fixed before scheduling begins. Replenishments do
not: the scheduler decides how many to run, which is why they alone are identified
by an explicit `id` rather than by the node or arc they serve (§6.9).

### 4.3 Object-bearing values vs Pure Data

The v0 distinction between Object-bearing and Pure Data ports drives the physical
model:

| Port kind | Spot | Transport | Meaning |
| --- | --- | --- | --- |
| Object-bearing | Occupies a spot | Transported between spots | Physical material |
| Pure Data | None | None | Information; produces a dependency (ordering) only |

A port's kind is its **declared type** (v0 §5.2): a type with an Object slot is
Object-bearing, any other is Pure Data. It is never read off the binding section a
node writes the port under. v0 §11 pairs the two — `state` for Object-bearing ports,
`bind` for Pure Data — but a document whose section disagrees with its port is one to
diagnose before scheduling, not one to plan by the section: a Pure Data value written
under `state` is still Pure Data here, with no spot and no transport.

### 4.4 Devices and spots (the exclusive resources)

Both **devices** and **spots** are exclusive resources; the model applies
mutual-exclusion to each.

A **spot** is a holding/processing position on a device. A spot holds at most one
item at a time: the intervals that occupy a spot may not overlap. Material simply
resting in a spot occupies that spot and nothing else.

A **device** is a machine that owns spots and carries out work. A device is
occupied only while one of its spots is being **accessed** by an activity — a
processing activity over its `[start, end]`, or a transport picking up from or
dropping off at a spot over the transport interval (§4.5). Idle material resting in
a spot does **not** occupy the device. A device permits at most one access at a
time: activities that occupy a device may not overlap.

Consequently one device may own several spots and hold several items at once (e.g.
a storage hotel, or an incubator with several plate positions) — the items merely
occupy their spots. What a device cannot do is *access* two spots at once: two
activities that touch the same device are serialised.

- A processing activity occupies its device(s) (see §4.4.1) and the spots bound to
  its Object-bearing input and output ports over `[start, end]`.
- Spot occupation can extend **beyond** an activity's own interval — material waits
  in a spot before and after transport (§4.5) — while the device is free during
  that wait.

#### 4.4.1 Multi-device activities

An activity may occupy **more than one device** at once (e.g. a transport activity
occupies its source device, its destination device, and a transporter; §4.5). A
processing mode may therefore declare more than one device (§5.5). Each occupied
device is subject to the same non-overlap rule.

#### 4.4.2 Holding without accessing

Some work is a device **holding** material rather than accessing it: a plate resting
in a refrigerator held at a fixed temperature, a rack waiting in a storage hotel.
The material occupies a spot for the whole of it and the step takes real time, but
the machine does nothing meanwhile — it is free for something else to access.

A processing mode may therefore declare `device_access: false` (§5.5). Such a mode
binds its spots exactly as any other and has a positive duration, but occupies **no
device**: its interval enters no device's non-overlap constraint. Its device set is
the empty one a boundary node has (§6.8), reached by a mode that still names the
device owning its spots — which is what says *where* the material rests, and what
makes the mode unavailable while that device is out of service.

Putting the material in and taking it out are not lost. They are transport
activities, and a transport occupies the source and destination devices over its own
interval (§4.5). What a non-accessing mode drops is the occupation of the device
*while the material rests there*, and nothing else.

A non-accessing mode may **not** consume resources (§4.7). Everything §4.7 concludes
about a stock rests on every activity that touches it occupying the device holding
it, so a draw taken without that occupation would leave that stock's events
unordered. The environment definition refuses it (§5.5, §10.2).

### 4.5 Transport

Each **Object-bearing arc** (an Object flowing from one activity's output to
another's input) generates one **transport activity**. Pure Data arcs generate a
dependency only, no transport.

A transport activity from source spot `p` to destination spot `q`, with
transport start `a` and end `b`, source activity end `e_i`, and destination
activity start `s_j`:

- selects one **transporter** capable of moving `p → q`, or **no transporter** if
  the route needs none (§5.4) — a device shifting material between its own spots, a
  chute, a conveyor: something the move needs nothing else to perform;
- has duration `d(transporter, p, q)` (see §5), so `b = a + d`;
- occupies:
  - the **source spot** over `[e_i, b]` — material stays in the source spot from
    the moment the source activity finishes until it has been transported away;
  - the **destination spot** over `[a, s_j]` — reserved from the start of
    transport until the destination activity begins;
  - the **source device**, the **destination device**, and the **transporter**
    (all devices, §4.4 / §4.6) over `[a, b]` — the transporter is busy for the
    whole move, and accessing the source and destination spots occupies their
    devices for that interval. A move that needs no transporter occupies the two
    devices exactly as above and no transporter; nothing else about it differs.
- If `p == q` the two spot intervals collapse to `[e_i, s_j]` and the duration is
  zero.

(This three-device occupation is the conservative formulation of ofp-scheduler's
final model; a looser alternative would occupy only the transporter.)

Ordering: `a >= e_i` and `s_j >= b`. A move that enters a `branch` or `do_while` whose
condition is produced during the run from outside -- into its arm, or into one of its
gates (§6.15) -- also waits for that condition (§2): `a >= e_k`, `k` the activity
producing it. So does every activity of the branch's arm, and every gate, as a
dependency (`s_j >= e_k`). What leaves the region leaves from a gate, so it waits
through the gate. Which moves wait is read off the structure, once, never carried on
values. A move that has already happened is history and is not held to it.

**Relay (transport junction).** A single arc's Object may be moved in more than
one leg — delivered to an intermediate spot by one transport, then picked up from
there by the next. A **relay** is the junction between two consecutive transports:
an instantaneous (zero-duration) point that occupies one spot and marks that the
Object has arrived there and is available for the next leg. It carries no
processing; it exists only so that consecutive transports can be described (a
transport connects a producing point to a consuming point, and a relay is such a
point that is neither a source nor a final consumer). This is a general feature of
the model, independent of why a multi-leg move arises. Two things give rise to one:

- **Reach.** An arc whose endpoint spots are further apart than a single move is
  carried in as many legs as the shortest chain of moves between them takes — a
  device the transporter reaches at one position only, a plate that has to cross a
  hand-off station. How many legs are permitted is the scheduler's to offer (§9.3);
  only chains of the **fewest possible moves** are, so a pair of spots one move
  apart is never sent round by way of somewhere else, whatever that would cost.
- **Re-routing.** Replanning may re-route an Object whose transport has already
  committed its arrival spot; the committed leg stands and the rest is planned from
  where it arrived (§9.3 / FORMULATION §9).

### 4.6 Transporters

A transporter is an **individual** device with its own id, exclusive like any
device: the transport activities assigned to a given transporter may not overlap
in time (one move at a time per transporter). Multiple transporters are multiple
distinct ids, and each transport activity is assigned to one of them.

- Any number of transporters is supported. Each is exclusive, so transports on the
  **same** transporter serialise, while transports on **different** transporters
  may run concurrently. One transporter is the special case where all transports
  serialise.
- The transporter's position and any empty-travel (repositioning) time are **not**
  modelled. Transport duration depends only on the chosen transporter and the
  source/destination spot pair.
- A transport is **not** obliged to have a transporter. A route the environment
  declares with none (§5.4) is performed by no transporter at all: it still occupies
  its source and destination devices (§4.5), so moves through the same machine
  serialise on that machine, but it enters no transporter's exclusion. This is how a
  device that shifts material between its own spots is described — the device is not
  a transporter, and inventing one for it would make an exclusive machine out of
  something that is not there.

### 4.7 Device-local consumable resources

A device may hold **consumable resources** — reagent, pipette tips, buffer — as
non-negative integer quantities. A resource is not Object-bearing material: it
occupies no spot, is never transported, and carries no identity. It is a level
that falls when work consumes it and rises when a replenishment refills it.

- Resources are **device-local**. A resource name is scoped to its device and the
  globally unique resource id is the qualified form `<device>.<resource>` (§8.2).
  Two devices that each hold `reagent` hold two independent stocks; v0 defines no
  resource shared across devices.
- Each resource has a **capacity**, the largest level its device can hold (§5.2).
- A processing mode declares what it **consumes** (§5.5). The whole amount is taken
  at the activity's **start**; consumption spread over the activity is not modelled.
  Transport, relay and replenishment activities consume nothing.
- A **replenishment** activity refills one device; its effect lands in a single step
  at the activity's **end**.
- At every one of those points, each resource's level must stay within
  `[0, capacity]`.

Because a device is exclusive (§4.4) and every activity that touches a device's
resources occupies that device, the events on one `<device>.<resource>` are ordered
in time: no two of them can coincide except where one activity's end meets another's
start.

At such a shared instant, **the completion is applied before the start**. This is
not a rule about resources: it is how a shared instant works throughout the model.
A spot hand-off reads the same way — the producing activity ends and releases the
spot, then the consuming one begins and takes it, and the two touch without
overlapping (§4.4, §4.5). A replenishment's effect landing at its `end` and a
draw taken at another activity's `start` are the resource-level instance of it, so
a refill that ends exactly when the work it feeds begins does feed it.

**Each of those changes is a point at which the level is checked.** Applying the
completion gives a level, and it must lie within `[0, capacity]`; applying the
start gives another, and so must that. There is no netting: a refill that would
take a stock past its capacity is not excused by a draw at the same instant. The
level a refill leaves behind is what the device is holding when the refill
finishes — it has to fit in the device, whatever happens next. Likewise a draw may
not take a stock below zero even if a refill lands later in the same instant, which
is exactly what "the completion first" gives it.

So at an instant carrying both, a refill fills to `capacity` from the level it
finds *before* the draw, and the draw is then taken from what that leaves.

#### 4.7.1 Replenishment activities

A replenishment activity occupies **two machines** for its whole interval: the
device being refilled and the **replenisher** performing the refill (§5.6). This is
an ordinary multi-device activity (§4.4.1) and no new exclusion rule applies. It
occupies **no spot** and moves no Object, so material may rest in the device's spots
while it is refilled.

Replenishments are not derived from the workflow. The scheduler decides how many to
run and when, so unlike a processing or transport activity there is no node or arc a
replenishment corresponds to — which is why it is the one activity kind identified
by an explicit `id` (§6.9). A replenishment may be scheduled well ahead of the work
that needs it; refilling early is allowed.

A **planned** replenishment fills every resource declared on its device to that
resource's `capacity`. The amount added is therefore derived, not chosen: v0 does
not select refill quantities, so a plan never depends on how much of a refill was
"worth" doing. "To capacity" is measured at the moment the refill completes (§4.7), before any
draw sharing that instant is taken: the amount added is `capacity` minus the level
it finds. A refill completing onto a stock that is already full therefore adds
nothing at all, and is not worth scheduling — it would hold two machines and change
no level. A
replenishment that is already running or finished is different — its reported
`amounts` are what actually went in, which need not reach capacity (§6.9).

Filling to capacity is also what bounds the search: one refill per consuming
activity then suffices for any schedule that is possible at all, so the scheduler
considers at most one candidate replenishment per (consuming activity, device) pair.
For that bound to hold, no single mode may consume more of a resource than its
device's capacity — an environment that says otherwise describes work that cannot
run however it is arranged, and is rejected (`consumption_exceeds_capacity`, §10.2).

#### 4.7.2 Levels are derived from a stated moment and the history since

A resource's level at a given moment is **derived**, never reported as a current
reading of every stock. The execution document states the levels as of **one
moment** (`inventories.levels` and `at`, §6.10) and the scheduler replays the
history from there: every started processing activity has already taken its
`consumption`, and every finished replenishment has already added its `amounts`. A
replenishment that is still running has not landed yet — it is a fixed increase at
its end.

**Which events the replay applies** follows from §4.7's ordering of a shared instant.
The stated levels are the levels *between* the two phases of the moment `at`: after
the refills that land at `at`, before the draws that begin at `at`. So a refill
ending at `at` is already in them and is not applied again; a draw beginning at `at`
is not, and is. Nothing before that point is replayed at all. The default moment is
the start of the run, where the distinction is vacuous: a draw cannot begin before the
run does, and a refill cannot end there, its duration being positive (§5.7).

This is the rule of §6.5 applied to inventory: a value the activities already
determine is not carried separately. It also forces one thing on the history. A
replan may be triggered by removing from the environment the very mode a completed
activity used, and §7 says such an activity is never re-read against the current
environment — so a started activity must carry enough of its own assignment to be
interpreted without it. A processing activity therefore echoes its `consumption`
(§6.3), and a finished replenishment must report its `amounts` (§6.9).

Two consequences follow, both about `at` rather than about the whole run. The
history must be **complete since `at`**: a status that drops an activity which
started at or after that moment cannot reproduce the levels. History from *before*
it may be dropped freely — that is what stating a later moment is for, and it is how
a job that leaves takes its own history with it without taking the stock it drew
(§6.11).

And an inventory change that no activity accounts for — a manual top-up, a spill, an
evaporated stock — **is** expressible: state the level it left behind and the moment
it was true, and the replay begins there. What v0 has no way to say is *what
happened*; the level is a fact the document can carry, the reason is not. Nothing
checks such a level against the history it supersedes, because there is nothing to
check it against: the claim is precisely that the history no longer accounts for the
stock. A level above `capacity` is still refused (§9.3), that being a fact about the
device rather than about the run.

#### 4.7.3 Disabling resources

The whole resource model can be switched off. It is then treated the way v0
features this scheduler does not implement are treated (§2): the declarations are
still checked for shape, but nothing is applied — no consumption, no capacity, no
replenishment activity, and the `replenishment_count` objective stage is dropped.

Switching off is **total**, and that is a bargain rather than a free choice: the
execution-layer checks over resources do not run either, so a document that names a
device no environment declares, or a level above its capacity, is simply not looked
at. What is switched off is not checked.

Nothing the scheduler *adds* to a plan then betrays that resources were declared: no
replenishment activity, no `consumption` echo (§6.3), and the scalar objective form.
A resource-bearing environment can therefore drive a consumer that knows nothing of
resources — although that consumer has to ask for it, so this is only available where
the caller passes the switch. What the caller itself supplied is still echoed:
`inventories` round-trips like any other planning input (§6.10), since dropping it
would lose it from the document rather than leave the plan unmarked.

Switching resources off never makes a schedule harder to find: the disabled model is
a relaxation of the enabled one. Started replenishment activities in a replanning
input are still read and echoed, because they are historical fact (§7); they are
simply not used to compute anything.

### 4.8 Objective

The objective is a sequence of **stages** minimised lexicographically: the first
stage is minimised, then the second subject to the first's optimum, and so on. v0
defines three stages.

- `makespan` — the time at which the last activity ends. Every activity counts,
  replenishments included, so a refill can never be parked after the work.
- `replenishment_count` — how many replenishment activities the plan contains.
- `completion_time_sum` — the sum over the jobs of a joint plan (§6.11) of when each
  one's own work ends, which is when its output arrives rather than whatever is done
  with it afterwards (§6.11). Refills are not part of any job's completion, since a
  single refill commonly serves several; `makespan` is what keeps one from being parked
  after the work, which is why the two sit together in the default below. On a document
  with one workflow the sum is that one run's completion.

`makespan` alone stays the common case and may be written as a bare scalar (§6.1).
When the objective is omitted the default depends on how many jobs there are:
`[makespan, replenishment_count]` for one, and
`[completion_time_sum, makespan, replenishment_count]` for a joint plan (§6.11).
Wherever replenishment is not in play `replenishment_count` is identically zero and the
first is equivalent to `[makespan]`.

The default varies because minimising the makespan alone says nothing about *which*
job finishes when — with one workflow there is nothing for the sum to trade off, and
adding it would change what an existing plan means. **Only the default varies**: a
`kind` the document states is honoured as written, whatever the job count.

None of this affects the priority guarantee, which is a constraint (§6.11) and not an
objective: what is minimised can change freely without weakening it.

Minimising the number of replenishments matters as soon as replenishment is enabled.
A refill that delays nothing is otherwise free, so without this stage a plan may
carry refills that serve no purpose.

The objective is declared in the execution document (§6.1), and only there. An
environment that declares one is rejected (`objective_in_environment`, §10.2); it
was the other declaration site until 0.2.1. There is no command-line override.

### 4.9 Replanning

Replanning takes the workflow, the environment, and an execution status, and
produces an updated plan for the remaining work. Completed and running activities
are fixed to their actual times and assignments; unstarted activities are
re-optimised. Durations are otherwise deterministic, though a replan may supply
revised estimates.

**What a replan can count on when only durations moved.** A plan that was a
schedule stays one when some of its work takes longer: shift what is left later,
keeping the order in which it used every spot, and nothing collides that did not
collide before (no constraint here bounds a time from above except a job's promise,
§6.11, which is relaxed rather than broken). So when the document is the stamped plan
being replaced (§7) and its still-pending entries cover the remaining work exactly
-- every pending activity in a mode it names, every pending leg on a route it took,
nothing pending that it does not mention -- that order is a schedule known to exist.
Laid out again it keeps every undecided region's window in its place too (§6.16).

**And when a decision changed a region** (design.md D67). The two decisions a run
meets most change the shape that plan was made for: a branch decided during the run on
the arm not assumed, and a `do_while` going on one invocation more. The plan still
covers everything outside that region, and what the region needs was kept free for it
(§6.16): the outcome decided was planned locally on the candidate the plan kept, and a
loop's next invocation runs the modes of the last one on the spots the loop kept. So
the order is still a schedule once the region's new work is put in it -- in those
modes, at the moment of the decision, after any Object a started activity left on one
of its spots has gone, and before what came after the region's window. A `map`
invocation more over what a loop that went on collected goes after everything. The
candidate is found again by planning the branch locally on the expansion before its
decision and matching the modes the plan gave its assumed outcome; where none matches
(the environment or the scheduler changed since that plan), nothing is spliced.

These orders are used in three places, and in none of them do they change a plan that
was already coming out:

- the constructed planner (`planner: greedy`, see the README) lays them out over
  the history when its own forward passes find nothing;
- the solver is handed the schedule they give as its starting point, the
  reservations kept;
- a replan the solver comes back from with nothing within its budget (`unknown`) is
  handed that constructed plan instead, read back against the constraints like every
  constructed plan, with `plan_constructed_after_solver` (§10.4); so is one it comes
  back from within its budget with an answer it has not proved and the constructed plan
  beats by the plan's objective (a tie is the solver's, and a constructed plan that
  breaks a promise never replaces one that keeps it). A promise the constructed plan
  cannot keep is relaxed and re-derived (`job_bound_relaxed`).

A **first** plan is treated alike (design.md D68, A2): a schedule is better than none.
Where the solver comes back without a proof -- nothing within its budget, or an answer
the constructed plan beats -- the constructed planner's schedule is offered instead,
read back the same way and with the same warning. It is built only after the solve,
not handed to it: as a starting point it made the search worse, not better. Where
nothing can be built either, the plan is still `unknown`; a proof of `infeasible` is
never second-guessed. The construction adds its own time to the solver's budget --
about a second on the largest instances measured (RNA-seq, five jobs).

Nothing is claimed where the shape changed otherwise -- a machine went out of service
or came back, a job arrived -- since the previous order does not cover the instance
then. Planned chains (§6.4.1) are not read back yet either, and the refills are outside
the claim (`construct` places them afterwards).

## 5. Execution environment definition schema

The execution environment definition is a YAML document with the following
top-level sections. `time`, `devices`, and `processes` are required; `transporters`,
`transports`, `replenishers`, and `replenishments` are optional
(`transporters` / `transports` may be omitted when the workflow has no
Object-bearing arcs; `replenishers` / `replenishments` when nothing is refilled).
Durations are YAML integers. `objective` is **not** a section here: it says how a
run is to be optimised, which belongs to the execution document (§6.1). It was read
here until 0.2.1 and is now rejected (`objective_in_environment`, §10.2).

### 5.1 `time`

- `unit` — the meaning of one time unit (e.g. `second`, `minute`). Times are
  non-negative integers at this granularity.

### 5.2 `devices`

A non-empty list of devices. Each device is an exclusive resource (§4.4) and groups
spots.

- `id` — unique device id.
- `spots` (optional) — a list of spot names belonging to this device; may be
  empty, and may be omitted entirely (equivalent to an empty list — a device that
  is an exclusive resource but names no spot, occupied only via a mode's
  `devices`). A spot name is unique **within its device**; the globally unique
  spot id is the qualified form `<device>.<spot>` (see §8). Because neither part
  contains a `.`, the qualified form parses unambiguously.
- `resources` (optional) — the consumable resources this device holds (§4.7), as a
  mapping from resource name to its definition. A resource name is unique **within
  its device**; the globally unique resource id is the qualified form
  `<device>.<resource>` (§8.2). Omitting the section means the device holds no
  consumable resource. Each definition is a mapping with one key:
  - `capacity` — the largest level this device can hold of that resource, a
    **positive** YAML integer. There is no `initial` here: what the device holds at
    the start of a run is not a property of the device but of the run, and is given
    in the execution document (`inventories.levels`, §6.10).

### 5.3 `transporters`

A list of transporters (§4.6). Each entry is an individual transporter:

- `id` — unique transporter id.

One or more transporters may be listed; each transport is assigned to one of them
(§4.6), except one whose route needs no transporter (§5.4). A single-transporter
list is allowed and serialises all transports.

### 5.4 `transports`

The transport-duration table, keyed by `(transporter, from_spot, to_spot)`:

- `transporter` — a defined transporter id, or **`null`** for a route that needs
  no transporter (§4.6). The key is **required**: writing null is how an
  environment says "nothing carries this", and a missing key is an error rather
  than the same statement, so that a forgotten transporter cannot quietly declare a
  route that occupies none.
- `from` — source spot, a defined spot in qualified form `<device>.<spot>` (§8).
- `to` — destination spot, a defined spot in qualified form `<device>.<spot>` (§8).
- `duration` — a non-negative integer, in `time.unit`.

Semantics:

- A missing `(transporter, from, to)` entry means that transporter **cannot**
  perform that move (reachability is expressed by presence in the table). Each
  required move must be performable by at least one transporter, or by a
  transporter-less route.
- Same-spot moves (`from == to`) are treated as duration `0` and may be omitted.
  **No transporter performs one**, whatever the table says: a hand-off within one
  spot is a physical no-op, so it is served by exactly one route, which carries no
  transporter and enters no transporter's exclusion (§4.6) — the same route an
  environment that declares no transporters at all gets. It still occupies the
  device its spot belongs to, like any other move (§4.5), and the plan omits its
  `transporter` field accordingly (§6.4). A consequence worth knowing: a same-spot
  entry with a non-zero `duration` cannot be expressed — it reads as `0` either
  way.

### 5.5 `processes`

Execution capability, keyed by the **atomic process definition name** used in the
workflow. Capability is attached per process definition; there is no per-node-
instance override.

Each process has a non-empty list of **modes**. A mode is one way to run the
process:

- `id` — an optional mode id, unique within the process. If omitted it is assigned
  automatically (e.g. by position). The execution plan records the selected mode by
  this id, and replanning fixes a completed/running activity to its mode by id.
- `devices` — a **list** of device ids the mode occupies simultaneously (§4.4.1).
  Usually one device, but a mode may occupy several. **Optional**: a
  Pure-Data-only process (e.g. a `python_script` step) may omit `devices` and
  declare only a `duration`, occupying no device and no spot.
- `device_access` (optional, default `true`) — whether running this mode **accesses**
  the devices it names. `false` says the material merely rests on them (§4.4.2): the
  mode binds its spots as usual, but occupies no device, so anything else may access
  those devices while it runs. The devices stay listed — they own the spots, and a
  mode whose device is out of service is unavailable whether it accesses it or not.
  Constraints, all refused in the environment definition (§10.2): the mode must name
  at least one device (`device_access` on a mode that occupies nothing says nothing),
  must bind at least one spot (a mode that holds neither a device nor a spot is the
  Pure-Data-only case above, written by omitting `devices`), and must not declare
  `consumption` (§4.4.2).
- `duration` — the estimated processing time, an integer in `time.unit`. A mode
  that occupies a device must have a **positive** duration (a real operation is
  never instantaneous), and so must a **non-accessing** mode (`device_access: false`):
  it holds a spot, and material resting somewhere for no time is not a step. A
  **device-less Pure-Data-only mode** (see `devices` above) may have a duration of
  **zero**: it holds no device and no spot, so an instantaneous step is coherent,
  exactly as for a relay or a same-spot transport (§5.4). A negative duration is
  always invalid.
- `input_spots` — a mapping from **Object-bearing** input port name to a spot,
  given in **qualified form** `<device>.<spot>` (§8). The qualified form is
  required because a mode may name more than one device, so a bare local spot name
  would be ambiguous. The device must be one of the mode's `devices`.
- `output_spots` — a mapping from **Object-bearing** output port name to a
  qualified spot. Within one mode, input ports must not share a spot with each
  other and output ports must not share a spot with each other, but an input and
  an output port may share a spot.

- `consumption` (optional) — what running this mode consumes (§4.7), as a mapping
  from a **qualified** resource id `<device>.<resource>` (§8.2) to a **positive**
  YAML integer. The qualified form is required for the same reason `input_spots`
  requires it: a mode may name more than one device, so a bare resource name would
  be ambiguous. Each named device must be one of the mode's `devices`, and each
  named resource must be declared on it. A resource the mode does not name is not
  consumed — a zero is written by leaving the entry out, not by writing `0`. No
  entry may exceed its resource's `capacity` (§4.7.1).

Pure Data ports are not listed in `input_spots` / `output_spots` (they occupy no
spot).

### 5.6 `replenishers`

A list of replenishers (§4.7.1) — whatever performs a refill, be it a liquid
handler, a dispensing station, or a human operator on a schedule. Each entry is an
individual replenisher:

- `id` — unique replenisher id.

A replenisher is a **machine** in the sense of §8.2: like a device or a
transporter, it is exclusive (the replenishments assigned to one may not overlap)
and is taken out of service by id alone, so no two machines of any kind may share
an id.

Omitting the section is equivalent to an empty list, and an empty list is allowed.
An environment with resources but no replenisher is a deliberate configuration, not
an error: it describes stocks that are consumed and never refilled within the
schedule — for instance because an operator tops them up outside it. Such a run is
simply infeasible once a stock would go negative.

### 5.7 `replenishments`

The replenishment capability table, keyed by `(replenisher, device)`:

- `replenisher` — a defined replenisher id.
- `device` — a defined device id, which must declare `resources` (§5.2).
- `duration` — a **positive** integer, in `time.unit`. A refill is real work, so
  zero is not allowed — the same rule a device-occupying processing mode follows
  (§5.5).

Semantics:

- A missing `(replenisher, device)` entry means that replenisher **cannot** refill
  that device: reachability is expressed by presence in the table, exactly as for
  `transports` (§5.4).
- Unlike a transport, a refill is never *required*. A device no replenisher can
  reach is not an error; it is a device whose stocks only fall.
- The duration does not depend on which resources are refilled or by how much. One
  visit refills the device.

### 5.8 `objective` — removed

The objective is declared in the **execution document** (§6.1), and nowhere else.
It says how *this run* is to be optimised, which is a property of the run and not
of the lab — the same reason `interface` and `inventories` live there. An
environment describes equipment, and equipment has no opinion about what a schedule
should be good at.

An environment declaring `objective` is rejected with `objective_in_environment`
(§10.2) — a code of its own rather than `unknown_key`, so the message can say where
the section went. Its shape is not checked: there is no point reporting a malformed
stage list in a section nothing reads. This section number is kept rather than
reused, so a reference to §5.8 from an older document still lands here.

The stage vocabulary and the default are in §6.1.

### 5.9 Example

```yaml
time:
  unit: second

devices:                              # ids use [A-Za-z_][A-Za-z0-9_]* (no hyphens)
  - id: incubator_0
    spots: [slot_0, slot_1]           # two plate positions on one device
  - id: reader_0
    spots: [stage]
    resources:                        # consumable stock held by this device
      dye: { capacity: 20 }           # capacity only; the starting level is §6.10
  - id: hotel_0                       # storage / buffer
    spots: [h0, h1]

transporters:
  - id: arm_0
  - id: arm_1

replenishers:
  - id: dispenser_0

replenishments:  # a missing (replenisher, device) pair means "cannot refill it"
  - { replenisher: dispenser_0, device: reader_0, duration: 30 }

transports:  # from/to are qualified <device>.<spot>
  - { transporter: arm_0, from: incubator_0.slot_0, to: reader_0.stage, duration: 20 }
  - { transporter: arm_1, from: incubator_0.slot_0, to: reader_0.stage, duration: 15 }  # arm_1 is faster
  - { transporter: arm_0, from: reader_0.stage,     to: hotel_0.h0,     duration: 25 }
  # no arm_1 entry for reader_0.stage -> hotel_0.h0, so arm_1 cannot make that move

processes:
  heat_sample:                        # keyed by the v0 process definition name
    modes:
      - id: fast
        devices: [incubator_0]        # a list; may name several devices
        duration: 60
        input_spots:  { plate: incubator_0.slot_0 }   # qualified <device>.<spot>
        output_spots: { plate: incubator_0.slot_0 }
  measure_od:
    modes:
      - devices: [reader_0]           # no id -> auto-assigned (e.g. "0")
        duration: 45
        input_spots:  { plate: reader_0.stage }
        output_spots: { plate: reader_0.stage }
        consumption:  { reader_0.dye: 4 }   # qualified <device>.<resource>
  compute_mean:                       # Pure Data only -> duration only
    modes:
      - id: mean_v1
        duration: 5
```

## 6. Execution document (plan and status)

The scheduler's output (an **execution plan**) and the replanning input (an
**execution status**) share one schema — an *execution document*. A plan and a
status are the same shape filled differently:

- a **plan** carries a solved schedule (every activity `pending`, with its planned
  times and assignments);
- a **status** carries what has happened so far (some activities `completed` or
  `running`, with actual times) and the `now` reference time; boundary material
  positions come from `interface` (§6.8) where it binds them, everything else from
  the activities — including where an unbound final output came to rest, which its
  boundary transport records like any other move.

Fields that appear in only one use are optional. Times are non-negative integers
in `time.unit`.

An activity is **action-first**: its main fields say what is actually done (the
concrete operation and when), and the workflow provenance is carried alongside.
`node` (processing) and `arc` (transport) are **required**: they map an activity to
its workflow position, which is the identity used to line a status up against a
plan (§6.6) and cannot be reconstructed from the other files. The derivable echo
(`devices`, spots) may be omitted — it follows from `process` + `mode` + the
environment.

### 6.1 Top level

- `time` (optional) — echoed from the environment. When present it carries a
  `unit`, required and validated exactly as in the environment (§5.1: a non-empty
  string); a document may omit `time` entirely.
- `now` (optional) — the reference time: the remaining work is scheduled at or
  after it. It is an ordinary parameter, not an initial-vs-replan flag — an initial
  plan is just the degenerate case of `now = 0` with no started activities, so the
  same machinery handles both. `now` may be set with no started activities
  (re-optimise the future before anything starts); a plan output omits it unless it
  was a replan. A document that carries started (`completed` / `running`)
  activities **must** set `now` (§9.3, `status_missing_now`) — history cannot be
  pinned against an absent reference time.
- `occupied` (§6.12) — spots held by something this plan does not otherwise account
  for: material a stopped job left behind. A planning constraint (§3), supplied by
  whoever knows and echoed in the plan output.
- `jobs` (§6.11) — the roster of workflows a **joint plan** covers, as a list of
  entries each carrying an `id`. Present exactly on a joint plan: a document for a
  single workflow has no roster, and no activity in it carries a `job`. Where the
  roster is present every workflow activity **must** name one of its entries (a
  `replenishment` never does, §6.9). The order is the order the jobs were given, is
  preserved, and **is** read: it is the priority order (§6.11). Generated on the
  initial plan from the workflows given, then carried through replans; a replan whose
  given workflows are not the roster's is refused (§9.3, `job_roster_mismatch`).
- `interface` (§6.8) — the boundary spots for the workflow's Object-bearing entry
  inputs and final outputs (a planning constraint, §3). **Required** for every
  Object-bearing entry input; optional per output. Supplied for the initial plan
  and carried through replans; echoed in the plan output.
- `expansion` (§6.13) — what the run's values say about how the workflow expands:
  so far, the lengths of Pure Data Arrays given at the boundary. Written by the run,
  not by the person running it; supplied for the initial plan, carried through
  replans and echoed in the plan output, like `interface`.
- `inventories` (§6.10) — consumable resource levels as of one moment it names (a
  planning constraint, §3, like `interface`). **Required** whenever the resource model is in
  effect (§9.3, `missing_inventories`); forbidden nowhere. Supplied for the initial
  plan and carried through replans unchanged; echoed in the plan output. The one
  replan that does not echo it unchanged is one a job leaves (§6.11), which restates
  the levels as of `now` because the departing history is part of what they were made
  of. With resources disabled (§4.7.3) it is not read — nor restated — but it is
  still echoed: it is the caller's own input, and a plan that dropped it would lose it
  from the document.
- `outcome` (optional) — the solver result: `optimal`, `feasible`, `infeasible`,
  or `unknown` (`unknown` = feasible but optimality unproven, e.g. on timeout).
  Present on a plan; absent on a status input.
- `objective` (optional) — `kind` and, optionally, `value`.

  `kind` is either a single stage name as a scalar, or a list of stage names
  minimised lexicographically; a one-element list means the same as the bare name.
  The defined stage names are `makespan`, `replenishment_count` and
  `completion_time_sum` (§4.8). A list
  must be **non-empty** (an empty one names nothing to minimise) and must **not
  repeat** a stage (a repeat is minimised subject to its own optimum, so it could
  never change the outcome). The order is the caller's: `[replenishment_count,
  makespan]` is a different objective from `[makespan, replenishment_count]`, not a
  malformed one. Omitted, the default depends on the job count (§4.8):
  `[makespan, replenishment_count]` for one workflow — equivalent to `makespan`
  wherever no replenishment can occur — and `[completion_time_sum, makespan,
  replenishment_count]` for a joint plan (§6.11).

  `value` takes the same shape as the `kind` it
  accompanies — a scalar for a scalar `kind`, a list of the achieved stage values in
  the same order for a list. A plan output always carries `value`; a status has no
  value to report, and neither does a plan of an infeasible instance.
  A plan written where no replenishment can occur reports the scalar form, so a plan
  from a resource-free environment is shaped exactly as it always was.

  This section both **declares** and **reports**. `kind` says how this run is to be
  optimised — it belongs here, with the run's other planning inputs, rather than in
  the description of a lab that knows nothing of this run — and `value` reports what
  the solve achieved.

  One consequence follows from their sharing a field, and is worth stating rather
  than discovering. A plan reports the **effective** stages, so a stage that could
  not apply is absent from what it writes; feeding that plan back as the next input
  therefore declares less than the original document did. Within a run this is
  harmless: refill candidates come only from *pending* work, so a stage that has
  dropped out stays dropped, and minimising a count that can only be zero changes
  nothing. It bites only where an environment gains refill capability part-way
  through a run, and the answer there is to say so — restate the objective in the
  document that asks for the replan.
- `activities` (required).
- `meta` (optional) — provenance, e.g. `workflow` and `environment` source
  references.

### 6.2 Activity — common fields

- `kind` (required) — `processing`, `transport`, `relay` (§6.4.1),
  `replenishment` (§6.9), `decision` (§6.14), `gate` (§6.15), or `reservation` (§6.16).
- `job` (optional) — an identifier (§8.1) naming which of several jointly planned
  workflows this activity came from (§6.11). Absent from every plan of a single
  workflow, and from a `replenishment` in any plan. It **scopes** the activity's
  provenance: `node` and `arc` stay relative to that job's workflow, so two jobs
  running the same workflow carry the same paths and are told apart by `job` alone.
- `status` (optional) — `pending`, `running`, `completed`, `failed`, or
  `cancelled`; default `pending`. A plan leaves it out (all activities are
  pending). A status sets `completed` / `running` on the activities that have
  started (and a replan marks a gate it has passed `completed` itself, §6.15). Pending activities are normally omitted from a status, but a replanning
  input **may** carry them (with any planned times): the scheduler ignores every
  `pending` / status-less entry and re-derives that work from the workflow, so a
  prior plan can be fed straight back in as the next replanning input (its future
  is simply re-optimised).
  `failed` and `cancelled` are **terminal** statuses: the activity that ended
  abnormally is `failed`, and work that was never started because of the stop is
  `cancelled`. A terminal status stops the **job** it belongs to (§6.11): that job's
  remaining work is not planned, and it keeps the history it has. A single workflow is
  one job, so a terminal status there stops the whole document, and feeding it to the
  scheduler is `terminal_status_not_replannable` (§9.3) — which is also what a joint
  plan reports once *every* one of its jobs has stopped and there is nothing left to
  plan. A stopped job's unfinished work comes back `cancelled`, as a zero-length
  interval at the moment that job's last still-running activity comes off — `now`
  when nothing of it is in flight, which is every single-workflow case. It is placed
  there rather than at `now` because a job need not stop with nothing running: one
  branch of it can fail while another is still on the machine, and abandoned work put
  at `now` would sit *before* the activity it waits on, which no schedule satisfies.
  Cancelled work holds no spot, no device, and draws no consumption — because it
  never ran, not because its interval is empty.

  What such a job leaves *behind* is not expressed by its activities — a completed
  interval has ended, so the material it put somewhere is invisible. See `occupied`
  (§6.12).
- `start`, `end` (required) — integers in `time.unit`. Planned times on a plan;
  actual times on a `completed` activity; on a `running` activity `start` is
  actual and `end` is the expected finish. On a replan the scheduler does not
  move a running activity's fixed end earlier than `now` (it clamps it up to
  `now + running_task_margin`), so an overrunning task is never fixed to a finish
  in the past (FORMULATION §9).

### 6.3 Processing activity

- `kind: processing`; plus `status` / `start` / `end` (§6.2).
- `process` (required) — the atomic process definition invoked.
- `mode` (required) — the selected mode id (process-local, §5.5; the auto-assigned
  id if the mode had none), resolved against `process`.
- `node` (required) — provenance / identity: the node path, i.e. node ids from the
  entry composite's body down to the atomic node invoked, as a list (e.g.
  `[brew, heat]`); a single-level workflow yields a one-element list.
  - **Iteration index.** Inside a `map` or `fold` node the path says which
    invocation the activity belongs to: the node's id is followed by a non-negative
    integer, the invocation's position (from 0). `[Wash, 2, aspirate]` is node
    `aspirate` in invocation 2 of `Wash`; nested, `[Outer, 0, Inner, 3, step]`.
    Each path segment is therefore a node id optionally followed by **one** index:
    an index never starts a path and two never stand side by side. A path through
    no such node has no index, so every path of a workflow without them reads as
    before. The index is an integer, never the string `"2"` — a path is compared
    element by element, so the two would not match. Written as text (in a message,
    §9) it is `Wash/2/aspirate`; a node id cannot start with a digit, so the `2`
    reads back unambiguously.
  - **Branch.** A `branch` node invokes its chosen arm as an ordinary node invokes
    its process, so the arm adds nothing to the path: an atomic arm is the activity at
    the branch's own path (`[Choose]`), a composite arm's nodes are under it
    (`[Choose, rinse]`). Which arm ran is `expansion.arms` (§6.13) and the activity's
    `process`.
  - **Gate.** A gate (§6.15) is named by its region's path -- the branch's, the
    `do_while`'s, or one invocation of it -- then the reserved element `"@out"`, then
    the port, then, for one element of an Array, its element index (as many as the
    Array nests): `[Choose, "@out", cup]`, `[Clean, 0, "@out", plate]`,
    `[Clean, "@out", exhausted]`, `[Choose, "@out", cups, 1]`. Nothing else follows
    `"@out"`. `@` is in no identifier, so no node is ever named so, and a processing
    activity's `node` never names a gate. Written as text it is `Choose/@out/cup`.
- `devices`, `input_spots`, `output_spots` (optional) — derivable echo of the
  mode's devices and qualified spot mappings. A Pure-Data-only activity has none.
- `device_access` (optional) — derivable echo of the mode's `device_access` (§5.5).
  Written only where it is `false`; its absence reads as the default, exactly as in
  the environment. It is part of the echo for the same reason `consumption` is: a
  started activity is read back from the echo and never re-read against the current
  environment (§7), and an activity that occupies nothing must not come back as one
  that occupies its devices — a running hold would then block them for the rest of
  its run.
- `consumption` (optional) — derivable echo of the mode's `consumption` (§5.5),
  in the same qualified form. Absent where the mode consumes nothing.

  This echo is what lets a started activity be read back **without** the
  environment. A replan may remove from the environment the very mode a completed
  activity used — that is how a re-route is triggered (§7) — and §7 forbids
  re-reading a fixed activity against the current environment, so the amount it
  consumed has to travel with it. A plan therefore always writes this echo where the
  mode consumes something, and a started activity's assignment is read from the echo
  if it has one and from the environment otherwise. The echo is read as **one unit**
  — spots, devices and consumption together — so consumption needs no failure of its
  own: an activity whose consumption cannot be resolved is one whose mode cannot be
  pinned at all, which is `status_mode_unknown` (§9.3).

### 6.4 Transport activity

- `kind: transport`; plus `status` / `start` / `end` (§6.2).
- `from_spot` (required) — the qualified source spot `<device>.<spot>`.
- `to_spot` (required) — the qualified destination spot.
- `transporter` (required, except for a same-spot move) — the selected
  transporter id, or **`null`** when the route taken needs no transporter (§4.6).
  The activity also occupies the source and destination devices (§4.5); all three
  are derivable (from `transporter`, `from_spot`, `to_spot`), so there is no
  `devices` field. A **same-spot move** (`from_spot == to_spot`, always duration 0
  per §5.4) is a physical no-op that no transporter performs, so `transporter` is
  **omitted** for it; the devices still derive from the spots.
  - Null, not an omission, for a real move: the field is what says nothing carries
    it, so it has to be written to say so. Which routes need a transporter is the
    environment's to know, so a reader given the document alone cannot tell an
    omission meant that way from one that forgot — and a move that quietly occupied
    no transporter is precisely the mistake worth catching.
  - And it is null **on the way back in**. A replan reads a fixed leg's route from
    what the document reports, so a null flattened to the empty string on the way
    would have that leg occupy a transporter named `""` — one every transporter-less
    leg in the history shares, so two that ran at the same time become an overlap on
    a machine that does not exist, and the replan is infeasible for a reason nothing
    in the laboratory can explain. It shows up only where a plan is fed straight back
    as the next document, which is what a rolling run does.
- `arc` (required) — provenance: the Object-bearing arc served (the logical
  connection), as `from` / `to`, each `{ node: <path>, port: <name> }`. When the
  arc's Object is moved in a single leg, `arc` and the `from_spot` / `to_spot`
  coincide with that leg. When it is moved in several legs (through relays,
  §6.4.1), **every** leg carries the same logical `arc`, and each leg's
  `from_spot` / `to_spot` gives its own physical hop — so `arc` names *which
  connection* the leg serves, while the spots give the actual move.
  - A **boundary** transport (§6.8) serves a connection to/from the workflow
    interface rather than between two nodes. Its boundary endpoint uses an **empty
    node path** `{ node: [], port: <name> }`, denoting the entry composite itself
    (node paths run from the entry composite's body down, so `[]` is the workflow
    interface and cannot collide with any atomic node, which always has a non-empty
    path). The empty path on the `from` side names an **entry input** port, on the
    `to` side a **final output** port. A boundary transport carries a spot on its
    interface side (`from_spot` for a boundary input, `to_spot` for a boundary
    output) — the bound one, or the one the scheduler chose for an unbound final
    output (§6.8); the other side is the consuming / producing activity's spot.
  - An endpoint may add **`index`**, a non-empty list of non-negative integers, when
    the arc carries **one element** of an Array-valued port rather than the whole
    value: one integer per nesting level, outermost first (`{ node: [], port:
    plates, index: [2] }` is element 2 of the entry input `plates`). Each element of
    an Array of Objects is its own Object on its own spot, so each is its own
    connection with its own transports. A whole-port endpoint omits the key; an
    empty list is not another way of writing that.
- `seq` (optional) — the leg's position in a multi-leg chain for that arc (§6.6).
  Omitted for a single-leg transport (equivalent to the first position).

Durations are not stored (`end - start`).

### 6.4.1 Relay activity (transport junction)

A **relay** (§4.5) is the junction between two consecutive transport legs of one
arc: the point where the Object waits after one leg delivers it and before the
next picks it up. It is a scheduling artifact, not a workflow step.

- `kind: relay`; plus `status` / `start` / `end` (§6.2), with `end == start` (a
  relay is instantaneous).
- `arc` (required) — the logical connection it belongs to, same shape and value as
  the transport legs of that arc.
- `seq` (required) — its position in that arc's chain (§6.6).
- `spot` (required) — the qualified `<device>.<spot>` the Object occupies at the
  junction.

A relay's in/out ports are implicit (a single Object passes through, elidable) and
not represented in the document; the consecutive legs connect through the shared
`spot` (the delivering leg's `to_spot`, the relay's `spot`, and the departing
leg's `from_spot` are the same).

**Folding of stay-put relays (standard).** A relay is kept only when it joins two
real moves. When the departing leg is a zero-distance no-op — the Object stays at
the spot the previous, real leg delivered it to, because the destination consumes
there — that relay and its no-op leg carry no information and are **folded out of
the output** (the real leg already delivers where the destination reads). This is
standard, not optional. It leaves the plan valid with the same makespan, and it
round-trips: on a replan the relay and re-transport are regenerated from the
surviving committed leg (§7), so eliding them changes nothing that is read back. A
single-leg same-spot transport that has no preceding relay (a direct
producer-to-consumer hop within one spot) is **not** folded — there is no committed
leg to reconstruct it from — but it carries no `transporter` (above).

Where folding leaves an arc with exactly **one leg and that leg is pending**, its
`seq` is omitted as well. Such a leg is the single move an arc whose endpoints are
one move apart has always been described by, and stating a position for it would
make two identical plans differ over a difference that is not in either of them: an
omitted `seq` *is* position 0 (§6.6). A **committed** leg keeps its `seq` — that
position was assigned by an earlier plan and is stable across replans (§6.6), being
the identity the reported leg is matched by.

### 6.5 Placements (removed)

`placements` has been **removed**. Boundary material (entry inputs, final outputs)
is given by `interface` (§6.8), which — unlike the old pass-through `placements` —
actually constrains the plan; every other Object position is implied by the
activities. A `placements` key is now an unknown key (`unknown_key`, §9.2).

### 6.6 Identity and replanning

A status is matched against the workflow (and any prior plan) by each activity's
provenance: a processing activity by its `node`; a transport or relay activity by
its `arc` **and `seq`**; a replenishment activity by its `id` (§6.9), since it has
no workflow provenance to be matched by.

In a joint plan (§6.11) the activity's `job` is part of every one of those keys,
because provenance is relative to that job's workflow: a processing activity is
matched by `job` + `node`, a transport or relay by `job` + `arc` + `seq`. A
replenishment is unchanged — it has no `job`, and its `id` is unique across the whole
document. Two jobs running the same workflow render identical `node` paths and
identical arcs, so without the job the second would read as a repeat of the first
(`status_duplicate`) and its history would be lost. A single-leg transport has one leg per arc, so its `arc`
alone identifies it (`seq` omitted = position `0`). A multi-leg move (through
relays, §6.4.1) has several legs and relays on the **same** `arc`, distinguished
by `seq` — a per-arc chain ordinal. A **boundary** transport is matched the same
way; its `arc` simply carries an empty-path endpoint (§6.4, §6.8), so a boundary
arc keys distinctly from any interior arc. An endpoint's element `index` (§6.4) is
part of the `arc`, so two elements of one Array port key as two arcs; a node path's
iteration indices (§6.3) are part of the `node` the same way. `seq` is a **stable** position: once assigned
to a chain element it is carried unchanged across replans (a fresh element takes
the next unused position for that arc), so a status lines up against the prior
plan even when a spot is revisited (the same `spot` can appear at two positions).
`seq` is an ordinal, not an encoded value — nothing reads meaning from it. A
**pending** leg that is its arc's only one may omit it (§6.4.1): position 0 is what
an omission means, and no earlier plan assigned it anything to be stable with.

On a replan the scheduler fixes `completed` and `running` activities to their
reported times and assignments, takes bound boundary positions from `interface`
(§6.8) and every other Object position — an unbound final output's included — from
the committed activities, and re-optimises the rest at or after `now`. The main fields are not identities — a process/mode or a
spot/transporter combination does not distinguish repeated occurrences, and the
times change from one plan to the next.

### 6.7 Examples

The same schema, filled two ways.

**As a plan** (solver output):

```yaml
outcome: optimal
objective:
  kind: makespan
  value: 130
time:
  unit: second

interface:                                     # boundary constraint (§6.8)
  inputs:  { sample: incubator_0.slot_0 }       # the entry input is loaded here
  # outputs: {}                                 # no Object-bearing final output here

activities:
  - kind: transport                            # boundary input: interface -> heat
    start: 0
    end: 0                                     # same spot as heat's input: 0-distance
    from_spot: incubator_0.slot_0
    to_spot:   incubator_0.slot_0
    arc:                                       # empty-path `from` = entry input `sample`
      from: { node: [],     port: sample }
      to:   { node: [heat], port: plate }
    # transporter omitted (same-spot no-op, §6.4)

  - kind: processing
    start: 0
    end: 60
    process: heat_sample
    mode: fast
    node: [heat]                              # required provenance / identity
    devices: [incubator_0]                    # optional echo
    input_spots:  { plate: incubator_0.slot_0 }
    output_spots: { plate: incubator_0.slot_0 }

  - kind: transport
    start: 60
    end: 80
    from_spot: incubator_0.slot_0
    to_spot:   reader_0.stage
    transporter: arm_0
    arc:                                      # required provenance / identity
      from: { node: [heat],  port: plate }
      to:   { node: [assay], port: plate }

  - kind: processing
    start: 80
    end: 125
    process: measure_od
    mode: "0"                                 # auto-assigned (the mode had no id)
    node: [assay]                             # echo omitted here

  - kind: processing                          # Pure Data compute: no device / spot
    start: 125
    end: 130
    process: compute_mean
    mode: mean_v1
    node: [compute]

meta:
  workflow: workflow.yaml
  environment: env.yaml
```

**As a status** (replanning input at `now = 70`):

```yaml
time:
  unit: second
now: 70

activities:
  - kind: processing
    status: completed
    start: 0
    end: 60
    process: heat_sample
    mode: fast
    node: [heat]

  - kind: transport
    status: running
    start: 60
    end: 80                                   # expected finish
    from_spot: incubator_0.slot_0
    to_spot:   reader_0.stage
    transporter: arm_0
    arc:
      from: { node: [heat],  port: plate }
      to:   { node: [assay], port: plate }

interface:                                   # carried through unchanged (§6.8)
  inputs: { sample: incubator_0.slot_0 }
# The plate is handled by the running transport, and the entry input was already
# consumed by `heat`; positions of everything else follow from the activities.
```

### 6.8 Interface (boundary spots)

In a joint plan the section is per job, on the roster entry rather than at the top
level (§6.11), and a job's entry material is on its spot from that job's **release**
rather than from time 0 — for a single workflow, whose release is 0, that is the same
thing it always was.

`interface` pins the workflow's boundary Object-bearing material to spots. It is a
**planning constraint** (§3), the boundary analog of an interior arc: an interior
Object-bearing port is constrained by its arc's transport (source output spot →
destination input spot), whereas a most-upstream input port and a final output
port have no such arc, so `interface` supplies the equivalent constraint.

- `inputs` (map) — each Object-bearing **entry input** port of the workflow → the
  qualified spot `<device>.<spot>` where its Object sits at the start (a list of
  spots for an Array port, below).
- `outputs` (map, optional per port) — each Object-bearing **final output** port →
  the qualified spot its Object must be delivered to (likewise a list for an Array). **Binding every final output is
  recommended** (below): an unbound one still comes to rest somewhere, but the
  scheduler picks where, and a spot chosen to suit a schedule is rarely the one a
  laboratory wants its product left on.

Only Object-bearing boundary ports appear (Pure Data ports occupy no spot). Two
bindings on the same side (two `inputs`, or two `outputs`) may not share a spot — two
entry Objects cannot start at one spot, and two delivered Objects cannot rest at one.
An input and an output may share a spot (they occupy it at different times).

**One spot per Object, so a list for an Array.** A port whose type is an Object
carries one Object and maps to one spot. A port of type `Array<T>` carries one Object
per element, each on a spot of its own, so it maps to a **list of spots in element
order** — element `i` is on the `i`-th spot — and `Array<Array<T>>` to a list of such
lists, nested as deep as the port's Arrays. The list *is* the Array's shape: its
length is how many elements there are, an inner list may be as long as its element is,
and `[]` is an Array with none. A spot for an Array port is not read as a one-element
list, nor a list for a scalar port as one spot (`interface_shape_mismatch`, §10.4), and
the elements bound must be exactly the ones that cross the boundary
(`interface_length_mismatch`). The no-sharing rule above is per element: two elements
of one Array are two Objects and need two spots.

```yaml
interface:
  inputs:
    plates: [hotel.s1, hotel.s2, hotel.s3]   # Array<Plate>: element 0 on hotel.s1, …
  outputs:
    results: [rack.a, rack.b, rack.c]
```

Each element crosses the boundary on an arc of its own, whose boundary endpoint names
the element (`{ node: [], port: plates, index: [2] }`, §6.4). An unbound Array output
has each element's resting place chosen as an unbound output's is (below), and is
reported once for the port.

**Meaning (induces boundary transports).** Every Object-bearing boundary port adds a
boundary transport (§6.4) — each binding, and each unbound final output, whose spot
the scheduler chooses instead (below): a boundary-**input** transport moves the Object
from its boundary spot to whatever input spot the consuming activity's chosen mode
needs (a real move, or a same-spot no-op when they coincide); a boundary-**output**
transport moves the produced Object to its boundary spot. These are ordinary
transports whose `arc` has an empty-path endpoint (§6.4). The boundary spot is
occupied from the start of the run until the input is picked up, and from delivery
until the end of the schedule for an output; a boundary-output delivery is counted in
the makespan. The consuming/producing activity's mode is otherwise free — nothing is
pruned; the transport bridges the boundary spot to the chosen mode's spot (infeasible
only if no transporter can, surfaced as `arc_unreachable`, §10.4 — which an unbound
output cannot reach, staying put being always available to it). The full model is in
`FORMULATION.md`.

**Round-trip.** `interface` is supplied for the initial plan and **echoed in the
plan output**; on a replan it is carried through unchanged (the boundary material
does not move on its own). It constrains only **pending** boundary activities; once
a boundary transport or its consuming/producing activity has started, that part is
a fixed historical fact and is not re-checked against `interface` (§7).

**Required for inputs.** A binding is **required** for every Object-bearing entry
input — an unbound one leaves its consumer's mode unconstrained, which is exactly the
error this section prevents (`interface_input_missing`, §10.4). The removed
`placements` (§6.5) is superseded by this section.

**Optional for outputs, and what omitting one means.** An output binding may be
omitted, and doing so does not leave the Object unaccounted for: an unbound final
output is bound to a spot **the scheduler chooses**, not to no spot at all. Everything
else is the treatment a bound output gets — a boundary transport carries it there, it
holds that spot until the end of the plan, and the delivery is counted in the makespan
(above). The only difference is who names the spot. The choice is over every spot the
producing spot can reach, **including the producing spot itself**; staying put is
therefore always available and, costing no move, is what the scheduler settles on
unless something else needs that spot. So an unbound output does normally come to rest
where its producer left it. What the choice adds is the ability to get out of the way:
where another job needs that spot, the Object is moved aside rather than the plan being
unschedulable. Each unbound output is reported (`interface_output_unbound`, §10.4, a
warning — a plan is still produced).

**Bind them anyway.** That freedom makes an unbound output *safe*, not *advisable*.
The scheduler picks a resting place to suit the schedule, and nothing tells it that a
spot is a working position rather than somewhere a product may be left, which shelf is
refrigerated, or where the next person expects to find the result. Binding every final
output is the normal way to write this section; omit one only for a run whose product
genuinely may be left wherever is convenient.

```yaml
interface:
  inputs:  { sample: incubator_0.slot_0 }
  outputs: { plate:  output_rack.slot_0 }   # recommended for every final output;
                                            # omitted, the scheduler picks the spot
```

**An Object returned untouched.** A workflow may return an entry Object exactly as it
came in -- directly (`returns: {b: {from: inputs.b}}`), through a composite, as an
element of an Array, or as the carry of a `fold` that ran no invocation. It crosses the
boundary in and straight back out with no activity in between: one boundary transport
whose `arc` has the empty path at **both** ends (`{ from: { node: [], port: b }, to:
{ node: [], port: b } }`, element indices where it is one element of an Array). Its
input binding is required like any other's. Bound as an output to another spot, it is
moved there; bound to the spot it came in on, the transport is a same-spot no-op.
**Unbound, it stays where it came in**: nothing moves it, so the output node's one
candidate is that spot, and -- the input binding having said where it is -- no
`interface_output_unbound` is reported for it. Until 0.13.1 such a return was out of
scope: recorded nowhere, and a binding of it refused.

### 6.9 Replenishment activity

- `kind: replenishment`; plus `status` / `start` / `end` (§6.2).
- `id` (required) — this activity's identifier, in the §8.1 grammar. Unique among
  the activities of one document.
- `device` (required) — the device being refilled, which must declare `resources`.
- `replenisher` (required) — the selected replenisher id (§5.6). The activity
  occupies both machines over `[start, end]` (§4.7.1).
- `amounts` (required) — how much each resource gained, as a mapping from a **bare**
  resource name (the device is already named by `device`) to a positive integer.
  Must not be empty: a refill that adds nothing would occupy two machines for no
  reason.

There is **no `node`**: a replenishment does not come from the workflow (§4.2).

**On `amounts`.** For a planned (`pending`) replenishment this is derived, not
chosen — every resource declared on the device is filled to its `capacity` (§4.7.1),
so `amounts` is the resulting gain and entries that would be zero are left out. For
a `running` or `completed` one it is a **report of what actually went in** and is
not bound by that rule: a refill that only half filled a bottle is stated as such,
and the schedule is replanned against it. This is the one channel through which a
run's actual inventory can differ from what was planned (§4.7.2).

**Why `id`.** Every other activity is identified by the workflow element it serves,
but the scheduler decides how many replenishments to run, so there is no such
element. The `id` is generated by the scheduler and is unique **within one
document**; it is *not* stable across separate plans of the same inputs. That is
sufficient because only started replenishments are ever matched by it, and a started
one keeps the `id` it was given when it was planned, carried forward in the status.
Pending replenishments are discarded and re-derived on every replan like any other
pending work (§6.2), so their identifiers are not expected to survive.

```yaml
- kind: replenishment
  id: replenishment_0
  device: reader_0
  replenisher: dispenser_0
  amounts: { dye: 17 }
  start: 300
  end: 330
  status: completed
```

### 6.10 Inventories (resource levels)

`inventories` states consumable resource levels **as of one moment**. It is a
planning constraint (§3), the inventory counterpart of `interface`: supplied for the
initial plan, echoed in the plan output, and carried through replans unchanged — with
one exception, below, where the moment itself moves.  It is required whenever the
resource model is in effect (§6.1).

- `levels` (required) — a mapping from device id to a mapping from bare resource
  name to a **non-negative** integer level.
- `at` (optional, default `0`) — the moment those levels are the levels of.

```yaml
inventories:
  levels:
    reader_0: { dye: 20 }
  at: 0                   # optional; 0 is the start of the run
```

**Where in its instant the moment stands.** A shared instant has two phases and the
completion is applied before the start (§4.7), so a moment inside one has to say
which side of the change it is on. The stated levels are the levels **between** them:
after the refills that land at `at`, before the draws that begin at `at`. That is the
reading the replay uses (§4.7.2), and it is the one worth stating — it is what the
device is holding when the deliveries are in and before the work takes its share.

`at` may not be later than `now` (`inventory_moment_in_future`, §10.4): the history
can only have happened before the present, so nothing would be replayed against
levels the run has not reached.

**A section that carries one moment carries the latest one worth knowing.** Anything
earlier is history, and history is what the activities already record — so the
levels and the moment move forward together or not at all. Omitting `at` means the
start of the run, which is what every document written before the field existed
means and why they replay unchanged.

Each device and resource named must be declared in the environment (§5.2). A
declared resource that is *not* named is level `0`; an empty `levels` therefore
means every stock is empty at `at`, and is how a run that begins with nothing on hand
is written. No level may exceed its resource's `capacity`.

**When the moment moves.** Ordinarily it does not: a replan echoes `inventories`
unchanged, which is what keeps the section stable and the arithmetic reproducible.

🔴 **It moves when the caller asks, and never on the scheduler's own judgement.** The
two halves of moving it fall on different sides. Working out the levels at a moment is
the scheduler's: they are replayed, never reported (§4.7.2), and the caller has no way
to arrive at them. Deciding *whether* to move it is the caller's: `at` is what lets a
document forget — the history before it is no longer required to be present (§4.7.2) —
and only the caller knows whether they are ready to let go of it. So the request is
made alongside the document, like withdrawal and like switching the resource model off,
and the scheduler does the arithmetic it is asked for.

A **job leaving the plan** (§6.11) is the reason that comes up most: the job takes its
history with it, and that history is part of what the current levels are made of. It is
a reason for the caller to ask, not a licence for the scheduler to decide — so a
withdrawal that would undo draws is refused unless the request comes with it
(`withdrawal_undoes_draws`).

What the plan then states is the level at the moment asked for, read between that
instant's phases as `at` means it, and it names **every** stock the environment
declares rather than only those the input named: the numbers are now derived rather
than quoted, and a stock left implicit would be read as `0`. With the resource model
switched off (§4.7.3) nothing is derived and the section is echoed unchanged like any
other input.

The moment may not move **backwards**, and may not move past `now`. Backwards there is
nothing to replay back to — the history before the current moment is exactly what the
document was entitled to drop — and past `now` is the same impossibility the field
itself is refused for. Both are refusals rather than adjustments
(`inventory_moment_retreats`, `inventory_moment_in_future`): a request quietly adjusted
is a mistake that keeps working until the day it matters.

### 6.11 Jobs (several workflows planned together)

The scheduler can plan several workflows against one environment in a single solve.
Each is a **job**, named by an identifier, and every activity it contributes carries
that name as its `job` (§6.2).

The document names them in a `jobs` roster:

```yaml
jobs:
  - id: morning
  - id: evening
```

Each entry carries:

- `id` (required) — an identifier (§8.1), unique within the roster.
- `release` (optional, default 0) — the earliest time any of the job's activities may
  start. It holds back work that has **not run**: history is pinned by what happened,
  and re-holding it would make the past infeasible rather than say anything about the
  future — so a release later than the job's own history begins contradicts the
  document that carries it (`release_after_history`, §10.4). It is **not** the priority (below): a job submitted today and released
  tomorrow still outranks one submitted tomorrow. A job that joins an existing roster
  is released at `now` unless it says otherwise — it did not exist earlier, and a
  schedule that started it in the past would describe work nobody could have done.
  That is why **a plan always writes `release`**, 0 included: absent, it means 0 for a
  job the roster names and `now` for one it does not, so a document that leaves it out
  can only be read by knowing which of the two it is. A hand-written document may still
  leave it out and take the default; one that came from a plan never does.
- `bound` (optional) — B_j, the completion time this job was promised, written by the
  scheduler when the job's first plan is made. **Scheduler-owned: it is not a
  deadline.** A promise that can no longer be met is relaxed (below), and a deadline
  that quietly loosened would be worse than none. **A stopped job carries none.** Its
  deadline is already dropped from the model — holding it to a completion it cannot
  reach would make every plan past a failure infeasible — so restating it changes no
  schedule and leaves the document reporting a completion that will not happen. A
  promise that cannot be kept is withdrawn, not restated.
- `fingerprint` (optional) — a digest of the workflow the job runs, written by the
  scheduler. On a replan the workflow handed over under that id must match it
  (`job_workflow_mismatch`, §10.4): the ids of two jobs given in the other order match
  as a set, so nothing else catches the swap. Two copies of one workflow share a
  digest, and swapping *those* changes nothing — they are interchangeable. The digest
  is of the workflow as this job's `interface` and `expansion` expand it (§2): two
  jobs of one workflow that traverses an Array of plates, bound to lists of different
  lengths, are different graphs with different digests, and are not interchangeable.
- `interface` (optional, §6.8) — where this job's boundary material sits. Exactly the
  section a single-workflow document carries at the top level, one per job, because it
  binds *one* workflow's ports: two jobs of the same workflow bind the same port names
  to different spots. Supplied for the job's first plan and echoed thereafter.
- `expansion` (optional, §6.13) — what this job's values say about how its workflow
  expands. Per job for the same reason: two jobs of one workflow are given different
  values. Supplied for the job's first plan and echoed thereafter.

**Where `interface` and `expansion` go.** A document that names jobs carries them per
job and **not** at the top level (`multi_job_interface`, `multi_job_expansion`,
§10.4); a document for a single unnamed workflow carries them at the top level, as it
always has. One rule, and it follows what the scheduler was asked to plan rather than
what the document happens to list — an initial joint plan is given a document with no
roster yet, and sharing one boundary across its jobs is exactly the ambiguity being
refused.

**What two jobs may share.** One question decides it: is there a moment at which both
bindings claim the spot? Two Objects cannot be in one place, so where the answer is
yes the document asks for something no arrangement of the work provides, and it is
**refused** rather than handed to a solver whose only answer is `infeasible`.

Entry material is *there*, given, from its job's release until the move that collects
it, so **two jobs may bind the same entry spot** — one loading bay serving two runs —
provided their releases leave the first job's material time to be collected. Whether
they do is the solver's to decide, so that is a warning
(`interface_shared_input_spot`, §10.4). **Released together onto one spot** it is not:
both are on it at that instant however the work is arranged, so it is refused
(`interface_simultaneous_input_spot`, §10.4). A different release is the only thing
that can separate two bindings on one bay — v0 says entry material is already placed,
not waiting to be placed — and where there is none there is nothing to decide.

A delivered Object holds its spot to the end of the plan, so **two jobs may not bind
the same final-output spot** (`interface_shared_output_spot`, §10.4). The only way for
such a document to come true is for one of the jobs not to deliver — which is to say,
for something to go wrong — and **a plan that succeeds only if a job fails is not one
to accept**. That a job *has* already stopped (§6.2) does not make it acceptable
either: while it is on the roster its binding still claims the spot, and a document
holding two live claims is one that a recovered job, or a reader who trusts the
roster, would find contradicting itself.

What changes hands is the roster entry. A job that is not going to deliver **leaves**
the plan (below), and a leaving job is not among the workflows handed over, so "that
one is going, this one takes the spot" is said in a single call rather than inferred
from a failure. Leaving does not wait for the laboratory to be tidied: what the
departing job is still holding is written down (§6.12), not assumed collected. An
unbound output has no binding for any of this to be about; where its material came to
rest is the scheduler's choice, and a withdrawal writes that down too.

Two bindings of *one* interface on one spot are the same claim, reached by one job
rather than two, and are refused for the same reason
(`interface_duplicate_spot`, §6.8): those bindings are simultaneous by construction —
every input from its job's release, every output to the end of the plan — so no
history can separate them. They also name two Objects rather than one Object twice: a
binding is a port's, a port carries one Object-bearing value, and v0 §12.2 has every
such value referred to exactly once — so two `returns` entries cannot carry one Object
to two ports, and two entry inputs are two Objects by construction. One spot, two
Objects, one interval: no arrangement of the work makes that true, which is why this
one is refused rather than left to the solver.

The roster makes the document self-describing rather than leaving the reader to infer
the jobs from whichever `job` values happen to appear, and it is what lets a replan be
checked: **every job the roster names, other than those leaving, must be among the
workflows handed to the scheduler** (`job_roster_mismatch`, §10.4). Compared as sets,
so re-stating the same jobs in another order is the same plan; the order is still
meaningful — it records how the jobs were given — and is preserved.

The rule is one-sided in each direction, and both sides follow from what the roster
is. A job the roster names but nobody hands over would have its history land on
nothing, so that is refused — unless it is **leaving** (below), which is the one way
an entry may go unmatched. A job handed over that the roster does not name is
**arriving** now: the roster records the jobs already being planned, and anything
beyond it is joining them.

The jobs share everything the environment describes — devices, spots, transporters —
and share the consumable stocks that `inventories` (§6.10) starts them at, because a
stock belongs to a device rather than to a workflow (§4.7). That sharing is the whole
reason to plan them together rather than one after another: the jobs compete for the
same machines, and a refill that neither workflow needs on its own is planned **once
for both**. Such a refill carries no `job`; the scheduler decided to run it, and it
serves whatever draws on the stock afterwards, from any job (§6.9).

`job` scopes provenance, it does not replace it. An activity's `node` (§6.3) and an
arc's endpoints (§6.4) stay relative to that job's own workflow, exactly as in a
single-workflow plan, so two jobs running the *same* workflow render the same paths
and are distinguished by `job` alone. Identity for replanning (§6.6) is read the same
way, with `job` added in front: a processing activity is matched by `job` + `node`, a
transport or relay by `job` + `arc` + `seq`, and a replenishment by `id` as before.

A plan of one workflow has no `jobs` roster and no `job` on any activity, and is
byte-for-byte the document it would have been before jobs existed.

#### Priority

The jobs are ordered by the roster: **earlier in the roster means submitted earlier,
and an earlier job is not disturbed by a later one.** Concretely, when a job is first
planned it is promised the completion that plan achieves, recorded as its `bound`; every
later plan keeps `C_j ≤ bound`. That one constraint is the whole of the guarantee — it
lives in the constraints and not in the objective, so what is minimised (§4.8) is free
to change without weakening it.

Jobs handed over **together are peers**: they were not submitted before one another, so
no order is imposed among them and they are planned as one. Priority is what a *later*
arrival owes to those already being planned.

A promise is never tightened. Minimising the sum of completions may well finish a job
earlier than it was promised, and that is simply enjoyed: re-promising the earlier time
would turn ordinary variation in how long things take into a broken promise on the next
replan, and `bound` would stop meaning "what this job was promised when it arrived".

**What `C_j` counts is the job's own work, which ends when its output arrives.** A job
finishes when the last of its activities and of the moves between them ends — and a
final output's move ends when the Object reaches somewhere it may come to rest: the
spot `interface.outputs` binds it to, or any of the spots an unbound one may rest on
(§6.8). What happens to it *after* that is not the job's work. It may simply sit there,
and it may be **moved aside** — the schedule is free to shift an unbound output because
another job needs that spot — but neither moves `C_j`. The product was finished when it
was made; where the laboratory then keeps it is the laboratory's business, and a
completion that moved every time somebody else needed a shelf would be no completion at
all. Such a move is still an activity of the plan in every other respect: it is
dispatched, it holds its transporter and its spots, and `makespan` counts it.

Delivery that is still *under way* is the job's work, of course. A multi-leg move
(§6.4.1) that has reached a hand-off station has not arrived anywhere its output may
rest, so the hop that remains counts towards `C_j` like any other.

**When a promise cannot be kept.** Work overruns; a machine goes out of service. If no
schedule keeps every promise, they are relaxed **in roster order and by as little as
possible**: each is kept if any schedule keeps it given the ones already kept, and the
first that cannot be is re-derived from what the new plan achieves. An earlier job is
never relaxed to spare a later one. Each relaxation is reported (`job_bound_relaxed`,
§10.4, a warning — a plan is still produced). Within a batch of peers the roster's order
is the tie-break, which is a choice among equals rather than a priority among them.

**Interchangeable jobs.** Where two jobs would be indistinguishable to the scheduler,
every relabelling of one schedule is another schedule, and an implementation may fix
their order rather than search them all — this scheduler orders their start times by
the roster. Doing so keeps one representative of each relabelling and so reaches the
same objective; what makes it sound is being strict about *when* two jobs are
indistinguishable. All five of these must hold:

- they run the same workflow (`fingerprint`);
- they have the same `release`;
- neither has been promised a `bound`;
- neither has any started activity;
- neither has stopped (§6.2). Cancelled work is not *started* work, so this does not
  follow from the previous condition -- and a job whose work was abandoned has none
  left to order, which is not the same position as one that still has all of it.

In practice that means an initial plan, which is also where it matters: once jobs carry
bounds and history they are not interchangeable at all. This is an implementation
choice about search, not part of the document's meaning — a plan is the same plan with
or without it.

**When a job stops.** A terminal status stops that job alone (§6.2). The others are
replanned around it: its unfinished work is `cancelled` and costs nothing, it is held
to no promise (it will not complete, and a bound it can never reach would make every
plan past a failure infeasible), and it counts towards nothing that is minimised. What
it leaves behind is said separately, by `occupied` (§6.12).

**When nothing can be planned.** If no schedule exists even with every promise lifted,
the scheduler takes each job out in turn and reports which one's removal would let the
rest be planned — or that no single one accounts for it
(`jobs_not_plannable_together`, §10.4). It **reports and does nothing else**: dropping
a job would be quietly discarding work somebody asked for.

**Only on a proof.** All of this follows the solver *proving* there is no schedule. A
solve that ran out of time has proved nothing, so none of it is said and none of it is
looked for: no `infeasible`, no taking jobs out one at a time. The outcome is `unknown`,
which is the whole of what is known. Taking each job out costs another solve at the full
budget apiece, so a plan that merely ran late used to spend the budget once per job and
then announce that its jobs could not be planned together — neither of which the solver
had shown. And one probe that runs out of time withdraws the claim about all of them:
"no single job accounts for this" is a statement about every job in the roster.

#### When a job leaves

The roster is not a ledger of everything ever run. It is the set of jobs **something
of which is still in the laboratory** — unfinished work, or material nobody has
collected — so an entry is removed when neither is true. A job is then said to have
**left** the plan: its entry goes, its activities go with it, and the plan that comes
back describes only the jobs that remain.

**It is asked for, never inferred.** Whether the room is actually clear is not
something a document can be read for, so leaving is an instruction from the caller
rather than a conclusion the scheduler draws from a job going quiet. Like switching
the resource model off (§4.7.3), it is something the caller passes alongside the
document and **not a section in it**. That is deliberate: a plan echoes its planning
inputs (§6.1), so an instruction written in the document would come back in the plan
and be carried out again by the next replan that was handed it — a job would leave,
and leave again, and the caller would have asked once.

**What it is refused for** is the document contradicting the request:

- the named job is not in the roster, so there is no entry to remove, or a workflow
  was handed over for it as well — it cannot both leave and be planned
  (`unknown_withdrawal`, §10.4);
- the job still has work to do or work running (`withdrawal_not_finished`). A
  `pending` activity is work somebody asked for, and a `running` one is on a machine
  now — which `occupied` (§6.12) speaks of spots and cannot say. A **`failed`**
  activity is neither: its interval has ended, and its status will not change again,
  so a job that died may leave. So may one that never started;
- every job in the roster is leaving (`withdrawal_empties_roster`). A plan of no jobs
  is not a plan;
- the job drew on a stock after the moment `inventories` states its levels for, and
  the caller has not asked for that moment to be carried forward
  (`withdrawal_undoes_draws`, §6.10). Its draws would be given back — see below.

None of these check the thing that matters — whether the material was really
collected — which is exactly why the instruction is explicit.

**The levels do not move by themselves.** A job's history is part of what the current
levels are made of (§4.7.2), so removing it would give the stock back everything that
job drew. Carrying the moment forward is what prevents that — but **which moment a
document's levels are stated for is the caller's to decide** (§6.10), not something a
withdrawal decides for them: the history before that moment is what they are entitled
to let go of. So a withdrawal that would undo draws is refused rather than quietly
re-baselined, and a caller who means it asks for both at once.

A job whose draws the stated moment has already absorbed — or which drew nothing at
all — takes nothing with it, and leaves with no such request.

**Its holds are written down before it goes.** Everything a job is holding follows
from its own history (§6.12) — and stops following from anything the instant that
history leaves with it. So what it holds is derived while it is still here and written
into the plan's `occupied`, dated when the material actually got there. What the
caller **bound** is left out — where it holds what the binding promised: they named
the spot and asked for the product to end up there, so leaving is a statement about a
place they chose and a thing they know is on it. A completed delivery arriving there,
and nothing of that job's touching it since, is what says so; a delivery that failed
on the way, or material another part of the workflow came to rest on that spot
afterwards, is not the product they asked for, and freeing the spot on its account
would hand the next job a plate.

Everything else is written down. The schedule chose where an unbound output came to
rest, and a plate a failure left mid-workflow was nobody's choice. **So is entry
material, though the caller bound its spot**: a job that never started still has all
of it sitting there — which a job that ran would have had collected as its first move
— and from outside nobody can tell those apart. Whether it is still there, or went on
its way and the bay has since been used by someone else, is exactly what the history
says and what is about to leave with it. An occupancy the document already carried is
unaffected: it says a spot is held and outlasts whatever put the material there. **So is a spot a job that is staying still
derives.** Two stopped jobs can claim one spot — a failed transport claims both its
ends, and the other end may be where another job's history left something — and
writing that one down would state a hold the remaining history goes on stating
(`occupied_already_derived`, §10.4). The rule is written only for what nobody will be
able to derive afterwards, and that spot is not it.

**And it is reported** (`job_withdrawn`, §10.4, a warning — a plan is still
produced). A withdrawal moves the baseline the stocks are counted from and may leave
spots held that the caller did not name, and neither should happen quietly. The
report names the jobs, says whether the levels were restated, and names any spot kept
occupied, which is the one part of the outcome the caller could not have predicted.

### 6.12 Occupied spots

```yaml
occupied:
  - spot: heater.stage      # required, a qualified spot (§8.2)
    since: 120              # required, when it became occupied
```

The scheduler knows a spot is taken only while some activity's interval covers it
(§4.4). A completed activity's interval has ended, so material it left somewhere is
free as far as the model can tell — and the plan will send other work to a place that
is physically full. This section is how a document says otherwise.

An entry says **that** a spot is held, and nothing else: not what is on it, and not
whose it is. That is deliberately less than a document usually says. It is also less
than "there is something there": a failed operation applied no material effect, so what
it was carrying is at one of the spots it touched and **nothing says which** — a failed
transport therefore holds *both* its ends, at most one of which has anything on it.
What an entry claims is that the plan may not use the spot.

🔴 **An entry may be written only for a hold that cannot be derived.** What a stopped
job is still holding follows from its own history — the activity that put the material
there, the failure that says where it may be, which job touched the spot last — and the
scheduler works that out for itself (§9.3). Stating it as well would be the same claim
twice: the two hold the one spot over overlapping intervals, the document comes back
`infeasible`, and the half that was derived never appears on the page for the reader to
find. So it is refused (`occupied_already_derived`), as is an entry naming a spot an
activity that is **running** is using (`occupied_spot_in_use`), which the plan accounts
for perfectly well.

What is left for this section is what no history can yield: a plate somebody left on a
bench for reasons no document records; the leavings of an earlier run; and — the case
the scheduler itself writes — what a job was holding when it **left the plan** (§6.11),
whose history went with it. Those have no one form, which is why an entry says so
little: a section that described any one of them would not describe the others.

**The derivation can be asked for** (`ofplang.schedule.derived_holds`). A caller driving
a run has to know what is held before it acts -- a job arriving onto the spot a stopped
job's plate is sitting on cannot be admitted -- and a caller that worked it out for
itself would be a second implementation of the rule above, differing from it in ways
that show up only as an unplannable document. So the question is answered here and
asked by anybody: hand it a document, get back the holds it implies, in the shape an
entry has. Deriving is this package's; asking is not.

Each entry holds its spot from `since` **until further notice**: for the rest of the
plan, like a delivered Object (§6.8), and unlike one it takes no part in the makespan.
A run that finishes long before is still reported as finishing then; a spot being taken
is not work, and timing it as though it were would report a makespan for a run that had
already ended.

`since` is required. Without it there is no interval to hold, and "occupied from the
beginning" is a different claim from "occupied since the failure".

A spot is named **once** (`occupied_duplicate_spot`). It holds one item (§4.4), so a
second entry for it adds no claim — and it is not merely redundant: each entry holds
the spot over the same interval, so the two contend and the document is unschedulable
with nothing to say why. The refusal is what turns that into an explanation.

A `since` earlier than `now` holds the spot **from `now`**. Nothing can be scheduled
into the past — pending work starts at or after `now`, and reported work is pinned by
its history — so an earlier `since` cannot constrain a plan; all it could do is
contradict the history and make the document unschedulable. The history accounts for
the spot up to `now` and this section accounts for it from `now` on, so the two compose
rather than contend. The stated `since` is echoed unchanged in the plan (§6.1), which
is why it is worth stating truthfully: when a withdrawal writes an entry, **the date is
the only record of when the material actually got there** — the history that would have
said so is leaving.

In particular an entry names no job, and an occupancy is not answerable to one. That is
the difference between a hold and an entry. A job's residue is held *because the job is
there*, by its own history, and needs no entry; it **becomes** an occupancy when the job
leaves (§6.11) and its history goes with it. So an occupancy outlives whatever produced
it, and a job withdrawing neither requires an entry to be dropped nor drops one itself.
Clearing the spot is a separate act, by whoever collects the material: they delete the
entry.

The usual writer is whatever reports a failure: a job stops (§6.2), and what it was
holding stays where it is until somebody clears it. How a writer works out which spots
those are is its own affair — this section fixes what is said, not how it is found.

### 6.13 Expansion

```yaml
expansion:
  lengths:
    - node: []              # required: a node path; [] is the workflow boundary
      port: labels          # required: the port at that node
      length: 3             # required: how many elements its Array has
      # index: [0]          # optional: one element of a nested Array, as on an arc (§6.4)
    - node: [Inspect]       # a value made during the run: the activity's output
      port: redo
      length: 2
  arms:
    - node: [Each, 0, Choose]   # required: the node path of a branch node
      arm: then                 # required: then | else
```

A `map` / `fold` is expanded into its invocations before planning (§2), so how many
there are has to be known then. Where the Array traversed is a Pure Data value — a list
of labels, a list of volumes — nothing the scheduler is given says: the values are the
run's, and the scheduler does not read values (§3). This section is where the run says
the one thing about them that the plan depends on.

**What it holds is not the values.** A length says what the expansion needs and
nothing else; the labels themselves stay with the run. The section is limited to
information of that kind — what the run's values decide about the **shape** of the
workflow — so it is not where the laboratory's state goes (that is `occupied`, §6.12),
and not where a person states an input (that is `interface`, §6.8). What the run's
values decide **as they are produced** is stated here too, as the run comes to know
it: the arm of a branch whose condition is made during the run (`arms`, below). The
section is "what is known about the expansion now", and it grows during a run.

**Who writes it.** The run: it holds the values and counts them. `ofplang-run` states
the length of every Pure Data Array entry input it was given, whether or not anything
traverses it — which ones are traversed is known only once the workflow is expanded,
and that is the scheduler's to do. A length nothing traverses is therefore not an
error, and not remarked on. A Pure Data Array that no length is stated for, and that
nothing traverses, is not remarked on either: a length is needed only to expand a
traversal. Written by hand — to plan a workflow before there is a run — it is held to
the same rules, and the run still checks every length against the value it is run
with.

**Where it applies.** Two kinds of entry are read. At `node: []`, the length of a
**Pure Data Array** entry input of the workflow -- its outermost one, or with `index`
that of one inner Array of a nested one. And inside the workflow (`node` not empty), the
length of a value made during the run -- an activity's output port, or one element of it
with `index` -- that a traversal's length is read from (design.md D70): the run states it
once the value exists, before anything of the traversal runs. Anything else is refused
rather than ignored, since a statement that was made and then not read would let a
document believe it had said something:

- a port that is not an entry input of the workflow, or whose type is not an Array, or
  an `index` deeper than the type nests or past the length stated for the Array around
  it — `length_unknown_port`;
- an Array of Objects — `length_on_object_port`: its length is its `interface`
  binding's, one spot per element (§6.8), so a second statement could only agree or
  contradict;
- inside the workflow, a value no traversal of this expansion reads the length of —
  `length_unknown_node` (not reported for one inside an arm not taken or an invocation
  not made).

A length takes part in the expansion like any other known length: two `each` sources
of one node whose known lengths differ are refused before the run
(`each_length_mismatch`, §10.4), so a list of three labels zipped with two plates is a
document that cannot be run, and is said to be one before anything moves. A position is
stated once (`duplicate_length`).

**It is the graph.** The same workflow with a longer list is a different graph, with a
different fingerprint (§6.11), exactly as a longer `interface` list is. So the section
is carried through replans and echoed in the plan output, like `interface`: a replan
has to expand the workflow the same way, or its history would be matched against a
different graph. In a joint plan it is per job (§6.11).

#### `arms`

A `branch` is expanded with the one arm it takes (§2). Where the condition is an
entry input — a flag given at the boundary, or one element of a list of flags for a
branch inside a `map` — the value is the run's, and `arms` is where the run says which
arm it decides: the arm, not the flag. Where the condition is produced during the run,
`arms` is where the run says which arm the value it got decides, once it has it. A
branch is named by its node path: `[Choose]` in the entry composite, `[Each, 0, Choose]`
for the branch in invocation 0 of a `map`, `[C, Choose]` inside a composite invoked as
`C`.

**Who writes it.** The run again. Before it starts, it asks the expansion which
branches it reaches without an arm, decides those whose condition it holds, and asks
again: a branch can sit inside an arm, and appears only once the arm around it is
decided. A condition the boundary does not supply runs on its type's default —
`false`, the `else` arm — and is reported as any undefined entry input is. During the
run, as soon as a condition's value is recorded, it states that branch's arm the same
way and replans; a branch that the newly taken arm reveals is decided then too, from
the boundary or as its own condition is produced. The scheduler never sees a value,
so holding a stated arm to the value it stands for is the run's part.

**Until it is written.** A branch whose condition is produced during the run and whose
arm is not stated yet is planned on an **assumed** arm — `then` — and marked as such
(§6.14). Stated or assumed, nothing of it starts before the condition exists (§2).

**What is checked.**

- Every branch the expansion reaches must have an arm: stated here, read off a
  literal condition by the scheduler itself, or — for a condition produced during the
  run — assumed until it is stated. Otherwise `branch_arm_unknown`: a condition that
  is an entry input no entry decides.
- An arm stated for a branch with a literal condition must be the one the literal
  takes (`arm_mismatch`).
- A path that names no branch of this expansion — no branch there, or an invocation
  that is not there — is `arm_unknown_node`. One naming a branch inside an arm the
  expansion did not take is not: that branch does not occur, and nothing reads it.
- A branch is named once (`duplicate_arm`), and `arm` is `then` or `else`
  (`unknown_arm`).

A different arm is a different graph and fingerprint, so `arms` is carried and echoed
exactly as `lengths` is. A run that states an arm during a joint plan therefore also
drops that job's `fingerprint` from the roster, and its `bound` with it — the promise
was made for the arm assumed (§6.11) — and the next plan writes both again.

#### `loops`

```yaml
  loops:
    - node: [Clean]          # required: the node path of a do_while node
      count: 3               # required: how many invocations are decided (>= 1)
      ended: false           # required: whether that is all of them
```

A `do_while` is expanded with as many invocations as are decided (§2). Each entry
says how many that is for one loop and whether the last of them ended it: `count: 3,
ended: false` -- three invocations, and whether a fourth follows is not known yet;
`ended: true` -- three, and that is all. The run writes it, as each condition is
recorded -- one invocation more, or the end -- and before the run for a loop whose
conditions it holds at the boundary. A loop with no entry has one invocation decided.

**What is checked.** A count larger than a literal `max_iterations`, `ended: false` at
that limit, or a count a literal condition contradicts is `loop_count_mismatch`; a path
that names no `do_while` of this expansion is `loop_unknown_node` -- not one inside an
arm not taken or inside an invocation not made, which does not occur. A loop is named
once (`duplicate_loop`). A run that states a loop during a joint plan drops the job's
`fingerprint` and `bound` exactly as for an arm.

### 6.14 Decision

```yaml
- kind: decision
  job: one                      # as on any activity (§6.11)
  start: 5                      # = end: the producer's planned end
  end: 5
  node: [Each, 0, Choose]       # the branch
  arm: then                     # the arm planned
  assumed: true                 # false where expansion.arms states it
  condition: {node: [Each, 0, Look], port: dirty}   # where the condition comes from

- kind: decision                # a loop's (design.md D65)
  start: 10
  end: 10
  node: [Clean]                 # the do_while
  iteration: 0                  # after this invocation
  arm: exit                     # planned to end there
  assumed: true                 # false where expansion.loops says it ended
  condition: {node: [Clean, 0, Read], port: dirty}

- kind: decision                # a traversal's length (design.md D70)
  start: 3
  end: 3
  node: [Redo]                  # the map or fold
  length: 1                     # the invocations planned, in place of an arm
  assumed: true                 # false where expansion.lengths states it
  condition: {node: [Inspect], port: redo}   # where the length is read
```

A traversal's marks the moment the value its length is read from exists, and how many
invocations are planned there -- one, `assumed`, until the run counts the value. Nothing
of the traversal starts before it.

A loop's marks the moment its last invocation's condition is settled, and that the
loop is planned to end there (`arm: exit`) -- `assumed` until `expansion.loops` says
it ended. Its time, like a branch's, is when everything the condition waits for is
planned to have ended (§2).

A `decision` marks a branch whose condition is produced during the run and has not
been produced yet (§2): the moment nothing of the branch may start before — its
producer's planned end — and the arm planned there, `assumed` where the run has not
stated it (§6.13). It is not an activity anything runs, takes no time, and holds no
machine or spot.

**Derived, never read back.** The plan renders one for every such branch on every
solve, from the workflow, the way it renders relays. A document given to the
scheduler may carry them, as any plan fed back does; whatever they say — a `status`
included — is not read. Once the producer has finished there is nothing left to wait
for, and the branch has no `decision` in the plan.

### 6.15 Gate

```yaml
- kind: gate
  job: one                      # as on any activity (§6.11)
  start: 9                      # = end: a gate takes no time
  end: 9
  node: [Each, 0, Choose, "@out", cup]   # the region's path, "@out", the port
  spot: scope.stage             # an Object's gate: where it waits

- kind: gate                    # a Pure Data gate holds nothing
  start: 10
  end: 10
  node: [Clean, "@out", exhausted]
```

A gate is where a branch or `do_while` whose condition is produced during the run
(§2) hands something on (design.md D66) -- and where a `fold` whose length is made
during the run hands on the Objects it carries (D70). An Object leaves through a **holding** gate:
it is moved there by at most one move -- a single leg, never a chain (§6.4.1) -- and
waits there, on `spot`, until what follows takes it. A Pure Data value leaves through a
gate that holds nothing. Every gate starts after the region's decision -- the end of its
condition's producer -- and after what it hands on was made, so whatever takes from a
gate is after the decision too, read off the structure. Its ports are `in` and `out`;
a move into a holding gate ends at its `in`, a move out of it starts at its `out`, as
any arc endpoint (§6.4) does.

**Planned, never run.** The plan renders one for every gate of the expansion, from
the workflow, as it renders relays. Nothing dispatches one and a run never stamps
one; a replan reads whether one has been passed off its history instead: a gate is
behind the run once everything it waits for has completed and its Object, if any,
has landed, at the latest of those ends -- and is then written `status: completed` at
that moment, by the scheduler itself -- and it is planned at or after `now` otherwise.
Whatever a document given to the scheduler says on a gate entry is not read.

A holding gate of a region decided by now keeps its Object where it was left: one
candidate spot per spot the region's last step can leave it on, reached by a same-spot
hand-over. One of a branch still undecided waits where one of the branch's candidates
says (§9.3, §6.16): a spot every arm reaches in at most one move and from which what
follows can take it -- looking through any gate that only holds it on the way, such
as a loop's after an invocation ending in the branch, to what follows that one; and
such a gate then waits where the branch's does. A region decided before the run -- a literal condition, or one the
boundary decides -- has no gates, and its plan is what it always was.

🔴 **A different fingerprint.** The gates are part of the expanded graph, so a
workflow with a region decided during the run has a different fingerprint (§6.11)
from 0.17.0 on than it had before: a document planned by an earlier release
re-promises such a job on its first replan. A workflow without one is unchanged.

### 6.16 Reservation

```yaml
- kind: reservation
  job: a                        # as on any activity (§6.11)
  start: 13                     # the window: the region's decision, or its first start
  end: 25                       # ... to the start of the last of its gates
  node: [Clean]                 # the region: a branch or do_while decided during the run
  spots: [reader.slot, sink.basin]
```

What a branch or `do_while` whose condition is produced during the run (§2) keeps for
itself while its outcome is open (design.md D66). Nothing that is not the region's own
work is on those spots inside the window, so whichever outcome the run sees, what the
region may yet need is free when it needs it: a plan made on an assumed outcome can only
get later when the outcome is another, never stuck. The region's own work -- its
activities and gates, every move into, inside or out of it -- is on them as it likes.
So is **history**: what has run or is running, and an Object resting where it left it,
is not the reservation's to move -- until the move that takes it away, including any gate
it waits in on that same spot on the way (nothing runs a gate, so waiting in one there is
the same stay). Where work overran onto a kept spot, the replan plans
on around it rather than finding no plan; what the reservation still guarantees is then
the future it places, not the past it inherited.

- **The window.** A branch keeps its spots from its decision (the end of its
  condition's producer) to its exit (the start of the last of its gates, §6.15); a loop
  from its first start to its exit, since its next invocation may want any of them
  until the last condition says it ends. Never from before `now`: what has run is
  history. A window that has closed keeps nothing and is not rendered.
- **The spots.** A branch keeps the spots of one of its **candidates** (§9.3, the local
  plan): both arms', and the spot each gate's Object waits on -- the arm planned is held
  to the candidate's modes, and which candidate is the solve's choice, among those the
  environment's interchangeable machines offer. A loop keeps the spots of the modes its
  last invocation runs in -- the next runs the same -- and those of the candidates of
  the undecided branches inside it; and of each branch inside it that the run has
  already decided, the spots of one of its candidates (the solve's choice), since the
  next invocation decides that branch again; and its holding gates wait only on spots its next
  invocation can be reached from. A loop that cannot be reached from anywhere it leaves
  its Objects is `arm_unplannable`.
- **A fold** whose length is made during the run, while that length is assumed, and that
  carries an Object, keeps the spots of the modes its last invocation runs in from when
  the length is counted to its gates (design.md D70): another invocation runs there if
  the count says so, and the Object it carries waits in a gate until what follows takes
  it. A `map` keeps nothing: it carries nothing from one invocation to the next.
- **Two regions** keeping one spot, neither inside the other, take turns: their windows
  do not overlap. A region inside another keeps its spots within the outer one's.

A region decided -- a branch whose arm is stated, a loop that has ended -- keeps nothing;
neither does a branch something of which has started (it is decided in all but name),
nor a region of a job that has stopped (§6.2). The constructed planner's forward passes
(`greedy`) do not keep reservations. A first plan that has one is built from the walk of
`objects_deadlocked` (§10.4) made with every region's window kept -- nothing outside the
region is put on or moved onto its spots while it is open, it opens only when nothing
outside it is on them, and two windows sharing a spot, neither inside the other, are not
open together -- in which each branch's candidate and each loop's modes are choices of
the walk; the order found is laid out as a previous plan is (below). So is the order of
each forward pass made as if no region kept anything, where it lays out with the windows
kept and survives the read-back; the best of these by the plan's objective is the plan
(design.md D71) -- the walk takes one Object through to its end before the next, so its
order alone runs jobs that share a machine nearly one after another. Where no order
keeps them the plan is refused (`reservation_deadlocked`); a plan with history and no
previous plan is declined (`planner_unsupported`). On a replan the previous plan is laid out again instead (§4.9)
-- in its order on every spot, with every window opening only once the windows it
followed have closed, and with every window in its place against the rest of the work
on its spots: what used them before it opened has left before it opens, and what used
them after it closed waits for it to close -- with what a decision changed since spliced
in (§4.9), and offered where it keeps what it reports; that is also the solver's
starting point and the constructed fallback of §4.9 for such a plan.
A plan with no undecided region has no reservation and is what it always was. Rendered
on every plan, from the workflow and the solve; never run, and never read back.

## 7. Execution status

The execution status is the replanning input. It is the **same document as the
execution plan (§6)**, used with `now` set (the replan discriminator, required for
a replanning input, §9.3), a `status` on each started activity, and the
`interface` boundary constraint (§6.8), the `expansion` lengths (§6.13) and the
`inventories` starting levels (§6.10) carried through unchanged; see §6, and the status example in §6.7. Entries that are
`pending` or carry no `status` are ignored and re-derived from the workflow, so a
prior plan can be fed back verbatim (§6.2).

**Fixed parts are historical facts.** A `completed` / `running` activity or
transport is pinned from its *reported* assignment — a processing's echo
(`mode` / spots / `devices` / `consumption`), a transport's route (`from_spot` /
`to_spot` / `transporter`), a replenishment's `device` / `replenisher` / `amounts` —
and is **not** re-validated against the current environment.
Only pending work is resolved and optimised against the current env. So a device
can be removed from the environment between replans (its process mode dropped, its
device / spot / transport routes kept) without invalidating the history that used
it — which is exactly how a re-route is triggered (§9.3).

This is why a started activity has to carry enough of its own assignment to be read
without the environment. Resource levels are reconstructed by replaying the history
(§4.7.2), and the mode a completed activity used may be exactly the one a replan has
just removed — so what it consumed travels with it, in the `consumption` echo
(§6.3). The same reasoning makes `amounts` required on a finished replenishment
(§6.9): the environment says what a refill *would* have added, the history says what
it did.

**The history must be complete.** Because levels are replayed rather than reported,
a status that omits completed activities does not describe the same inventory as the
run it came from. A status is expected to carry every activity that has started
since the run began.

**Started transport into a pending successor is normalized, not rejected.** When a
committed transport has delivered (or is delivering) an Object to a spot but its
destination processing is still pending — e.g. that device just became
unavailable — the scheduler inserts a relay (§6.4.1) at the arrival spot and a
pending re-transport leg to the destination, whose mode is then free to be
re-chosen. The re-transport is a zero-distance hop if the destination stays put,
or a real move to the re-routed spot. Repeated re-routes chain (relay after
relay); a spot may be revisited (distinguished by `seq`). When the re-transport is
a zero-distance hop (the destination stays put), it and its relay are folded out
of the rendered output as a no-op (§6.4.1); the committed leg then delivers
straight to the destination.

## 8. Identifiers

### 8.1 Syntax

All ids defined by the environment (device, spot, transporter, replenisher,
resource) and the scheduler-generated replenishment activity `id` (§6.9) use the v0
identifier grammar:

```text
[A-Za-z_][A-Za-z0-9_]*
```

ASCII, case-sensitive. Note the grammar allows `_` but **not `-`**, and `.` is
excluded (reserved as the separator for qualified spot ids, §8.2). The v0
reserved-word list applies to the workflow, not to environment-local ids.

Process names and port names are **referenced from the workflow** and therefore
follow the v0 rules for those positions.

### 8.2 Uniqueness and namespaces

- **device id** — unique among devices.
- **transporter id** — unique among transporters.
- **replenisher id** — unique among replenishers.
- **spot** — a spot name is unique within its device. The globally unique spot id
  is the qualified form `<device>.<spot>`. Both `modes` and `transports` reference
  spots by the qualified form (a mode may name several devices, so a bare local
  name would be ambiguous).
- **resource** — a resource name is unique within its device. The globally unique
  resource id is the qualified form `<device>.<resource>`, used by a mode's
  `consumption` (§5.5) for the same reason spots are qualified there. Where the
  device is already named by the surrounding structure — `inventories.levels`
  (§6.10), a replenishment's `amounts` (§6.9) — the bare name is used.
- **No two machines may share an id** — this is an **error**. Devices,
  transporters and replenishers are all machines, and at execution time a machine
  is taken out of service by id alone: the set of unavailable machines names ids,
  not kinds. A shared string makes them indistinguishable there, so downing one
  would silently down the other.
- **Any other cross-kind coincidence is allowed**: a spot or resource name may
  coincide with a machine id, a spot name may coincide with a resource name on the
  same device, and a port name may coincide with any of them (port names live in a
  per-process, per-direction namespace — v0 §2.4). A spot is only ever referenced in
  its qualified form `<device>.<spot>` and a resource in `<device>.<resource>` or
  under a key that names its device, so neither is mistaken for a machine — and the
  two qualified forms are told apart by the section they appear in, not by their
  shape. Such a coincidence is permitted but **should raise a warning** for
  readability.

## 9. Validation

Validation splits into **schema validators** (shape only, standalone) and
**execution-layer validation** (needs the workflow or solvability).

`ofplang.schedule` provides a schema validator for each document it defines: the
execution environment definition (§9.1) and the execution document — plan or
status (§9.2). Each checks only the shape of its own document and does not read the
workflow; `ofplang.validate` is not involved.

Diagnostics follow the same convention as `ofplang.validate`: stable **error
codes** with a `file:line:col` source position (§10). Each diagnostic has a
`severity` of `error` or `warning`; warnings (e.g. cross-kind id coincidence, §8.2)
do not make a document invalid. The codes are shared across `ofplang.schedule`'s
own validators, but are a separate catalog from `ofplang.validate`'s.

**A mapping key must not repeat.** YAML permits a repeated key and resolves it
last-wins, so a document that repeats one is read as something other than what it
appears to say. Both validators reject it (`duplicate_key`), wherever in the
document it occurs, and report one diagnostic per repeated key positioned at its
last entry. The one exception follows from §9.4: inside the payload of an `x-`
extension key nothing is checked, so a repeat nested there is not reported —
though a repeat *of* the extension key itself is, since that a key appears twice is
a property of the document rather than an interpretation of the payload.

**Execution-layer validation** (§9.3) covers everything that needs the workflow or
depends on solvability. The execution layer reads the workflow itself with
`ofplang.schedule`'s own minimal parser — extracting only what it needs (process
kinds, type domains, per-port Object-bearing-ness).

**Who checks what.** Three kinds of check, three owners, across the toolchain:

1. **Is the workflow valid v0** (structure, types, references, linearity, phase) —
   `ofplang.validate` alone. The CLIs run it once at their front door; the reader
   runs it again on the document it is handed, keeping only the findings it answers
   with (below). `--no-validate` skips the front door, not the reader.
2. **Can this scheduler plan it** (the supported subset §2, lengths known before the
   run, `interface` bindings, solvability) — this package, §9.3.
3. **Are the values right at run time** (a value's type, contracts, an `each` length
   only a value shows) — the runner (`ofplang-run`).

The scheduler reads the workflow **assuming it is valid v0, without assuming it was
given valid v0**: the library API (`schedule`, `schedule_jobs`) and `--no-validate`
both hand it whatever the caller has. Where its own reading would otherwise drop
something without a word -- a binding it cannot resolve, an input nothing binds, an
output never returned -- it refuses instead.

It does not decide that itself. It asks `ofplang.validate` and keeps the findings
whose code is in its refusal vocabulary (`scheduler/guards.py::REFUSED`, §10.4): the
codes naming something its reading would lose. So the code it gives is validate's own
and the two cannot describe one mistake in two ways, nor disagree about a document.
A finding outside that vocabulary is validate's to report at the front door and not
the reader's -- it reads and plans such a document, which is the narrower of the two
directions and the safe one. Completeness remains `ofplang.validate`'s.

### 9.1 Schema validator — the environment definition (shape only)

- Identifier syntax (§8.1) and per-kind uniqueness (§8.2); two machines (device,
  transporter, replenisher) sharing an id is an error, any other cross-kind
  coincidence raises a warning.
- Required sections present (`time`, `devices`, `processes`); `devices` non-empty;
  each process has at least one mode.
- Value constraints: a processing `duration` is a positive YAML integer, a
  transport `duration` is a non-negative YAML integer, a replenishment `duration` is
  a positive YAML integer (`nonpositive_duration`); a resource `capacity` and a
  `consumption` amount are positive YAML integers (`nonpositive_value`);
  `time.unit` is a non-empty string.
- Retired sections: `objective` is rejected with `objective_in_environment` (§5.8),
  its shape unchecked.
- Env-internal references: each `transports.transporter` is a defined transporter
  (or null, §5.4);
  each `replenishments.replenisher` is a defined replenisher and its `device` is a
  defined device that declares `resources`; every entry of a mode's `devices` is a
  defined device; every `from` / `to` and every `input_spots` / `output_spots` value
  is a well-formed qualified spot `<device>.<spot>` (exactly one `.`) naming a
  defined device and a spot defined on it; every `consumption` key is a well-formed
  qualified resource `<device>.<resource>` naming a defined device and a resource
  declared on it.
- Duplicate detection: duplicate ids within a kind (two devices, two transporters,
  two replenishers, or two spots on one device sharing an id); two machines sharing
  an id (§8.2); duplicate `transports` entries for the same `(transporter, from,
  to)`; duplicate `replenishments` entries for the same `(replenisher, device)`.
  Resources need no rule of their own: they are keys of a mapping, so a repeat is a
  repeated mapping key and is already `duplicate_key` (§9).
- Intra-mode spot rules: within a mode, input ports do not share a spot, output
  ports do not share a spot, and every referenced spot's device is one of the
  mode's `devices`.
- Intra-mode resource rules: every device named by a `consumption` key is one of the
  mode's `devices`, and no amount exceeds that resource's `capacity` (§4.7.1). Both
  are decidable from the environment alone, so they belong here rather than in the
  execution layer.
- **Unknown or extra keys are errors**, except keys using the reserved `x-`
  extension prefix (§9.4), which are ignored.

### 9.2 Schema validator — the execution document (shape only)

The same shape-only approach applies to an execution document (§6), used as a plan
or a status. Cross-document checks (that a `node` / `arc` / `process` exists in the
workflow, or that a spot exists in the environment) are execution-layer (§9.3).

- Top level: `activities` is required; `time` / `now` / `jobs` / `outcome` /
  `objective` / `interface` / `expansion` / `inventories` / `meta` are optional. Unknown or extra keys are
  errors, except reserved `x-` extension keys (§9.4), which are ignored. (That
  `inventories` is *required* when the resource model is in effect depends on the
  environment, so it is execution-layer, §9.3.)
- `now` (if present) is a non-negative integer; `outcome` (if present) is one of
  `optimal` / `feasible` / `infeasible` / `unknown`; `objective` (if present) has a
  `kind` accepted exactly as the environment's is (§9.1) — the two documents must
  agree on it, since a plan is fed back as the next input (§6.2) — and a `value` of
  the shape that `kind` implies: a non-negative integer for a single stage, a list
  of them of the same length for several. Where `kind` itself is malformed, `value`
  is checked as a scalar and no second diagnostic is raised for the same field.
- `inventories` (if present): `levels` is required and is a map of device id to a
  map of resource name to a non-negative integer; `at`, if present, is a non-negative
  integer. No other key is accepted. (That the devices and resources exist, that no
  level exceeds its capacity, and that `at` is not in the future, are execution-layer,
  §9.3.)
- `jobs` (if present): a list of mappings, each carrying a required `id` that is an
  identifier (§8.1) and unique in the list (`duplicate_job_id`); optional `release` and
  `bound`, non-negative integers; an optional `fingerprint`, a string; and an optional
  `interface` and `expansion`, each checked exactly as the top-level one is (§6.8,
  §6.13). No other key is accepted. Whether the workflows the scheduler was given are the ones named here,
  and whether each matches its fingerprint, are execution-layer (§9.3,
  `job_roster_mismatch` / `job_workflow_mismatch`) — they need the caller's inputs, not
  just the document.
- `occupied` (if present): a list of mappings, each with a required `spot` that is a
  well-formed qualified spot and a required `since` that is a non-negative integer. No
  other key is accepted — an entry says a spot is held and nothing more (§6.12) — and
  no spot is named twice (`occupied_duplicate_spot`).
- `interface` (if present): `inputs` / `outputs` (each optional) are maps of a port
  identifier to a qualified spot, or to a list of bindings (an Array port's elements,
  §6.8) nested to any depth; every spot value is a well-formed qualified spot
  (`<device>.<spot>`, exactly one `.`). (That a port is an Object-bearing boundary
  port, that the nesting is the port's, and input-completeness / spot uniqueness /
  spot existence, are execution-layer, §9.3.)
- `expansion` (if present): `lengths` (optional) is a list of mappings, each with a
  required `node` (a node path, which may be empty — the boundary), a required `port`
  (an identifier), an optional `index` (a non-empty list of non-negative integers, as
  on an arc endpoint, §6.4) and a required `length` (a non-negative integer). No other
  key is accepted, and no position (`node`, `port`, `index`) is named twice
  (`duplicate_length`). (That the position is a Pure Data Array entry input of the
  workflow is execution-layer, §9.3.) `arms` (optional) is a list of mappings, each
  with a required `node` (a non-empty node path) and a required `arm` (`then` or
  `else`, `unknown_arm` otherwise); no other key is accepted, and no branch is named
  twice (`duplicate_arm`). (That the path is a branch of the workflow is
  execution-layer.) `loops` (optional) is a list of mappings, each with a required
  `node` (a non-empty node path), a required `count` (an integer of at least 1) and a
  required `ended` (a boolean); no other key is accepted, and no loop is named twice
  (`duplicate_loop`). A `decision`'s `arm` is `then` / `else` or `continue` / `exit`,
  and its `iteration` (a loop's) a non-negative integer.
- Each activity: `kind` is required and is `processing`, `transport`, `relay`,
  `replenishment`, `decision`, `gate` or `reservation`; `job` (if present) is an identifier (§6.11) naming an entry of the
  `jobs` roster (`unknown_job`, which also covers a `job` in a document with no
  roster) and is accepted on every kind but `replenishment`, which belongs to no job
  (§6.9) — and where the roster *is* present, every other kind must carry one
  (`missing_required_field`);
  `status` (if present) is `pending` / `running` / `completed` / `failed` /
  `cancelled` (the last two are terminal, §6.2); `start` and `end`
  are required non-negative integers with `end >= start`. Unknown keys are errors
  (reserved `x-` extension keys excepted, §9.4).
  - processing: `process`, `mode`, and `node` (a non-empty list of identifiers) are
    required; `devices`, `input_spots`, `output_spots`, `consumption`,
    `device_access` are optional (`consumption` is a map of qualified resource id to
    a positive integer; `device_access` is a boolean, §6.3).
  - transport: `from_spot`, `to_spot` (qualified spots) and `arc` (`from` / `to`,
    each `{ node: <list>, port: <id> }`, with an optional `index` — a non-empty list
    of non-negative integers, §6.4) are required; `transporter` is required
    unless the move is same-spot (`from_spot == to_spot`), where it may be omitted
    (§6.4), and its value is a transporter id **or null** (a move no transporter
    carries, §6.4); `seq` (if present) is a non-negative integer. A **boundary** transport's
    `arc` has one endpoint with an **empty** node path (`node: []`, the workflow
    interface, §6.4/§6.8); an empty node path is allowed there (but not as a
    processing `node`, which stays non-empty). More than one transport
    may carry the same `arc` (the legs of a multi-leg move, §6.4.1).
  - relay: `arc` (as above), `spot` (a qualified spot), and `seq` (a non-negative
    integer) are required; `end` must equal `start` (`relay_nonzero_duration`
    otherwise).
  - replenishment: `id` (an identifier, unique among the document's activities),
    `device` (an identifier), `replenisher` (an identifier) and `amounts` (a
    **non-empty** map of resource name to a positive integer) are required; `node`
    must not appear.
  - decision: `node` (a node path), `assumed` (a boolean) and `condition` (an arc
    endpoint's shape, `{ node, port }` with an optional `index`) are required, and
    `arm` unless `length` (a non-negative integer, a traversal's) is given;
    `iteration` (a loop's) is optional (§6.14).
  - gate: `node` (a node path that names a gate, `@out` included, §6.3) is required;
    `spot` (a qualified spot, an Object's gate) is optional (§6.15).
  - reservation: `node` (a region's node path) and `spots` (a non-empty list of
    qualified spots) are required (§6.16).
- Form rules: identifiers match `[A-Za-z_][A-Za-z0-9_]*`; a qualified spot has
  exactly one `.` with identifier parts, as does a qualified resource; a node path
  is a non-empty list of identifiers, each optionally followed by one non-negative
  integer iteration index (§6.3) — an index at the start, after another index, or
  below zero is `invalid_node_path`.

### 9.3 Execution-layer validation (needs the workflow / solvability)

Not part of a schema validator; checked by the execution layer while building the
solver instance. The catalog of codes these checks emit is §10.4.

The scheduler is capability-driven by the processes it actually schedules: it
expands the entry composite — flattening nested composite invocations by splicing
dataflow across their boundaries, and `map` / `fold` / `do_while` nodes into their
invocations, `branch` nodes into an arm —
into the atomic, in-scope invocations it will run and validates the capability of
each. Existence, atomic-ness, and scope (§2) hold by construction for those
invocations (an atomic process with an
Object-bearing Array port is diagnosed separately as `unsupported_feature`, a
recursive composite definition as `recursive_process_dependency`, and a traversal whose length
is not known before the run as `array_length_unknown` / `each_length_mismatch`, none
being scheduled). Capabilities declared in the
environment for processes the workflow never invokes are not checked.

- **Against the workflow** — for each invoked process, its capability's modes are
  checked port by port against the process's signature. A mapped port the process
  does not have is `unknown_process_port`; a port mapped on the wrong side (an
  output under `input_spots`, or an input under `output_spots`) is
  `wrong_port_direction`; a Pure Data port given a spot is `pure_data_port_mapped`
  (only Object-bearing ports occupy spots).
- **Coverage / completeness**: every atomic process actually invoked by the
  workflow has at least one mode (`no_capability` otherwise), and every mode maps
  every Object-bearing port of its process (`mode_ports_incomplete` otherwise).
- **Reachability / solvability**: for each Object-bearing arc, a feasible
  combination of endpoint modes and a route — some transporter, or the
  transporter-less route (§5.4) — that can move between the chosen spots exists
  (`arc_unreachable` otherwise). This depends on mode selection and is a solvability
  concern, not a schema check. A **boundary** arc (§6.8) is included: no route able
  to move between its boundary spot and the consuming/producing mode's spot is
  likewise `arc_unreachable`. An **unbound** final output cannot reach that error —
  its boundary spot is chosen from what its producer can reach, and staying put is
  always among the choices — so this bites only a spot the document named.
  - A route may take **several legs** through relays (§4.5). How many are permitted
    is the scheduler's to offer and is not part of the document: one leg per arc is
    the default, and a scheduler that offers more finds a route where one offering
    fewer reports `arc_unreachable`. Neither answer is wrong about the laboratory;
    they are answers to different questions about it. An endpoint mode pair beyond
    what is offered is simply not among the arc's routes, so an arc keeps whatever
    pairs it can serve rather than being refused for the one that is out of reach.
  - Whether a document's *reported* route actually exists in the environment is
    **not** checked, for a transporter-less leg no more than for any other: a
    completed leg is history, and a replan may withdraw the very route it took
    (§6.6). The requirement that the `transporter` key be written (§6.4) is what
    keeps a forgotten one from reading as a deliberate one.
- **Interface** (§6.8): each bound port is an Object-bearing boundary port of the
  workflow on the correct side — an entry input under `inputs`, a final output
  under `outputs` (`interface_unknown_port` if it is not that port, or is mapped on
  the wrong side; `interface_pure_data_port` if the port is Pure Data). Each spot it
  names exists in the environment (`unknown_device` / `unknown_spot`, reused from
  §9.1). Its shape is the port's — one spot for an Object, lists nested as deep as an
  Array port's Arrays (`interface_shape_mismatch`) — and it binds exactly the elements
  that cross the boundary (`interface_length_mismatch`). No two bindings on the same
  side (two `inputs`, or two `outputs`), nor two elements of one, bind the same spot
  (`interface_duplicate_spot`). Every Object-bearing entry input must be bound
  (`interface_input_missing` otherwise). An output binding may be omitted, and each
  omitted one is reported (`interface_output_unbound`, a warning): the output is then
  bound to a spot the scheduler chooses, so the section is checked and applied whether
  or not the document carries it (§6.8).
- **Expansion** (§6.13): each length at `node: []` names a Pure Data Array entry input
  of the workflow (`length_unknown_port` if no entry input has that name, its type is
  not an Array, or an `index` is deeper than it nests or past the length stated around
  it; `length_on_object_port` if it is an Array of Objects); one inside the workflow
  names a value whose length a traversal reads (`length_unknown_node` otherwise).
  A traversal whose length is assumed (§2) is checked with **one invocation more**, as a
  loop going on is (`arm_unplannable`). A length that
  nothing traverses is not reported, and neither is an Array with no length that
  nothing traverses. Every branch the expansion reaches has an arm — stated in `arms`,
  read off a literal condition, or assumed for a condition produced during the run
  (`branch_arm_unknown` otherwise); a stated arm agrees with a literal condition
  (`arm_mismatch`) and names a branch of this expansion, or one inside an arm it did
  not take (`arm_unknown_node` otherwise).
- **The arm not planned** (§2, §6.13): a branch planned on an assumed arm may still
  take the other, which no solve looks at. Each such branch is switched to its other
  arm — one at a time, the rest as planned; a branch that appears only on that arm is
  switched the same way, with the arm it lies in held — and that expansion is read,
  built and normalized, and put through the checks settled without a solve
  (`arc_unreachable`, the places for finished products, the stocks that cannot be
  refilled, a process with no capability), beside the other jobs as they are. A finding
  there is `arm_unplannable`, naming the branch, the arm and what was found.
  Each such branch is then **planned locally** (design.md D66): every outcome -- the
  arm planned, the other, and the arms of branches inside it -- on its own, within the
  spots it uses, with each Object it hands on left on a spot of its gate (§6.15) that
  every outcome reaches in at most one move, or stays on. A branch with no such plan --
  no spot all its outcomes reach, or an outcome that cannot be got through within its
  own spots -- is `arm_unplannable` too. The local plans favour the arm planned, then
  the others, and are carried over machines the region cannot tell apart (at most eight
  copies; a gate, a boundary node or a held spot, §6.12, on a machine's spot goes with
  the machine, so a machine with a spot held is told apart by the hold); what they
  find is what the plan keeps for the region (§6.16), so the local plan is made on
  **every** plan, whether or not the checks above are asked for. A caller
  may skip the check (`check_arms`): a run does, on a replan where nothing it reads
  has changed. A loop planned to end where it is is checked going on, **one invocation
  more** -- not up to its limit, and not at all once a literal limit is reached. A
  branch or loop that appears only there and is the boundary's to decide is read both
  ways: a branch on each arm, a loop ending where it is and going on one more.
- **Loops** (§6.13): each entry of `expansion.loops` names a `do_while` of this
  expansion, or one that does not occur (`loop_unknown_node` otherwise), with a count
  the loop can have (`loop_count_mismatch` otherwise). A loop whose count nothing
  settles or states is `loop_count_unknown`.
- **Inventories** (§6.10): the resource model is in effect, unless it has been
  disabled (§4.7.3), when **some mode of some invoked process declares
  `consumption`**. Declaring `resources` on a device is not enough on its own: a
  stock nothing draws on constrains nothing, and an environment should be free to
  describe what a device holds without obliging every document written against it
  to state a level. When the model is in effect, `inventories` is required
  (`missing_inventories` otherwise); an empty
  `levels` is a valid answer meaning every stock is empty at that moment. Each device
  and resource named exists in the environment (`unknown_device` /
  `unknown_resource`) and no level exceeds its `capacity`
  (`inventory_exceeds_capacity`). `at` may not be later than `now`
  (`inventory_moment_in_future`): the history can only have happened before the
  present. Device and resource *declarations* survive a re-route — only modes and
  routes are withdrawn from an environment (§7) — so these checks stay strict across
  replans, exactly as the `interface` spot checks do.

The execution document is always **normalized** against the instance (building the
augmented instance the solver runs) after these checks, emitting the codes in
§10.4 — an initial plan is the degenerate case with empty history and `now = 0`, so
there is no separate path (§6.1). Reachability (`arc_unreachable`) is checked per
**pending** leg of the normalized instance (so on an initial plan, per arc): a
committed transport with no direct current-env route (it re-routes through a relay)
is not falsely rejected. Boundary arcs normalize uniformly (a committed boundary
leg is pinned like any committed leg; a pending one is re-derived).

- **Reference time**: a document with started (`completed` / `running`) activities
  must set `now` (`status_missing_now` otherwise); with no started activities `now`
  defaults to 0.
- **Provenance resolves**: each started (`completed` / `running`) processing's
  `node` matches a workflow activity (`status_node_unknown` otherwise) and each
  transport leg's `arc` matches a workflow arc (`status_arc_unknown` otherwise);
  no processing is fixed twice, and no transport leg repeats an (`arc`, `seq`)
  (`status_duplicate` otherwise). `pending` / relay / status-less entries are
  ignored and regenerated (relays and re-transports are derived from the
  committed legs), so a prior plan feeds back verbatim.
- **Fixed parts are pinned, not re-validated**: a fixed processing is pinned from
  its echo, falling back to the current env's mode of the reported id, and erroring
  only if neither resolves (`status_mode_unknown`); a fixed transport leg is pinned
  from its reported route. Neither is checked against the current env's options —
  a removed device does not invalidate committed history.
- **Consistency with `now`**: a `completed` activity ends at or before `now`, and
  a `running` activity starts at or before `now` (`status_time_inconsistent`
  otherwise). A `running` activity whose expected finish is already past `now` is
  a legitimate overrun and is not rejected (§6.2, clamped in FORMULATION §9).
- **Chain consistency**: a committed transport leg's source processing is
  completed, and each leg departs from the spot the previous leg arrived at
  (`broken_transport_chain` otherwise).
- **Replenishment history**: a started replenishment is matched by its `id`, and no
  `id` repeats (`status_duplicate`). A `pending` replenishment is ignored and
  regenerated like any other pending work, so it is not an error to carry one.
  Started replenishments are pinned from their reported `device` / `replenisher` /
  `amounts` and, like every fixed part, are not re-validated against the current
  environment.
- **Resource levels replay**: the level of each resource is `inventories.levels`
  less what every started processing consumed, plus what every finished
  replenishment added — counting only the events at or after the moment those levels
  are the levels of, which is `(at, `**start phase**`)`: a refill landing exactly at
  `at` is already in them, a draw beginning then is not (§4.7.2). A started processing's consumption comes from its
  `consumption` echo (§6.3), falling back to the current environment's mode of the
  reported id — the same fallback, read as one unit, that pins the mode itself, so a
  consumption that resolves by neither route is reported as `status_mode_unknown`
  rather than by a code of its own. If replaying the history drives any level outside
  `[0, capacity]`, the reported history and the environment disagree and the
  document cannot be replanned (`status_inventory_inconsistent`). A `running`
  replenishment has not landed: its `amounts` become a fixed increase at its end,
  and it is this check that rejects an input whose completion alone would overflow
  the resource.

- **Jobs** (§6.11), where the document has a roster. Every job the roster names,
  other than any the caller says is **leaving**, must be among the workflows handed
  to the scheduler, compared as sets (`job_roster_mismatch`); a workflow the roster
  does not name is a job arriving now, which is not an error. Each entry's
  `fingerprint`, where it has one, must be
  the digest of the workflow handed over for it (`job_workflow_mismatch`) — matching
  a history against the wrong workflow would pin it onto activities that never ran
  it. A top-level `interface` is refused when the call names jobs
  (`multi_job_interface`): it binds one workflow's ports, and a joint plan carries
  one per job. So is a top-level `expansion` (`multi_job_expansion`), for the same
  reason. Across jobs, a shared **entry** spot is a warning where the releases
  differ (`interface_shared_input_spot`) — whether they leave the first job's material
  time to be collected is the solver's to decide — and an error where they coincide
  (`interface_simultaneous_input_spot`), both samples being on the spot at that instant
  however the work is arranged. A shared **final-output** spot is an error
  (`interface_shared_output_spot`): a delivered Object holds its spot to the end of the
  plan, so the document can only come true if one of the jobs fails to deliver, and a
  plan that succeeds only on a failure is not one to accept. A job that is not going to
  deliver leaves the plan instead (§6.11).
- **Promises and stopping** (§6.11, §6.2). A promise that no schedule can keep is
  relaxed and reported (`job_bound_relaxed`, a warning: a plan is still produced). If
  nothing can be planned even with every promise lifted, the job whose removal would
  let the rest be planned is named (`jobs_not_plannable_together`) — a report, never a
  removal. And a document is refused as unreplannable only when **every** job has
  stopped (`terminal_status_not_replannable`); one stopped job among several is
  ordinary input, not an error.

### 9.4 Implementation extension keys (`x-`)

A key using the reserved `x-` prefix is an **implementation extension point**: an
implementation may attach vendor- or deployment-specific data under such a key
without it being an unknown-key error. Extension keys are **ignored** by this
specification — their presence, shape, and semantics are not defined here, their
values are never validated (no type, reference, or null checks apply inside an
`x-` subtree), and a document is not required to carry any. The single thing checked
about an extension key is that the key itself does not repeat (§9) — a property of
the document, not of the payload.

Extension keys are admitted only at **closed mapping positions** — the same
positions where the schema otherwise enforces a fixed key set: the environment
top level and its `time` / device / transporter / transport / process / mode
mappings (§9.1); and the execution-document top level and its `time` /
`objective` / `interface` / `expansion` / length-entry / arm-entry / activity mappings (§9.2). They are **not** interpreted
inside the open name/port maps whose keys are user-chosen — `processes`,
`input_spots` / `output_spots`, `interface.inputs` / `outputs`, a device's
`resources`, a mode's `consumption`, `inventories.levels` and the per-device maps
under it, and a replenishment's `amounts` — where an `x-`-prefixed key is an
ordinary (badly named) entry, not an extension. (Mirrors the workflow `x-`
convention, ofplang-spec §26.) Each *resource definition* under `resources` is a
closed mapping, so `x-` is an extension point there as everywhere else.

## 10. Error codes

Stable codes for the schema validators (§9.1, §9.2). Codes are shared across
`ofplang.schedule`'s validators, and are a separate catalog from
`ofplang.validate`'s. Severity is `error` unless marked *warning*.

### 10.1 Shared

| code | meaning |
| --- | --- |
| `unknown_key` | an unknown or extra key (strict) |
| `missing_required_field` | a required field is absent (the path locates it) |
| `wrong_type` | a value has the wrong YAML type (mapping / list / integer / string) |
| `invalid_identifier` | an id does not match `[A-Za-z_][A-Za-z0-9_]*` |
| `malformed_qualified_spot` | a spot is not in `<device>.<spot>` form (exactly one `.`) |
| `malformed_qualified_resource` | a resource is not in `<device>.<resource>` form (exactly one `.`) |
| `objective_in_environment` | the environment declares `objective`, which belongs to the execution document (§6.1). A code of its own rather than `unknown_key`, so the message can name where the section went; the environment was read until 0.2.1 |
| `unknown_objective_kind` | `objective.kind` is not a set of stages (§6.1): it names a stage v0 does not define, names none at all, repeats one, or is neither a name nor a list of names |
| `negative_value` | an integer that must be non-negative is negative |
| `nonpositive_value` | an integer that must be positive is zero or negative — a resource `capacity`, a `consumption` amount (a resource a mode does not draw on is left out, not written as `0`) |
| `duplicate_key` | a mapping key repeats (§9; not reported inside an `x-` payload, §9.4) |

### 10.2 Environment definition (§9.1)

| code | meaning |
| --- | --- |
| `missing_required_section` | `time`, `devices`, or `processes` is absent |
| `empty_devices` | `devices` is empty |
| `empty_modes` | a process has no modes |
| `duplicate_device_id` | a device id repeats |
| `duplicate_transporter_id` | a transporter id repeats |
| `duplicate_replenisher_id` | a replenisher id repeats |
| `duplicate_spot_id` | a spot name repeats within a device |
| `machine_id_conflict` | two machines share an id — a device, a transporter and a replenisher are all machines (§8.2) |
| `cross_kind_id_coincidence` | a spot or resource name shares an id with a machine (*warning*) |
| `nonpositive_duration` | a device-occupying or non-accessing (§4.4.2) processing mode `duration` is not positive, a replenishment `duration` is not positive, or any mode `duration` is negative (a device-less pure-data mode may be zero). A `capacity` or `consumption` that is not positive is `nonpositive_value` (§10.1) — the same rule, but this code names a duration |
| `empty_time_unit` | `time.unit` is empty or not a string |
| `unknown_transporter` | `transports.transporter` is neither a defined transporter nor null |
| `unknown_replenisher` | `replenishments.replenisher` is not a defined replenisher |
| `unknown_device` | a mode's `devices` entry, a `replenishments.device`, or the device part of a qualified spot or resource, is not a defined device |
| `unknown_spot` | the spot part of a qualified spot is not defined on that device |
| `unknown_resource` | the resource part of a qualified resource is not declared on that device |
| `device_without_resources` | a `replenishments.device` declares no `resources` |
| `duplicate_transport_entry` | a `(transporter, from, to)` triple repeats |
| `duplicate_replenishment_entry` | a `(replenisher, device)` pair repeats |
| `input_spots_share_spot` | two input ports of a mode use the same spot |
| `output_spots_share_spot` | two output ports of a mode use the same spot |
| `spot_device_not_in_mode` | a mode's spot is on a device not in that mode's `devices` |
| `resource_device_not_in_mode` | a mode's `consumption` names a device not in that mode's `devices` |
| `device_access_without_devices` | `device_access` on a mode that names no device (§5.5) |
| `device_access_without_spots` | `device_access: false` on a mode that binds no spot (§5.5) |
| `consumption_without_device_access` | a non-accessing mode declares `consumption` (§4.4.2) |
| `consumption_exceeds_capacity` | a mode consumes more of a resource than its device can hold (§4.7.1) |

### 10.3 Execution document (§9.2)

| code | meaning |
| --- | --- |
| `missing_activities` | `activities` is absent |
| `unknown_activity_kind` | `kind` is not `processing` / `transport` / `relay` / `replenishment` / `decision` / `gate` / `reservation` |
| `unknown_status` | `status` is not `pending` / `running` / `completed` / `failed` / `cancelled` |
| `unknown_outcome` | `outcome` is not one of the defined values |
| `end_before_start` | `end` is earlier than `start` |
| `empty_node_path` | a processing `node` is an empty list (an `arc` boundary endpoint may be empty, §6.4) |
| `invalid_node_path` | a processing `node`'s iteration index starts the path, follows another index, or is negative (§6.3) |
| `malformed_arc` | an `arc`'s `from` / `to` / `node` / `port` / `index` structure is wrong |
| `relay_nonzero_duration` | a `relay` activity's `end` is not equal to its `start` |
| `empty_amounts` | a `replenishment` activity's `amounts` is empty — a refill that adds nothing (§6.9) |
| `duplicate_activity_id` | two activities in one document share an `id` |
| `occupied_duplicate_spot` | two entries of `occupied` name the same spot (§6.12) |
| `occupied_already_derived` | an `occupied` entry names a spot a stopped job's own history already holds (§6.12): the claim is made twice, and the half that is derived does not appear in the document |
| `occupied_spot_in_use` | an `occupied` entry names a spot a `running` activity is using (§6.12); the section is for a hold the plan does not otherwise account for |
| `duplicate_arm` | two entries of `expansion.arms` name the same branch (§6.13) |
| `unknown_arm` | an `expansion.arms` entry's `arm` is neither `then` nor `else` (§6.13) |
| `duplicate_length` | two entries of `expansion.lengths` name the same position (§6.13). Not `duplicate_key`: the entries are list items, not mapping keys |
| `duplicate_job_id` | two entries of the `jobs` roster share an `id` (§6.11) |
| `unknown_job` | an activity's `job` names no roster entry, or the document has no roster (§6.11) |

Absent `process` / `mode` / `from_spot` and similar use the shared
`missing_required_field`; type violations use `wrong_type` — including an
`objective.value` whose shape does not match its `kind` (a scalar where the stages
are a list, or a list of the wrong length), which is a shape mismatch rather than a
kind of its own. When `time` is present, its `unit` is validated as in the
environment (§5.1): absent → `missing_required_field`, empty / non-string →
`empty_time_unit`.

### 10.4 Execution layer (§9.3)

Emitted by the scheduler (not a schema validator) while reading the workflow and
building the solver instance. Severity is `error` unless marked *warning*.

| code | meaning |
| --- | --- |
| `unsupported_feature` | a workflow feature outside the scheduler's v0 subset (an atomic process with an Object-bearing Array port, §2), or an `expansion` length this stage does not read — one inside the workflow, or of one element of a nested Array (§6.13) |
| `branch_arm_unknown` | a `branch` the expansion reaches whose arm is not known: its condition is an entry input no `expansion.arms` entry decides (§2, §6.13) |
| `loop_count_unknown` | a `do_while` whose number of invocations nothing settles or states: a condition from an entry input no `expansion.loops` entry decides, a literal `true` whose `max_iterations` is not a literal, or one produced during the run with nothing to assume (§2) |
| `loop_unknown_node` | an `expansion.loops` entry names no `do_while` of this expansion — and none inside an arm not taken or an invocation not made (§6.13) |
| `loop_count_mismatch` | an `expansion.loops` entry the loop cannot have: more invocations than a literal `max_iterations`, `ended: false` at that limit, or a count a literal condition contradicts (§6.13) |
| `duplicate_loop` | two entries of `expansion.loops` name the same loop (§6.13) |
| `arm_unplannable` | a `branch` planned on an assumed arm could not be planned on its other arm, which the run may yet take: the switched expansion fails a check settled without a solve, or the branch has no local plan that lets every outcome through on a common place to leave its Objects (§9.3) |
| `arm_unknown_node` | an `expansion.arms` entry names no branch of this expansion — no branch at that path, or an invocation that is not there — and no branch inside an arm not taken (§6.13) |
| `arm_mismatch` | an `expansion.arms` entry states an arm other than the one its branch's literal condition takes (§6.13) |
| `array_length_unknown` | a `map` / `fold` none of whose `each` sources has a length known before the run, and that is not a traversal whose length is made during the run planned on one assumed (§2) -- an entry input with no stated length, or a value made during the run where the caller did not allow assuming. One with no `each` source at all is `missing_each_source` (below) |
| `each_length_mismatch` | a `map` / `fold` whose `each` sources' known lengths differ (they are zipped, §2) — an `expansion` length included (§6.13) |
| `length_unknown_port` | an `expansion` length names a port that is not an entry input of the workflow, or one whose type is not an Array (§6.13) |
| `length_on_object_port` | an `expansion` length names an Array of Objects, whose length is its `interface` binding's (§6.13) |
| `length_unknown_node` | an `expansion` length inside the workflow names no value whose length a `map` / `fold` of this expansion reads (§6.13, design.md D70) |
| `data_indegree`, `object_input_no_source` | an input port of a node's target that nothing binds (Pure Data / Object-bearing): the reader would have no value to read (§9) |
| `unknown_reference`, `malformed_reference` | a `from` naming nothing in scope, or not a reference at all (§9) |
| `output_not_exposed` | a `from` naming an output its node has but does not expose: a `fold` output its `outputs` section drops, or one the default drops (v0 18.2, 21). Not reported where the `fold`'s section is itself refused (below): what it exposes is then the thing refused (§9) |
| `binding_source_arity` | a binding with neither or both of `from` / `value` (§9) |
| `binding_port_not_found` | a binding entry naming no input port of the node's target: the reader would skip it (§9) |
| `section_not_valid_for_kind` | a binding section the node's kind does not take, which the reader would not read (§9) |
| `literal_on_object_port` | a literal bound to an Object-bearing port: it names no Object to move (§9) |
| `missing_each_source` | a `map` / `fold` with no `each` source (§9) |
| `wrong_value_kind`, `invalid_identifier` | a part of the workflow the reader walks that is not shaped as v0 says — a type definition, a process, a body, a node list, a node, a binding section or entry, `returns` or one of its entries that is not a mapping or a sequence as required (`wrong_value_kind`), a node id that is not a string (`invalid_identifier`): read past, it would leave something out (§9). A document holding a value no v0 document could hold, which `ofplang-validate` will not judge, is `wrong_type`, with the reader's own reason |
| `missing_required_key`, `invalid_output_mode`, `output_not_listed`, `object_output_bad_mode`, `noncarry_object_output_unlisted` | a `fold`'s `outputs` that would leave an Object unaccounted for (v0 18.1, 21): an entry with no mode, a mode other than carry / collect / drop, an Object-bearing output not listed, one dropped, or no section where a non-carry Object-bearing output needs one (§9) |
| `output_not_returned`, `return_port_not_found` | a composite's `returns` and its output ports do not correspond one to one (v0 12.3, revision 0.5): an output with no entry, an entry naming no output (§9) |
| `no_entry_process`, `unknown_entry_process` | the workflow names no entry process, or names one it does not define |
| `process_not_defined` | a node invokes, or an arc references, a process/node not defined in the workflow |
| `recursive_process_dependency` | a composite is (transitively) defined in terms of itself; v0 forbids recursion. `ofplang-validate`'s code and `ofplang-validate`'s refusal; the reader's own check is defence against an infinite recursion |
| `no_capability` | an invoked atomic process has no capability (or no modes) in the environment |
| `unknown_process_port` | a mode's `input_spots` / `output_spots` names a port the process does not have |
| `wrong_port_direction` | a port is mapped on the wrong side (an output under `input_spots`, or an input under `output_spots`) |
| `pure_data_port_mapped` | a mode maps a Pure Data (non-Object-bearing) port to a spot |
| `mode_ports_incomplete` | a mode does not map every Object-bearing port of its process |
| `arc_unreachable` | no endpoint-mode pair and route (transporter or transporter-less, §5.4) can serve an Object-bearing arc (interior or boundary, §6.8) |
| `interface_unknown_port` | an `interface` binding names a port that is not an Object-bearing boundary port on that side, or one no Object crosses the boundary through (§6.8). An Object returned untouched does cross it (§6.8); until 0.13.1 its binding was refused here |
| `interface_pure_data_port` | an `interface` binding names a Pure Data port (occupies no spot) |
| `interface_duplicate_spot` | two bindings of one `interface`, on the same side (two inputs, or two outputs), bind the same spot. Across *jobs* the same claim is `interface_simultaneous_input_spot` / `interface_shared_output_spot` (below) |
| `interface_input_missing` | an Object-bearing entry input has no `interface` binding (§6.8) |
| `interface_shape_mismatch` | a binding's shape is not its port's: a list for an Object port, a spot for an Array port, or lists nested to a different depth than the port's Arrays (§6.8) |
| `interface_length_mismatch` | an Array port's binding names elements other than the ones that cross the boundary: one nothing consumes or produces, or one moved that no spot was given for (§6.8) |
| `interface_output_unbound` | **warning**: an Object-bearing final output has no `interface.outputs` binding (§6.8), so the schedule decides where it comes to rest. Binding every final output is the normal way to write the section. Not reported for an Object returned untouched, which stays where its input binding put it (§6.8) |
| `job_workflow_mismatch` | a job's workflow is not the one its roster entry's `fingerprint` records (§6.11) |
| `job_bound_relaxed` | **warning**: a job could no longer finish by the completion it was promised, so the promise was re-derived (§6.11) |
| `job_roster_mismatch` | the workflows given to the scheduler are not the ones the document's `jobs` roster names (§6.11) |
| `release_after_history` | a job's roster entry states a `release` later than its own history begins (§6.11): a release holds back work that has not run, so this one constrains nothing and the document contradicts itself |
| `multi_job_interface` | a document carrying a top-level `interface` was given to a plan that names jobs: it binds one workflow's ports, so a joint plan carries it per job (§6.11) |
| `multi_job_expansion` | a document carrying a top-level `expansion` was given to a plan that names jobs: it describes one workflow's values, so a joint plan carries it per job (§6.11, §6.13) |
| `unknown_withdrawal` | a job said to be leaving the plan (§6.11) is not in the document's roster, or was handed over as a workflow as well — it cannot both leave and be planned |
| `withdrawal_not_finished` | a job said to be leaving still has `pending` or `running` work (§6.11). A `failed` activity does not count: its interval has ended and its status will not change again |
| `withdrawal_undoes_draws` | a job said to be leaving drew on a stock after the moment `inventories` states its levels for (§6.10), and the levels were not asked to be carried forward: leaving would give the stock back what it took |
| `withdrawal_empties_roster` | every job in the roster is leaving (§6.11), which would leave nothing to plan |
| `job_withdrawn` | **warning**: a job left the plan (§6.11). Names the jobs, says whether the levels were restated as of `now` (§6.10), and names any spot kept occupied because an unbound final output came to rest there (§6.12) |
| `jobs_not_plannable_together` | no schedule exists even with every promise lifted; names the job whose removal would let the rest be planned, or says none does (§6.11) |
| `interface_shared_input_spot` | **warning**: two jobs bind the same entry spot with *different* releases (§6.11). Legitimate if those releases leave the first job's material time to be collected, which is the solver's to decide |
| `interface_simultaneous_input_spot` | two jobs bind the same entry spot and are **released together** (§6.11): entry material is there from its job's release, so both are on the spot at that instant however the work is arranged |
| `interface_shared_output_spot` | two jobs bind the same final-output spot (§6.11). A delivered Object holds its spot to the end of the plan, so the document can only come true if one of them fails to deliver; a job that is not going to deliver leaves the plan instead. **Was a warning from 0.7.0 to 0.10.0** |
| `missing_inventories` | the resource model is in effect but the document has no `inventories` (§6.10). An empty `levels` is the way to say every stock is empty at that moment |
| `inventory_exceeds_capacity` | an `inventories.levels` level is above its resource's `capacity` |
| `inventory_moment_in_future` | `inventories.at` is later than `now` (§6.10): the history can only have happened before the present |
| `inventory_moment_retreats` | the levels were asked to be restated as of a moment earlier than the one they already state (§6.10): the history before it is what the document was entitled to drop |
| `resources_ignored` | the resource model was disabled (§4.7.3) where it would otherwise have been in effect, so nothing was applied. Not raised for an environment that merely declares a stock nothing draws on — switching that off changes nothing (*warning*) |
| `interchangeable_resources` | **warning**: this instance offers several interchangeable ways of using one resource — spots of a device, devices of a pool, transporters that can make the same moves — so it carries modes and routes that only choose between them, and every such choice leads to the same schedule. Nothing is wrong with the laboratory or the document: the model is simply larger than the question needs, and model size is what bounds solve time. One diagnostic per class, naming its members and what treating them as one would take off the model. Two things it does **not** report, both because nothing is being paid: a class no mode or route chooses between, and a class the scheduler reduces away (FORMULATION, Part III — which resources are reduced, and why doing so cannot change the schedule). The claim is about **this instance**, not the environment: only the processes the workflow instantiated and the routes its arcs kept are compared, and a resource the document has pinned something to (reported history, a boundary binding §6.8, an `occupied` hold §6.12) is never claimed — so a class shrinks as a run accumulates history. Nothing about a plan changes either way: it names one concrete spot, device and transporter per activity as always (§6.3, §6.4) |
| `final_outputs_crowded` | **error**: more final outputs have to rest somewhere until the run is over than there are places they can rest in. A boundary `output` node holds the spots its mode binds until the makespan (§6.8, FORMULATION §J5), so no two finished products can share a place, and a plan with more products than places has no schedule whatever else is true of it. Checked by trying the combinations rather than by counting them, so a case where the places exist but cannot all be used at once is caught too. **A necessary condition, not a sufficient one**: silence says the products can be placed, not that the plan is schedulable. Reported before the solve and the solve is not run, which is the point — measured on the RNA-seq laboratory at five jobs against two bays, the solver spent twelve minutes and returned `unknown`, having proved nothing. Usually accompanied by `interface_output_unbound` (§10.3), which names the other way out: bind each output to a place of its own |
| `stock_cannot_last` | **error**: a stock no replenisher reaches has less left than the work still to do will draw from it. Such a level only ever falls (§4.7), so "it never goes below zero" is exactly "what is left covers what is still to be drawn" — one comparison, with no event times and no ordering in it, and where it fails no schedule exists. The draw is counted **at its smallest**: an activity offering several modes may draw different amounts and the schedule picks, so anything larger would refuse runs that work. What has already run is not counted, its draw being spent and folded into the levels at `now` (§4.7.2). **A necessary condition, not a sufficient one**, and only for the stocks no refill reaches — whether a *refillable* stock lasts depends on when its refills go, which is a question about the schedule and not about arithmetic. Reported before the solve and the solve is not run |
| `objects_deadlocked` | **error**: the Objects cannot all be got to the end. Material is always somewhere -- it rests in the spot it was made in until a move takes it away, and a move needs its destination empty before it sets off (§4.4, FORMULATION §7) -- so a laboratory with few enough places can reach a state where every remaining move is into a place something else is standing in, and then no schedule exists whatever the durations are. Settled by walking the placements and moves with time erased: a walk that never reaches the end proves there is no order that does. Generalises `final_outputs_crowded`, which is the special case where the places that never free up are the finished products' alone. **A necessary condition, not a sufficient one**: silence says the Objects can be got to the end, not that a schedule exists -- nothing here is weighed against a duration, a device, a transporter or a promise. Silence is also what a walk too large to finish returns, so an instance is never refused on a partial search. Reported before the solve and the solve is not run, which is the point -- measured on the RNA-seq minimal laboratory at two jobs, the solver spent two minutes and returned `unknown`, having proved nothing, where the walk settles it in milliseconds |
| `reservation_deadlocked` | **error**: the Objects can be got to the end, but not while every region decided during the run keeps its spots (§6.16). The walk of `objects_deadlocked` is made again with each region's window kept, its choices -- the candidate a branch keeps, the modes a loop runs in -- among its steps, so where it finds no order no choice keeps them all and no schedule exists, whatever the durations are. Says so where the walk without the windows found a way through, since then it is the keeping that leaves none. Made only where nothing has been reported (§7): a reservation does not move history, and the walk cannot see the order history fixed. Silence claims nothing, and a walk stopped at its bound is silent. Reported before the solve and the solve is not run |
| `plan_constructed` | **warning**: this plan was built rather than searched for, the `greedy` planner having been asked for. It is a schedule and nothing more — no claim is made that a shorter one does not exist, and none could be, since nothing searched |
| `planner_unsupported` | **warning**: the planner asked for does not handle some shape of this plan, so it produced nothing. **A statement about the planner, not about the plan**: the instance may be perfectly schedulable, and asking for `cpsat` is the remedy |
| `plan_constructed_after_solver` | **warning**: a plan the solver came back from without a proof -- nothing within its budget, or an unproved answer the constructed one beats -- was handed a constructed plan instead (§4.9). On a replan no plan stops the run; where only durations moved a schedule is known to exist, so one is built and read back against the constraints. On a first plan a schedule is better than none (since 0.19.0; before, a first plan that timed out reported `unknown`). It is a schedule and nothing more |
| `loop_stock_unchecked` | **warning**: a `do_while` decided only during the run draws on a stock in every invocation. The stocks are checked for the invocations planned and one more (§9.3), not up to `max_iterations` -- which is usually written far above what a run needs -- so a run that goes on longer may find one short. Refills, or the run ending sooner, may cover it (design.md D66) |
| `plan_not_constructed` | **warning**: the constructed planner ran and came back with nothing. **Not a proof either way.** Where nothing is yet settled, an instance with no schedule is refused before this point and told which of `arc_unreachable`, `final_outputs_crowded`, `stock_cannot_last`, `objects_deadlocked` or `reservation_deadlocked` it fell to. Where history has been reported (§7) or a spot is held since a stated time (§6.12), it may not be: those checks walk with the clock erased (the `objects_deadlocked` entry above), so they cannot see the order the history fixed, and an instance can pass them and still have no schedule -- two samples already placed so that each needs the other's instrument is such a state, refused by none of them and proved infeasible by the solver. The solver is what settles the question. Also reported where a constructed schedule failed to survive being read back against the constraints, which is a defect in this package and not in the plan |
| `infeasible` | the solver proved the instance has no feasible schedule |

`unknown_device` and `unknown_resource` (§10.2) are reused here for an
`inventories.levels` entry that names something the environment does not declare,
as `unknown_device` / `unknown_spot` already are for `interface`. There is no
"unreachable replenishment" code: unlike an arc, a refill is never required, so a
device no replenisher can reach is a legitimate environment (§5.7) and running out
of a stock is `infeasible`, not a validation error.

Replanning (a document that sets `now`, §6.1), emitted while matching an execution
status (§7) against the instance:

| code | meaning |
| --- | --- |
| `status_missing_now` | a replanning status does not set `now` |
| `status_node_unknown` | a status `node` matches no processing activity in the workflow |
| `status_arc_unknown` | a status transport `arc` matches no Object-bearing arc in the workflow |
| `status_mode_unknown` | a fixed processing cannot be pinned — its `mode` has no echo and the current env does not offer it |
| `status_time_inconsistent` | a `completed` activity ends after `now`, or a `running` activity starts after `now` |
| `status_duplicate` | two status entries fix the same processing (`node`), the same transport leg (`arc` + `seq`), or the same replenishment (`id`) |
| `status_inventory_inconsistent` | replaying the history against `inventories.levels` drives a resource outside `[0, capacity]` (§9.3) |
| `plan_inventory_inconsistent` | a self-check on the way out: replaying the plan this scheduler just rendered drives a resource outside `[0, capacity]`, so the plan could not be executed. Not a judgement on any input — reaching it means the solved model and the rendered document disagree, which is a defect in the implementation. It is reported rather than handed out, because a plan that under-fills a stock schedules cleanly and runs dry later |
| `broken_transport_chain` | a committed transport leg's source is not completed, or a leg does not continue the previous leg's arrival spot |
| `terminal_status_not_replannable` | every job in the document has stopped (a `failed` / `cancelled` activity), so there is no remaining work to plan (§6.2, §6.11) |
