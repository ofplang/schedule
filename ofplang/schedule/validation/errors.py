"""Stable error codes for the schema validators (SPECIFICATIONS.md §10).

Codes are shared across ofplang.schedule's validators and are a separate catalog
from ofplang.validate's. Referencing them as constants keeps the validators and
the conformance suite from drifting on spelling.
"""

# §10.1 Shared
UNKNOWN_KEY = "unknown_key"
MISSING_REQUIRED_FIELD = "missing_required_field"
WRONG_TYPE = "wrong_type"
INVALID_IDENTIFIER = "invalid_identifier"
MALFORMED_QUALIFIED_SPOT = "malformed_qualified_spot"
MALFORMED_QUALIFIED_RESOURCE = "malformed_qualified_resource"
UNKNOWN_OBJECTIVE_KIND = "unknown_objective_kind"
NEGATIVE_VALUE = "negative_value"
# An integer that must be strictly positive is zero or negative. Distinct from
# NONPOSITIVE_DURATION, which says the same of a duration: a capacity of 0 is not a
# duration, and a diagnostic that called it one would send the reader to the wrong
# field (§10.1).
NONPOSITIVE_VALUE = "nonpositive_value"
# A mapping key that appears more than once. YAML itself permits it and resolves
# the entry last-wins, which makes it a silent way to write one document and get
# another; it is never intentional in these schemas.
DUPLICATE_KEY = "duplicate_key"

# §10.2 Environment definition
MISSING_REQUIRED_SECTION = "missing_required_section"
EMPTY_DEVICES = "empty_devices"
EMPTY_MODES = "empty_modes"
DUPLICATE_DEVICE_ID = "duplicate_device_id"
DUPLICATE_TRANSPORTER_ID = "duplicate_transporter_id"
DUPLICATE_REPLENISHER_ID = "duplicate_replenisher_id"
DUPLICATE_SPOT_ID = "duplicate_spot_id"
# Two machines share an id. Devices, transporters and replenishers are all
# machines, and a machine is taken out of service by id alone at execution time,
# so the two would be indistinguishable there (§8.2).
MACHINE_ID_CONFLICT = "machine_id_conflict"
CROSS_KIND_ID_COINCIDENCE = "cross_kind_id_coincidence"
NONPOSITIVE_DURATION = "nonpositive_duration"
EMPTY_TIME_UNIT = "empty_time_unit"
UNKNOWN_TRANSPORTER = "unknown_transporter"
UNKNOWN_REPLENISHER = "unknown_replenisher"
# A `replenishments` entry names a device that holds no consumable, so there would
# be nothing for the visit to refill.
DEVICE_WITHOUT_RESOURCES = "device_without_resources"
DUPLICATE_REPLENISHMENT_ENTRY = "duplicate_replenishment_entry"
UNKNOWN_DEVICE = "unknown_device"
UNKNOWN_SPOT = "unknown_spot"
UNKNOWN_RESOURCE = "unknown_resource"
DUPLICATE_TRANSPORT_ENTRY = "duplicate_transport_entry"
INPUT_SPOTS_SHARE_SPOT = "input_spots_share_spot"
OUTPUT_SPOTS_SHARE_SPOT = "output_spots_share_spot"
SPOT_DEVICE_NOT_IN_MODE = "spot_device_not_in_mode"
RESOURCE_DEVICE_NOT_IN_MODE = "resource_device_not_in_mode"
# A mode draws more of a resource than its device can ever hold, so the work it
# describes cannot run however the schedule is arranged (§4.7.1).
CONSUMPTION_EXCEEDS_CAPACITY = "consumption_exceeds_capacity"
# `device_access` (§5.5 / §4.4.2). It says whether the mode holds the devices it
# names, so it is meaningless without devices; and a mode that holds neither a device
# nor a spot is the Pure-Data-only case, written by omitting `devices` instead.
DEVICE_ACCESS_WITHOUT_DEVICES = "device_access_without_devices"
DEVICE_ACCESS_WITHOUT_SPOTS = "device_access_without_spots"
# A non-accessing mode may not draw on a stock: §4.7's ordering of a stock's events
# rests on every activity that touches it occupying the device that holds it.
CONSUMPTION_WITHOUT_DEVICE_ACCESS = "consumption_without_device_access"

# §10.3 Execution document
MISSING_ACTIVITIES = "missing_activities"
UNKNOWN_ACTIVITY_KIND = "unknown_activity_kind"
UNKNOWN_STATUS = "unknown_status"
UNKNOWN_OUTCOME = "unknown_outcome"
END_BEFORE_START = "end_before_start"
EMPTY_NODE_PATH = "empty_node_path"
# A node path's iteration index (§6.3) is negative, starts the path, or stands next to
# another index: an index only ever comes straight after the `map` / `fold` node id it
# counts invocations of.
INVALID_NODE_PATH = "invalid_node_path"
MALFORMED_ARC = "malformed_arc"
# A `relay` activity (a transport junction, §6) has a non-zero duration; a relay
# is instantaneous, so its `end` must equal its `start`.
RELAY_NONZERO_DURATION = "relay_nonzero_duration"
# A `replenishment` activity's `amounts` is empty: a refill that adds nothing would
# hold two machines for no reason (§6.9).
EMPTY_AMOUNTS = "empty_amounts"
DUPLICATE_ACTIVITY_ID = "duplicate_activity_id"

# Execution layer (§9.3) and scheduling. These are produced by the scheduler
# (not the schema validators) while reading the workflow and building/solving the
# instance. They are error-severity like the rest.
UNSUPPORTED_FEATURE = "unsupported_feature"
NO_ENTRY_PROCESS = "no_entry_process"
PROCESS_NOT_DEFINED = "process_not_defined"
# A composite is (transitively) defined in terms of itself; v0 forbids recursion,
# so the expander cannot flatten it. `ofplang-validate` refuses it first (it is in
# `guards.REFUSED`), so the expander's own check is defence against an infinite
# recursion rather than a rule; it answers with validate's code either way.
RECURSIVE_COMPOSITE = "recursive_process_dependency"
NO_CAPABILITY = "no_capability"
# A mode's `input_spots` / `output_spots` names a port the process does not have.
UNKNOWN_PROCESS_PORT = "unknown_process_port"
# A port is mapped on the wrong side (an output port under `input_spots`, or an
# input port under `output_spots`).
WRONG_PORT_DIRECTION = "wrong_port_direction"
# A Pure Data (non-Object-bearing) port is mapped to a spot; only Object-bearing
# ports occupy spots (§5.5).
PURE_DATA_PORT_MAPPED = "pure_data_port_mapped"
# A mode does not map every Object-bearing port of its process (§9.3 coverage).
MODE_PORTS_INCOMPLETE = "mode_ports_incomplete"
ARC_UNREACHABLE = "arc_unreachable"
# More finished products than places for them to sit in until the run is over. A
# counting argument, so it is settled before any solve rather than left to one.
FINAL_OUTPUTS_CROWDED = "final_outputs_crowded"
# The Objects cannot all be got to the end: every order of the work reaches a
# state where each remaining move is into a place something else is standing in.
# A blocking deadlock, settled before any solve for the same reason as the count
# above -- the solver can only spend its budget and return `unknown`.
OBJECTS_DEADLOCKED = "objects_deadlocked"
# A stock no replenisher reaches, with more still to be drawn from it than it
# holds. Monotone, so one comparison settles it -- a counting argument like the
# two above, and settled before any solve for the same reason.
STOCK_CANNOT_LAST = "stock_cannot_last"
# The Objects can be got to the end, but not while every region decided only during
# the run keeps its spots (design.md D68): the walk with the regions' windows kept
# finds no order. Settled before the solve for the same reason as the three above.
RESERVATION_DEADLOCKED = "reservation_deadlocked"

# --- what a constructed plan says about itself (§4.9) --------------------
# The caller asked for the constructed schedule and this plan is one: built, not
# searched for, so nothing about it says a better one does not exist.
PLAN_CONSTRUCTED = "plan_constructed"
# The caller asked for the constructed schedule and this instance has a shape the
# construction does not handle. Not a statement about the instance: the solver
# plans it perfectly well.
PLANNER_UNSUPPORTED = "planner_unsupported"
# The construction ran and came out with nothing. Not a proof of anything --
# had the instance been impossible, the checks before the solve would have said
# so and named the reason.
PLAN_NOT_CONSTRUCTED = "plan_not_constructed"
# A replan the solver came back from with nothing within its budget, handed a
# constructed schedule instead of no plan: on a replan no plan stops the run, and
# where only durations moved a schedule is known to exist (design.md D66).
PLAN_CONSTRUCTED_AFTER_SOLVER = "plan_constructed_after_solver"
INFEASIBLE = "infeasible"

# Consumable resources (§4.7, §6.10, §9.3). The model is in effect when some mode
# of some invoked process declares `consumption`; declaring a stock nothing draws
# on constrains nothing and demands nothing of a document.
# The document does not say what the run started with, so no level can be derived.
MISSING_INVENTORIES = "missing_inventories"
# An `inventories.levels` level is above the capacity its device declares.
INVENTORY_EXCEEDS_CAPACITY = "inventory_exceeds_capacity"
# `inventories.at` (§6.10) is later than `now`: the levels are stated as of a moment
# that has not arrived. Nothing could have been replayed against them -- every event
# the history records happened before it -- so the document says the run started in
# the future rather than saying anything about a stock.
INVENTORY_MOMENT_IN_FUTURE = "inventory_moment_in_future"
# A caller asked for the levels to be restated as of a moment **earlier** than the one
# they are already stated for (§6.10). The history before `at` is exactly what a
# document is entitled to have let go of -- §4.7.2 requires it complete only *since*
# that moment -- so there may be nothing left to replay back to.
INVENTORY_MOMENT_RETREATS = "inventory_moment_retreats"
# A job is leaving the plan having drawn on a stock since the moment `inventories`
# states its levels for (§6.10). Its history goes with it, so replaying from that
# moment would give the stock back what the job took -- unless the moment is carried
# forward first, which is the caller's to ask for and not the scheduler's to decide.
WITHDRAWAL_UNDOES_DRAWS = "withdrawal_undoes_draws"
# A job's roster entry states a `release` later than its own history begins (§6.11).
# A release holds back work that has not run -- history is pinned by what happened,
# and re-holding it would make the past infeasible -- so the document is stating an
# intention its own activities deny.
RELEASE_AFTER_HISTORY = "release_after_history"
# `pending_replenishment_in_status` was here. A pending refill in a replanning input
# used to be refused, on the reasoning that it stated a decision the caller does not
# make. It is now passed over like any other unstarted entry: a plan is the next
# document (§6.1) and carries the refills it decided on, so refusing one handed back
# unexecuted made a plan unusable as the input it is defined to be (§6.9).

# `scheduling_policies_ignored` was here, a warning that a composite's `scheduling`
# section was dropped unapplied. v0 revision 0.5 removed the section: it is now an
# unknown key, which ofp-validate refuses at the front door.
# Warning (not an error): the resource model was switched off (§4.7.3) on an
# environment whose modes do consume, so consumption, the starting levels and every
# check over them were left unapplied. Emitted only where the model would otherwise
# have been in effect -- switching off a stock nothing draws on changes nothing and
# is not worth saying.
RESOURCES_IGNORED = "resources_ignored"
# Warning (not an error): this instance offers several interchangeable ways of using
# one resource -- spots of a device, devices of a pool, transporters that can make
# the same moves -- so its model carries modes and routes that only choose between
# them, and every such choice leads to the same schedule. Nothing is wrong with the
# laboratory or the document; the model is simply larger than the question needs,
# and model size is what bounds solve time. Reported so that the cost is visible
# where it is being paid, and nothing else is done about it (§10.4).
INTERCHANGEABLE_RESOURCES = "interchangeable_resources"

# The environment declares `objective`, which belongs to the execution document
# (§6.1): how a run is to be optimised is a property of that run, not of the lab.
# A code of its own rather than `unknown_key`, because "this key moved" and "this
# key means nothing here" are different things to be told, and only the first can
# say where to put it.
OBJECTIVE_IN_ENVIRONMENT = "objective_in_environment"

# Interface / boundary conditions (§6.8, §9.3). An `interface` binding pins a
# workflow boundary port (entry input / final output) to a spot.
# The bound name is not an Object-bearing boundary port on that side — not a main
# port at all, on the wrong side, or an Object-bearing entry input with no consumer
# (a pass-through, out of scope).
INTERFACE_UNKNOWN_PORT = "interface_unknown_port"
# The bound name is a Pure Data boundary port (occupies no spot).
INTERFACE_PURE_DATA_PORT = "interface_pure_data_port"
# Two bindings of *one* interface, on the same side, bind the same spot: two entry
# Objects cannot start on one spot, and two delivered Objects cannot rest on one. The
# bindings of an interface are simultaneous by construction -- every input from its
# job's release, every output to the end of the plan -- so no schedule can separate
# them and no history can make this true. Across *jobs* the claim is weaker on the
# entry side only, where two releases can separate the bindings
# (`interface_shared_input_spot`); released together, or on the output side, it is the
# same refusal (`interface_simultaneous_input_spot` /
# `interface_shared_output_spot`).
INTERFACE_DUPLICATE_SPOT = "interface_duplicate_spot"
# An Object-bearing entry input has no `interface` binding (only where interface is
# required; optional in the current phase).
INTERFACE_INPUT_MISSING = "interface_input_missing"
# A binding's shape does not match its port's type (§6.8): a scalar port takes one
# spot, an `Array<T>` port a list of spots, `Array<Array<T>>` a list of lists, and so
# on. A spot for an Array port is not read as a one-element list, nor a list for a
# scalar port as one spot -- either would be a guess at what was meant.
INTERFACE_SHAPE_MISMATCH = "interface_shape_mismatch"
# A binding of an Array port names a different set of elements than the workflow
# moves across the boundary (§6.8): an element bound that nothing consumes or
# produces, or one moved that no spot was given for.
INTERFACE_LENGTH_MISMATCH = "interface_length_mismatch"
# A `map` / `fold` whose invocation count cannot be known before the run (design.md
# D57): none of its `each` sources has a length the scheduler can see -- an Array of
# Objects bound in `interface`, a literal, another map / fold's output -- so there is
# no number of invocations to plan. Planning one anyway would be a guess.
ARRAY_LENGTH_UNKNOWN = "array_length_unknown"
# The `each` sources of one `map` / `fold` whose lengths are known have different
# lengths (spec 17, 18: zipped, so equal). Known before the run, this is the run-start
# error spec 6.2 makes it.
EACH_LENGTH_MISMATCH = "each_length_mismatch"
# `expansion.lengths` (§6.13) states the length of a Pure Data Array the run was given,
# so a `map` / `fold` over it can be expanded before the run (design.md D62).
# An entry names a port that is not a Pure Data Array entry input of the workflow: no
# entry input of that name, or one whose type is not an Array.
LENGTH_UNKNOWN_PORT = "length_unknown_port"
# An entry names an Array of Objects. Its length is the length of its `interface`
# binding -- one spot per element (§6.8) -- so a second statement of it could only
# agree or contradict.
LENGTH_ON_OBJECT_PORT = "length_on_object_port"
# An entry inside the workflow (`node` not empty) names no value whose length a `map` /
# `fold` of this expansion reads: no activity there, or one whose length nothing
# traverses (design.md D70). Not reported for one inside an arm the expansion did not
# take, or an invocation that has not happened -- it simply does not occur.
LENGTH_UNKNOWN_NODE = "length_unknown_node"
# Two entries of `expansion.lengths` name the same position. Not `duplicate_key`,
# which is a mapping key written twice: the entries are list items, and which of the
# two lengths was meant is a question the document leaves open either way.
DUPLICATE_LENGTH = "duplicate_length"
# A `branch` node (§2, design.md D63) whose arm is not known when the workflow is
# expanded: its condition is an entry input no `expansion.arms` entry decides, or a
# value only the run produces and the reader was not told which arm to assume (D64).
# Planning one arm anyway would be a guess.
BRANCH_ARM_UNKNOWN = "branch_arm_unknown"
# A branch whose condition is produced during the run is planned on one arm until the
# run states it (design.md D64), so the other arm is never solved; it is checked
# instead, without a solve, and this is that check failing: with the branch on that
# arm the plan could not be made (an activity no machine can run, a move no route
# serves, products with nowhere to rest, a stock that cannot last).
ARM_UNPLANNABLE = "arm_unplannable"
# A `do_while` (design.md D65) whose number of invocations is not known when the
# workflow is expanded and the reader may not assume it: a condition that is an entry
# input no `expansion.loops` entry decides, a literal `true` whose `max_iterations`
# is not a literal, or a produced condition with nothing to assume.
LOOP_COUNT_UNKNOWN = "loop_count_unknown"
# A `do_while` decided only during the run whose body draws on a stock: the stocks are
# checked for the invocations planned and one more (design.md D66, C5/D4), not up to
# `max_iterations` -- which tends to be written far above what a run needs -- so a run
# going on longer than that may find a stock short. A warning: refills, or the run
# ending sooner, may well cover it.
LOOP_STOCK_UNCHECKED = "loop_stock_unchecked"
# An `expansion.loops` entry names no `do_while` node of this expansion. Not reported
# for one inside an arm the expansion did not take, or inside an invocation that has
# not happened -- it simply does not occur.
LOOP_UNKNOWN_NODE = "loop_unknown_node"
# An `expansion.loops` entry the loop cannot have: more invocations than a literal
# `max_iterations`, `ended: false` at that limit, or a count a literal condition
# contradicts.
LOOP_COUNT_MISMATCH = "loop_count_mismatch"
# Two entries of `expansion.loops` name the same loop (§6.13; schema).
DUPLICATE_LOOP = "duplicate_loop"
# An `expansion.arms` entry names no branch node: no branch at that path, or an
# invocation the expansion does not have. Not reported for a branch inside an arm the
# expansion did not choose -- it simply does not occur.
ARM_UNKNOWN_NODE = "arm_unknown_node"
# An `expansion.arms` entry states an arm other than the one the branch's literal
# condition decides.
ARM_MISMATCH = "arm_mismatch"
# Two entries of `expansion.arms` name the same branch (§6.13; schema).
DUPLICATE_ARM = "duplicate_arm"
# An `expansion.arms` entry's `arm` is neither `then` nor `else` (§6.13; schema).
UNKNOWN_ARM = "unknown_arm"
# A joint plan (§6.11) was given a document carrying a top-level `expansion`. Like
# `interface`, it describes one workflow's values, so a joint plan carries it per job.
MULTI_JOB_EXPANSION = "multi_job_expansion"
# A warning: an Object-bearing final output has no `interface.outputs` binding (§6.8).
# Not an error -- an unbound output is bound to a spot the *scheduler* chooses, and is
# treated exactly like a bound one otherwise, so nothing about it is unaccounted for.
# Said out loud because the spot is chosen to suit a schedule: nothing tells the
# scheduler that a spot is a working position rather than somewhere a product may be
# left, which shelf is refrigerated, or where the next person expects to find the
# result. Binding every final output is the normal way to write the section.
INTERFACE_OUTPUT_UNBOUND = "interface_output_unbound"
# Two entries of `occupied` name the same spot (§6.12). A spot holds one item (§4.4),
# so a second entry says nothing a first did not -- and it is not harmless: each entry
# becomes a held node, two of them hold the one spot over the same interval, and the
# document comes back `infeasible` with nothing to say why.
OCCUPIED_DUPLICATE_SPOT = "occupied_duplicate_spot"
# An `occupied` entry names a spot a stopped job's own history already holds (§6.12).
# The claim is the same claim twice -- and the half that is *derived* never appears in
# the document, so the two held nodes contend and the reader is left with a single
# entry and an unschedulable plan. An occupancy is for what the plan cannot work out
# for itself; this one it can.
OCCUPIED_ALREADY_DERIVED = "occupied_already_derived"
# An `occupied` entry names a spot an activity that is **running** is using (§6.12).
# The section is for a hold the plan does not otherwise account for, and a running
# activity accounts for its spots perfectly well -- so the two describe the one spot
# over overlapping intervals and nothing can satisfy both.
OCCUPIED_SPOT_IN_USE = "occupied_spot_in_use"
# Two entries of the document's `jobs` roster share an id (§6.11). The id is the
# whole of a job's identity -- it is what every one of its activities carries -- so
# a repeat would merge two jobs' work on a replan.
DUPLICATE_JOB_ID = "duplicate_job_id"
# An activity's `job` names no entry of the document's `jobs` roster (§6.11), or the
# document has no roster at all. Either way the activity claims to belong to a job
# the document does not describe.
UNKNOWN_JOB = "unknown_job"
# A job's workflow is not the one its roster entry was planned for: the entry's
# `fingerprint` (§6.11) does not match the workflow handed over under that id. Two
# jobs given in the other order have matching ids as a set, so nothing but this
# catches the swap -- and matching a history against the wrong workflow would pin it
# onto activities that never ran it.
JOB_WORKFLOW_MISMATCH = "job_workflow_mismatch"
# The jobs handed to the scheduler are not the ones the document's roster names
# (§6.11): a replan was given a different set of workflows than the plan it continues.
# Refused rather than guessed -- matching a status against the wrong workflow would
# pin history onto activities that never ran it.
JOB_ROSTER_MISMATCH = "job_roster_mismatch"
# A warning, not bad input: a job could no longer finish by the completion it was
# promised (§6.11), so the promise was re-derived. Reality moved -- work overran, a
# machine went out of service -- and the schedule that was possible when the job
# arrived no longer is. Relaxed in roster order and by as little as possible, so an
# earlier job is never relaxed to spare a later one.
JOB_BOUND_RELAXED = "job_bound_relaxed"
# Nothing can be planned, and the promises are not why (§6.11). Names the job whose
# removal would let the rest be planned, or says that no single one accounts for it.
# Reported, never acted on: dropping a job would be the scheduler quietly discarding
# work somebody asked for.
JOBS_NOT_PLANNABLE_TOGETHER = "jobs_not_plannable_together"
# A warning: two jobs bind the same entry spot (§6.8, §6.11). Legitimate -- entry
# material holds its spot only from its job's release until the move that collects it,
# so one loading bay can serve two runs -- but only if the releases leave room. Said
# out loud because the failure, when it comes, is a bare "no feasible schedule found".
INTERFACE_SHARED_INPUT_SPOT = "interface_shared_input_spot"
# Two jobs bind the same entry spot and are **released together** (§6.8, §6.11). Entry
# material is there, given, from its job's release, so at that instant both are on the
# one spot however the work is arranged -- the same claim `interface_duplicate_spot`
# refuses within one interface, reached here by two jobs whose releases coincide. A
# different release is what separates them, so this is the one case of a shared entry
# spot that no schedule can rescue.
INTERFACE_SIMULTANEOUS_INPUT_SPOT = "interface_simultaneous_input_spot"
# Two jobs bind the same final-output spot (§6.8, §6.11). A delivered Object holds its
# spot to the end of the plan, so no arrangement of the work puts both there: the only
# way for the document to come true is for one of the jobs not to deliver, which is to
# say for something to go wrong, and a plan that succeeds only if a job fails is not
# one to accept. A job that is not going to deliver leaves the plan instead
# (`withdraw`, §6.11), and a leaving job is not among those this is checked over --
# so "that one is going, this one takes the spot" is a document, not a workaround.
# 🔴 A warning from 0.7.0 until 0.10.0 (design.md D43, and D52 for why it went back).
INTERFACE_SHARED_OUTPUT_SPOT = "interface_shared_output_spot"
# A joint plan (§6.11) was given a document carrying `interface`. The section binds
# one workflow's boundary material to spots and says nothing about which job each
# binding belongs to, so sharing it between jobs would have several boundary nodes
# claim the same spot. Refused rather than guessed; per-job interface is a later stage.
MULTI_JOB_INTERFACE = "multi_job_interface"
# A job named for withdrawal (design.md D42) that the document's roster does not
# carry. Withdrawing is removing an entry, so there has to be one to remove -- and a
# mistyped id that silently withdrew nothing would leave the caller believing the
# laboratory had been cleared of a job that is still in it.
UNKNOWN_WITHDRAWAL = "unknown_withdrawal"
# A job cannot leave the plan while it still has work in it: pending work would be
# discarded without anyone deciding to, and running work is on a machine right now,
# which no `occupied` entry can express (that says a *spot* is taken, not that a
# device is busy). Every activity of a withdrawing job must be `completed` or
# `cancelled`.
WITHDRAWAL_NOT_FINISHED = "withdrawal_not_finished"
# Withdrawing every job would leave nothing to plan. The call would have to mean
# either "plan nothing" or "plan one unnamed workflow", and it says neither.
WITHDRAWAL_EMPTIES_ROSTER = "withdrawal_empties_roster"
# A warning: a job left the plan, and the levels were carried forward to `now` so its
# history could go with it (§6.10). Said out loud because the inventory baseline
# moving is not something that should happen quietly.
JOB_WITHDRAWN = "job_withdrawn"

# Replanning (§9.3): produced while matching an execution status against the
# workflow/instance and building the fixation for the solver. A status names a
# processing activity by its `node` path and a transport by its `arc`, sets a
# `status` (completed / running) and times on started activities, and is assumed
# already normalized (a started transport never feeds a pending processing).
# A status is missing its replan reference time `now`.
STATUS_MISSING_NOW = "status_missing_now"
# A status entry's `node` does not match any processing activity in the workflow.
STATUS_NODE_UNKNOWN = "status_node_unknown"
# A status entry's `arc` does not match any Object-bearing arc in the workflow.
STATUS_ARC_UNKNOWN = "status_arc_unknown"
# A fixed processing activity cannot be pinned: its `mode` has no echo
# (input/output spots, devices, consumption) and the current environment does not
# offer it. The echo is read as one unit, so this also covers a consumption that
# resolves by neither route -- there is no separate code for it.
STATUS_MODE_UNKNOWN = "status_mode_unknown"
# A started activity's reported times contradict `now` (a completed activity
# ends after `now`, or a running activity starts after `now`).
STATUS_TIME_INCONSISTENT = "status_time_inconsistent"
# Two status entries fix the same activity (same node) or the same transport leg
# (same arc + seq).
STATUS_DUPLICATE = "status_duplicate"
# A committed transport chain in a replan input is inconsistent: a started
# transport leg whose source processing is not completed, a leg whose from_spot
# does not continue the previous leg's arrival spot, or similar.
BROKEN_TRANSPORT_CHAIN = "broken_transport_chain"
# A replan input carries a terminal status (`failed` / `cancelled`). Such a status
# is a valid execution-document shape, but a run that has failed is not replannable
# (v0 stops the whole run on any failure), so it cannot be fed to the scheduler.
TERMINAL_STATUS_NOT_REPLANNABLE = "terminal_status_not_replannable"
# Replaying the history against `inventories.levels` drives a resource outside
# [0, capacity]: the reported history and the environment disagree (§9.3).
STATUS_INVENTORY_INCONSISTENT = "status_inventory_inconsistent"
# A self-check on the way out, not a judgement on the input: replaying the plan this
# scheduler just rendered against the levels it started from drives a resource outside
# [0, capacity], so the plan could not be executed. Reaching it means the solver's
# answer and the rendered document disagree -- a defect here, reported rather than
# handed out, because a plan that quietly under-fills a stock runs dry in a real lab.
PLAN_INVENTORY_INCONSISTENT = "plan_inventory_inconsistent"

# The schema validators' one warning; every other code they emit is an error.
# (`resources_ignored` is a warning too, but the
# execution layer raises it, not a schema validator, so they are outside the two
# sets below -- which exist to bound what a conformance case may name.)
WARNING_CODES = frozenset({CROSS_KIND_ID_COINCIDENCE})

ERROR_CODES = frozenset(
    {
        UNKNOWN_KEY,
        MISSING_REQUIRED_FIELD,
        WRONG_TYPE,
        INVALID_IDENTIFIER,
        MALFORMED_QUALIFIED_SPOT,
        MALFORMED_QUALIFIED_RESOURCE,
        UNKNOWN_OBJECTIVE_KIND,
        NEGATIVE_VALUE,
        NONPOSITIVE_VALUE,
        DUPLICATE_KEY,
        MISSING_REQUIRED_SECTION,
        EMPTY_DEVICES,
        EMPTY_MODES,
        DUPLICATE_DEVICE_ID,
        DUPLICATE_TRANSPORTER_ID,
        DUPLICATE_REPLENISHER_ID,
        DUPLICATE_SPOT_ID,
        MACHINE_ID_CONFLICT,
        NONPOSITIVE_DURATION,
        EMPTY_TIME_UNIT,
        UNKNOWN_TRANSPORTER,
        UNKNOWN_REPLENISHER,
        DEVICE_WITHOUT_RESOURCES,
        DUPLICATE_REPLENISHMENT_ENTRY,
        UNKNOWN_DEVICE,
        UNKNOWN_SPOT,
        UNKNOWN_RESOURCE,
        DUPLICATE_TRANSPORT_ENTRY,
        INPUT_SPOTS_SHARE_SPOT,
        OUTPUT_SPOTS_SHARE_SPOT,
        SPOT_DEVICE_NOT_IN_MODE,
        RESOURCE_DEVICE_NOT_IN_MODE,
        CONSUMPTION_EXCEEDS_CAPACITY,
        DEVICE_ACCESS_WITHOUT_DEVICES,
        DEVICE_ACCESS_WITHOUT_SPOTS,
        CONSUMPTION_WITHOUT_DEVICE_ACCESS,
        MISSING_ACTIVITIES,
        UNKNOWN_ACTIVITY_KIND,
        UNKNOWN_STATUS,
        UNKNOWN_OUTCOME,
        END_BEFORE_START,
        EMPTY_NODE_PATH,
        INVALID_NODE_PATH,
        MALFORMED_ARC,
        RELAY_NONZERO_DURATION,
        EMPTY_AMOUNTS,
        DUPLICATE_ACTIVITY_ID,
        UNSUPPORTED_FEATURE,
        NO_ENTRY_PROCESS,
        PROCESS_NOT_DEFINED,
        RECURSIVE_COMPOSITE,
        NO_CAPABILITY,
        UNKNOWN_PROCESS_PORT,
        WRONG_PORT_DIRECTION,
        PURE_DATA_PORT_MAPPED,
        MODE_PORTS_INCOMPLETE,
        ARC_UNREACHABLE,
        FINAL_OUTPUTS_CROWDED,
        INFEASIBLE,
        OBJECTIVE_IN_ENVIRONMENT,
        MISSING_INVENTORIES,
        INVENTORY_EXCEEDS_CAPACITY,
        INVENTORY_MOMENT_IN_FUTURE,
        INVENTORY_MOMENT_RETREATS,
        WITHDRAWAL_UNDOES_DRAWS,
        INTERFACE_UNKNOWN_PORT,
        INTERFACE_PURE_DATA_PORT,
        INTERFACE_DUPLICATE_SPOT,
        INTERFACE_INPUT_MISSING,
        INTERFACE_SHAPE_MISMATCH,
        INTERFACE_LENGTH_MISMATCH,
        ARRAY_LENGTH_UNKNOWN,
        EACH_LENGTH_MISMATCH,
        LENGTH_UNKNOWN_PORT,
        LENGTH_UNKNOWN_NODE,
        LENGTH_ON_OBJECT_PORT,
        DUPLICATE_LENGTH,
        BRANCH_ARM_UNKNOWN,
        ARM_UNPLANNABLE,
        LOOP_COUNT_UNKNOWN,
        LOOP_UNKNOWN_NODE,
        LOOP_COUNT_MISMATCH,
        DUPLICATE_LOOP,
        ARM_UNKNOWN_NODE,
        ARM_MISMATCH,
        DUPLICATE_ARM,
        UNKNOWN_ARM,
        MULTI_JOB_EXPANSION,
        INTERFACE_OUTPUT_UNBOUND,
        OCCUPIED_DUPLICATE_SPOT,
        OCCUPIED_ALREADY_DERIVED,
        OCCUPIED_SPOT_IN_USE,
        RELEASE_AFTER_HISTORY,
        DUPLICATE_JOB_ID,
        UNKNOWN_JOB,
        JOB_ROSTER_MISMATCH,
        JOB_WORKFLOW_MISMATCH,
        INTERFACE_SHARED_INPUT_SPOT,
        INTERFACE_SIMULTANEOUS_INPUT_SPOT,
        INTERFACE_SHARED_OUTPUT_SPOT,
        JOBS_NOT_PLANNABLE_TOGETHER,
        MULTI_JOB_INTERFACE,
        UNKNOWN_WITHDRAWAL,
        WITHDRAWAL_NOT_FINISHED,
        WITHDRAWAL_EMPTIES_ROSTER,
        JOB_WITHDRAWN,
        STATUS_MISSING_NOW,
        STATUS_NODE_UNKNOWN,
        STATUS_ARC_UNKNOWN,
        STATUS_MODE_UNKNOWN,
        STATUS_TIME_INCONSISTENT,
        STATUS_DUPLICATE,
        BROKEN_TRANSPORT_CHAIN,
        TERMINAL_STATUS_NOT_REPLANNABLE,
        STATUS_INVENTORY_INCONSISTENT,
        PLAN_INVENTORY_INCONSISTENT,
    }
)

# Every declared code (errors and warnings). The conformance runner rejects any
# expected code not present here.
ALL_CODES = ERROR_CODES | WARNING_CODES
