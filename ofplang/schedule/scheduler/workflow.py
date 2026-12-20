"""Minimal v0 workflow reader for the scheduler.

The scheduler reads the workflow itself (decision D17) instead of depending on
`ofplang.validate`, extracting only what scheduling needs: which processes are
atomic, each port's Object-bearing-ness (§5), and the expanded node graph
(processing activities with node paths, Object-bearing arcs, and precedence).
Composite invocations — including nested ones — are flattened by splicing
dataflow across the composite boundary, `map` / `fold` nodes are expanded into
their invocations, and a `branch` into the arm it takes (see `_Expander`). The
workflow is assumed to be valid v0; this reader only diagnoses the parts the
scheduler cannot handle (a capability gate): generic processes (`generic_processes`),
an unexpanded `$import`, `do_while` nodes, an atomic process with an Object-bearing
Array port, a traversal whose length is not known before the run, a branch whose arm
is not, recursive composite definitions, and a missing entry.

The expansion is separate from planning (design.md D63): `parse_workflow` and
`undecided_branches` take a workflow, its `interface` and its `expansion` and return
the expanded graph -- and, for the runner, the branches whose arm is still to be
stated -- without building or solving anything.

Binding semantics follow §11, read by the port's type: a binding to an
Object-bearing input carries an Object (so it is a transport arc), one to a Pure
Data input a value (a precedence dependency only).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml
from ofplang.validate import errors as v0

from ofplang.schedule.core.diagnostics import Diagnostics
from ofplang.schedule.core.identifiers import format_node_path
from ofplang.schedule.scheduler.guards import check_body
from ofplang.schedule.scheduler.model import (
    GATE_IN,
    GATE_OUT,
    GATE_OUT_PORT,
    Arc,
    AtomicProcess,
    BranchGate,
    CompositeIO,
    Endpoint,
    Gate,
    LengthCheck,
    LengthGate,
    LoopGate,
    NodeInvocation,
    NodePath,
    Port,
    Source,
    SourceLiteral,
    SourceRef,
    SourceSeq,
    Workflow,
)
from ofplang.schedule.validation import errors

# v0 built-in primitive Data types (no Object slots, §7.1).
_PRIMITIVES = {"Bool", "Int", "Float", "String"}


def _contains_import_key(obj) -> bool:
    """True if a `$import` key appears anywhere in the document (spec 3).

    The scheduler does not resolve imports; a workflow must already be expanded.
    An unexpanded `$import` would otherwise be silently ignored, dropping the
    imported processes and mis-reading the graph."""
    if isinstance(obj, dict):
        return "$import" in obj or any(_contains_import_key(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_contains_import_key(v) for v in obj)
    return False


def parse_workflow(
    source, *, interface: dict | None = None, expansion: dict | None = None,
    assume: str | None = None,
) -> tuple[Workflow | None, Diagnostics]:
    """Parse the v0 workflow into a schedulable `Workflow`.

    `source` is either a path to a workflow YAML file, or an already-loaded workflow
    document (a mapping) -- so a caller holding the document in memory (e.g. the runner
    after an in-process rewrite) need not round-trip it through a temp file.

    `interface` is the document's §6.8 section for this workflow, where one is given.
    It matters only to a workflow that traverses an Array of Objects at its boundary
    with a `map` / `fold`: the binding's list of spots is how many elements there are,
    and so how many invocations the expansion makes (design.md D57). The result is a
    function of the two -- the same workflow with a longer list is a different graph,
    and its fingerprint says so. Every other workflow reads the same with or without it.

    `expansion` is the document's §6.13 section for this workflow: what the run's values
    say about how the workflow expands, without the values themselves. Its `lengths`
    give the length of a Pure Data Array entry input, which the scheduler is otherwise
    never told (design.md D62), so a `map` / `fold` over one can be expanded. A length
    no traversal reads is not used, and not remarked on either: the runner states every
    Pure Data Array it was given, since which of them a traversal reads is known only
    once the workflow is expanded. Its `arms` give a branch's arm: one whose condition
    is an entry input the run decides before it starts (D63), one whose condition is
    produced during the run once the value exists (D64).

    `assume` is the arm to expand a branch with whose condition is produced during the
    run and whose arm `expansion` does not state yet -- the caller's choice, which this
    reader never makes for it (design.md D64). Planned that way, nothing of the branch
    starts before its condition exists (`Workflow.branch_gates`). None refuses such a
    branch (`branch_arm_unknown`).

    Returns `(workflow, diagnostics)`; the workflow is None when a blocking
    diagnostic (unparseable document or no entry) is raised.

    This reader assumes valid v0 -- validating a workflow is `ofplang-validate`'s job,
    and both CLIs run it at their front door. What it does not assume is that it was
    *given* valid v0: `--no-validate` says the caller already validated, and a caller
    holding a document in memory may not have. Two guards keep that from turning into
    something worse than a diagnostic (see `_check_readable` and the translation
    below).
    """
    diags = Diagnostics()
    if isinstance(source, dict):
        data = source
    else:
        data = yaml.safe_load(Path(source).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        diags.error(v0.WRONG_VALUE_KIND, "workflow must be a mapping")
        return None, diags

    # First guard: the shapes this reader would otherwise read *partially*, which is
    # worse than failing -- a workflow with fewer activities than the document says
    # schedules successfully and hides the omission.
    #
    # Not run on a document that still holds a `$import`. Spec 3.2 lets a directive
    # sit in any mapping, and as an item of any sequence of them, so the guard would
    # meet one where it expects a type, a node, a binding or a return, and report a
    # malformed document when the document is only unexpanded. The capability gate
    # below owns that refusal and answers it with one reason, wherever the directive
    # sits.
    if not _contains_import_key(data) and not _check_readable(data, diags):
        return None, diags

    # Second guard: everything else. A shape this reader cannot use at all makes it
    # raise, and an exception escaping a function whose contract is "returns
    # diagnostics" reaches the CLI as a traceback (both CLIs catch only YAMLError).
    # The exception's own type and text go into the message: a genuine bug in the
    # reader must not be disguised as a malformed document. It is the one refusal with
    # no `ofplang-validate` code to answer with, so it keeps this package's own.
    try:
        return _read_workflow(data, diags, interface, expansion, assume)
    except (AttributeError, TypeError, KeyError) as exc:
        diags.error(
            errors.WRONG_TYPE,
            f"workflow could not be read ({type(exc).__name__}: {exc}); it is not "
            "shaped as v0 requires -- validate it first",
        )
        return None, diags


def undecided_branches(
    source, *, interface: dict | None = None, expansion: dict | None = None,
    assume: str | None = None,
) -> dict[NodePath, Source | None]:
    """The branches this expansion reaches whose arm it could not decide: branch node
    path -> where the condition's value comes from (design.md D63).

    The runner's half of deciding arms. A condition that is an entry input -- or one
    element of one, for a branch inside a `map` -- is a value the runner holds: it
    decides the arm, states it in `expansion.arms`, and asks again, since a branch can
    sit inside an arm that only appears once the outer one is decided. A condition
    produced during the run is decided the same way once its value exists (D64);
    until then, expanded with the arm `assume` names, the branches inside that arm are
    reached and reported too. Expanding only: nothing here plans."""
    workflow, _diags = parse_workflow(
        source, interface=interface, expansion=expansion, assume=assume
    )
    return dict(workflow.undecided_branches) if workflow is not None else {}


def fingerprint(workflow: Workflow) -> str:
    """A short digest of the schedulable structure, identifying *which workflow* a
    job runs (SPEC §6.11).

    A joint plan's roster names its jobs by id, and a replan is handed the workflows
    again. Nothing but this ties an id to the workflow it was planned for, so without
    it two jobs given in the other order would silently swap histories -- their ids
    match as a set, and each job would be matched against the other's workflow.

    🔴 **Exactly as strong as it needs to be.** Two copies of one workflow hash the
    same, so swapping *those* two is not detected -- and does not need to be: they are
    interchangeable by definition, which is the same fact job-symmetry breaking rests
    on. What the digest catches is the swap that changes the answer.

    The ingredients are the **spec-level structure** and nothing else: which nodes
    invoke which processes, which ports the Object-bearing arcs connect, the
    precedence, and the boundary ports. Not the raw YAML (comments, key order and
    formatting are not the workflow), and not the environment (that is shared by every
    job, so it says nothing about which job this is).

    🔴 The digest is written into documents that later runs read back, so **changing
    how it is computed is a breaking change**: a plan written by one version would
    stop being replannable by the next. Keep the ingredients spec-level, and treat any
    change to them as one.
    """
    # An arc that carries one element of an Array port adds its two element indices.
    # A whole-port arc adds nothing, so the digest of a workflow without Arrays of
    # Objects is the one it always had. In this stage no interior arc carries an index
    # (an atomic's Object-bearing Array port is refused), so the branch is for the
    # stage that plans one element by element. The boundary's element arcs are not
    # read here: they follow from the activities and the boundary ports, which are.
    def arc_entry(arc: Arc) -> tuple:
        entry: tuple = (list(arc.src.node), arc.src.port, list(arc.dst.node), arc.dst.port)
        if arc.src.index or arc.dst.index:
            entry += (list(arc.src.index), list(arc.dst.index))
        return entry

    parts = [
        sorted(((list(a.path), a.process) for a in workflow.activities), key=_typed),
        sorted((arc_entry(arc) for arc in workflow.arcs), key=_typed),
        sorted(((list(s), list(d)) for s, d in workflow.precedence), key=_typed),
        sorted(workflow.entry_input_ports.items()),
        sorted(workflow.exit_output_ports.items()),
    ]
    # An Object returned untouched (D60) is told apart by which input goes to which
    # output -- two workflows differing only in that are different jobs. Added only
    # where there is one, so every digest written before stays what it was.
    if workflow.through_arcs:
        parts.append(sorted((arc_entry(arc) for arc in workflow.through_arcs), key=_typed))
    # A separator-free, unambiguous encoding: JSON with sorted keys, so the digest
    # depends on the structure above and not on how Python happens to repr it.
    payload = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _typed(value):
    """A sort key that orders node ids and iteration indices without comparing a str
    with an int (which Python refuses). Strings sort among themselves exactly as
    before, so the order -- and with it the digest -- of anything without an index
    is unchanged."""
    if isinstance(value, (list, tuple)):
        return tuple(_typed(element) for element in value)
    if isinstance(value, int) and not isinstance(value, bool):
        return (1, value)
    return (0, value)


def _check_readable(data: dict, diags: Diagnostics) -> bool:
    """Report the shapes that would otherwise be read partially, and say whether the
    document is worth reading at all.

    Only those: a shape this reader *cannot* read raises, and the caller translates
    that. What is caught here is where it would carry on with less than the document
    holds -- a type whose domain it cannot see (so an Object silently counts as Pure
    Data and its transport arc disappears), a body or a node list it cannot walk (so
    the workflow comes out with no activities in it), a node without an id, a binding
    or a return whose source it cannot read (so a connection silently is not one).

    Every finding is collected in one pass: these are independent positions, not one
    error and its consequences.

    Each answers with the code `ofplang-validate` gives the same document (design.md
    D60 V1): a value of the wrong YAML kind is `wrong_value_kind`, a node id that is
    not a string `invalid_identifier`.

    `data` is import-expanded: the caller decides a document still holding a
    `$import` before this runs, because spec 3.2 lets a directive sit in any of the
    positions walked below and nothing here would read one as what it is.
    """
    ok = True

    def wrong(path: str, what: str, code: str = v0.WRONG_VALUE_KIND) -> None:
        nonlocal ok
        diags.error(code, f"{path} must be {what}", path)
        ok = False

    types = data.get("types")
    if isinstance(types, dict):
        for tname, spec in types.items():
            if not isinstance(spec, dict):
                wrong(f"types.{tname}", "a mapping (its domain decides Object-bearing)")

    procs = data.get("processes")
    if not isinstance(procs, dict):
        return ok
    for pname, proc in procs.items():
        if not isinstance(proc, dict):
            wrong(f"processes.{pname}", "a mapping")
            continue
        body = proc.get("body")
        if body is None:
            continue
        base = f"processes.{pname}.body"
        if not isinstance(body, dict):
            wrong(base, "a mapping")
            continue
        nodes = body.get("nodes")
        if nodes is not None and not isinstance(nodes, list):
            wrong(f"{base}.nodes", "a sequence")
        elif isinstance(nodes, list):
            for i, node in enumerate(nodes):
                npath = f"{base}.nodes[{i}]"
                if not isinstance(node, dict):
                    wrong(npath, "a mapping")
                    continue
                if not isinstance(node.get("id"), str):
                    wrong(f"{npath}.id", "a string (a node is keyed by its id)",
                          v0.INVALID_IDENTIFIER)
                # A branch's arms and its condition: read to decide and expand the arm.
                for key in ("then", "else", "condition"):
                    if key in node and not isinstance(node.get(key), dict):
                        wrong(f"{npath}.{key}", "a mapping")
                for section in ("state", "bind", "each", "carry"):
                    entries = node.get(section)
                    if entries is None:
                        continue
                    if not isinstance(entries, dict):
                        wrong(f"{npath}.{section}", "a mapping")
                        continue
                    for port, binding in entries.items():
                        if not isinstance(binding, dict):
                            wrong(f"{npath}.{section}.{port}", "a mapping")
        returns = body.get("returns")
        if isinstance(returns, dict):
            for rname, ret in returns.items():
                if not isinstance(ret, dict):
                    wrong(f"{base}.returns.{rname}", "a mapping")
        elif returns is not None:
            wrong(f"{base}.returns", "a mapping")
    return ok


def _read_workflow(
    data: dict, diags: Diagnostics, interface: dict | None = None, expansion: dict | None = None,
    assume: str | None = None,
) -> tuple[Workflow | None, Diagnostics]:
    """Read a document this reader can use: the capability gate, then the flattening.

    Split out so the guards in `parse_workflow` wrap the whole of it -- including the
    capability gate, which walks `processes` and so needs the same protection.
    """
    # Capability gate: the scheduler handles a subset of valid v0. Features it
    # cannot schedule are rejected here with a clear unsupported-feature
    # diagnostic rather than silently mis-read — e.g. a generic Object port
    # would be mistaken for Pure Data and its transport arc dropped (spec 4.4).
    # This runs regardless of any front-door validation: the library is the real
    # boundary, and the runner calls this per replan tick.
    has_import = _contains_import_key(data)
    generic = [
        name
        for name, proc in (data.get("processes") or {}).items()
        if isinstance(proc, dict) and proc.get("type_params") is not None
    ]
    if has_import:
        diags.error(
            errors.UNSUPPORTED_FEATURE,
            "workflow contains a $import; it must be expanded before scheduling",
        )
    for name in generic:
        diags.error(
            errors.UNSUPPORTED_FEATURE,
            f"process {name!r} uses generic type parameters (generic_processes), "
            "which the scheduler does not support",
        )
    if has_import or generic:
        return None, diags

    # Type domains drive Object-bearing detection; `processes` holds the defs.
    domains = {
        name: (spec.get("domain") if isinstance(spec, dict) else None)
        for name, spec in (data.get("types") or {}).items()
    }
    procs = data.get("processes") or {}

    # Atomic process signatures (port name -> Object-bearing flag).
    atomic: dict[str, AtomicProcess] = {}
    for name, proc in procs.items():
        if isinstance(proc, dict) and proc.get("kind") == "atomic":
            atomic[name] = _atomic_signature(name, proc, domains)

    entry = data.get("entry") or ("main" if "main" in procs else None)
    if entry is None or entry not in procs:
        diags.error(errors.NO_ENTRY_PROCESS, "workflow has no entry process")
        return None, diags

    entry_proc = procs[entry]
    if entry_proc.get("kind") != "composite":
        # A degenerate single-atomic entry: one activity, no arcs. Its own ports are
        # the workflow's boundary connections. The Object-bearing ones are the ones
        # the planner places; every one, Pure Data included, is a source for the
        # runner, exactly as a composite entry's are.
        if entry in atomic:
            if not _Expander(procs, atomic, diags, domains)._plannable(entry):
                return None, diags  # an Object-bearing Array port (reported there)
            sig = atomic[entry]
            path = (entry,)
            in_ports = {p.name: p.object_bearing for p in sig.inputs}
            out_ports = {p.name: p.object_bearing for p in sig.outputs}
            # Nothing here traverses an Array, so no length is read; a stated one is
            # still checked against the ports, as it would be for a composite entry.
            _check_stated_lengths(
                _boundary_lengths(
                    expansion, in_ports, _boundary_ranks(entry_proc)["entry_input_ranks"],
                    diags,
                ),
                None, procs, diags,
            )
            # Nor is there a body, so no branch or loop: every one stated names none.
            for i, loop_path, _count, _ended in _stated_loops(expansion):
                diags.error(
                    errors.LOOP_UNKNOWN_NODE,
                    f"expansion.loops[{i}]: {format_node_path(loop_path)!r} names no "
                    "do_while node: the entry process is atomic",
                    f"expansion.loops[{i}]",
                )
            for i, arm_path, _arm in _stated_arms(expansion):
                diags.error(
                    errors.ARM_UNKNOWN_NODE,
                    f"expansion.arms[{i}]: {format_node_path(arm_path)!r} names no branch "
                    "node: the entry process is atomic",
                    f"expansion.arms[{i}]",
                )
            # As Source trees every port is said, Pure Data ones included: each input is
            # the workflow's entry input of the same name, seeded at the boundary, and
            # each output is this one activity's.
            input_sources: dict[Endpoint, Source] = {
                Endpoint(path, p.name): SourceRef((), p.name) for p in sig.inputs
            }
            output_sources: dict[str, Source] = {
                p.name: SourceRef(path, p.name) for p in sig.outputs
            }
            return (
                Workflow(
                    (NodeInvocation(path, entry),), (), (), {entry: sig},
                    entry_input_ports=in_ports, exit_output_ports=out_ports,
                    input_sources=input_sources, output_sources=output_sources,
                    # The planner's boundary: one arc per Object-bearing port, each
                    # one Object (an Array port was refused above).
                    entry_arcs=tuple(
                        Arc(Endpoint((), p.name), Endpoint(path, p.name))
                        for p in sig.inputs if p.object_bearing
                    ),
                    exit_arcs=tuple(
                        Arc(Endpoint(path, p.name), Endpoint((), p.name))
                        for p in sig.outputs if p.object_bearing
                    ),
                    **_boundary_ranks(entry_proc),
                ),
                diags,
            )
        diags.error(errors.UNSUPPORTED_FEATURE, f"entry process {entry!r} is not a composite")
        return None, diags

    # The entry composite's declared ports, tagged Object-bearing (for classifying
    # `interface` bindings, and -- on the output side -- for telling a Pure Data
    # pass-through return from an Object one during the flattening). Values are
    # `{type, phase}` specs like an atomic's.
    in_ports = {
        n: _object_bearing((s or {}).get("type", ""), domains)
        for n, s in (entry_proc.get("inputs") or {}).items()
    }
    out_ports = {
        n: _object_bearing((s or {}).get("type", ""), domains)
        for n, s in (entry_proc.get("outputs") or {}).items()
    }

    lengths = _boundary_lengths(
        expansion, in_ports, _boundary_ranks(entry_proc)["entry_input_ranks"], diags
    )
    stated_arms = _stated_arms(expansion)
    stated_loops = _stated_loops(expansion)
    exp, precedence = _expand_body(
        entry, entry_proc, procs, atomic, in_ports, out_ports, interface, lengths,
        {path: arm for _i, path, arm in stated_arms}, domains, diags, assume,
        {path: (count, ended) for _i, path, count, ended in stated_loops},
    )
    _check_stated_arms(stated_arms, exp, procs, diags)
    _check_stated_loops(stated_loops, exp, procs, diags)
    _check_stated_lengths(lengths, exp, procs, diags)

    return (
        Workflow(
            tuple(exp.activities), tuple(exp.arcs), tuple(precedence), exp.used,
            entry_input_ports=in_ports, exit_output_ports=out_ports,
            # Where every value comes from, for the runner (D26-0, D57); the scheduler
            # does not read these, so the plan is unaffected.
            input_sources=exp.input_sources, output_sources=exp.output_sources,
            # Nested composite invocation boundaries for the runner's contract checks
            # (D34); value-independent, so the plan is unaffected.
            composites=exp.composites,
            # The Object-bearing boundary as the planner reads it, an arc per Object.
            entry_arcs=tuple(exp.entry_arcs),
            exit_arcs=tuple(exp.exit_arcs),
            through_arcs=tuple(exp.through_arcs),
            # How many invocations each map / fold made, and the lengths the runner
            # has to check (D57); the scheduler does not read these either.
            iterations=exp.iterations,
            length_checks=tuple(exp.length_checks),
            # Which arm each branch reached was expanded with, and the ones that could
            # not be decided -- for the runner, which states the arms it can (D63).
            arms=exp.arms,
            undecided_branches=exp.undecided,
            # What waits for a condition produced during the run (D64): the planner
            # reads these, and the branches for the plan's `decision` entries.
            branch_gates=exp.branch_gates,
            arc_gates={arc: frozenset(waits) for arc, waits in exp.arc_gates.items()},
            gates=tuple(exp.gates),
            loops=exp.loops,
            undecided_loops=exp.undecided_loops,
            # The traversals whose length is made during the run (D70): the runner
            # states them, the planner marks the ones still waiting.
            lengths=exp.length_gates,
            **_boundary_ranks(entry_proc),
        ),
        diags,
    )


def _boundary_ranks(entry_proc: dict) -> dict:
    """Every boundary port's Array rank -- the shape its `interface` binding takes (a
    spot, or lists of spots that deep)."""
    return {
        "entry_input_ranks": {
            n: _array_rank((s or {}).get("type", ""))
            for n, s in (entry_proc.get("inputs") or {}).items()
        },
        "exit_output_ranks": {
            n: _array_rank((s or {}).get("type", ""))
            for n, s in (entry_proc.get("outputs") or {}).items()
        },
    }


@dataclass
class _StatedLengths:
    """What `expansion.lengths` says, as this reader uses it (§6.13): a Pure Data Array
    entry input's length (`entry`, port -> length), one inner Array's of a nested one
    (`inner`, (port, index) -> length), and the length of a value made during the run
    (`made`, (node, port, index) -> (position, length), design.md D70)."""

    entry: dict[str, int] = field(default_factory=dict)
    inner: dict[tuple[str, tuple[int, ...]], int] = field(default_factory=dict)
    made: dict[tuple[NodePath, str, tuple[int, ...]], tuple[int, int]] = field(
        default_factory=dict
    )


def _boundary_lengths(
    expansion, in_ports: dict[str, bool], ranks: dict[str, int], diags: Diagnostics
) -> _StatedLengths:
    """The stated lengths this reader uses, with every entry at the boundary checked
    against the entry's input ports (§6.13, §9.3). One inside the workflow -- a value
    an atomic makes -- is checked once the expansion has been made
    (`_check_stated_lengths`), since only then is it known what it names.

    Read leniently, as `interface` is: the document has not been validated when a
    workflow is read, so an entry not shaped as one is skipped here and is the document
    validation's to report. Of the well-formed ones, anything this reader cannot use is
    refused rather than ignored, since a length that was stated and then not read would
    let a document believe it had said something."""
    stated = _StatedLengths()
    entries = expansion.get("lengths") if isinstance(expansion, dict) else None
    if not isinstance(entries, list):
        return stated
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        node, port, index, length = (
            entry.get("node"), entry.get("port"), entry.get("index", []), entry.get("length")
        )
        if not (
            isinstance(node, list) and isinstance(port, str) and isinstance(index, list)
            and isinstance(length, int) and not isinstance(length, bool) and length >= 0
            and all(isinstance(k, int) and not isinstance(k, bool) and k >= 0 for k in index)
        ):
            continue
        where = f"expansion.lengths[{i}]"
        if node:
            # A value made during the run -- an atomic's output, or what a region not
            # decided before the run hands on: the run counts it once it exists (D70).
            if all(isinstance(x, str) or (isinstance(x, int) and not isinstance(x, bool))
                   for x in node):
                stated.made.setdefault((tuple(node), port, tuple(index)), (i, length))
        elif port not in in_ports or not ranks.get(port):
            diags.error(
                errors.LENGTH_UNKNOWN_PORT,
                f"{where}: {port!r} is "
                + ("not an entry input" if port not in in_ports else "not an Array")
                + " of the workflow, so it has no length to state",
                where,
            )
        elif in_ports[port]:
            diags.error(
                errors.LENGTH_ON_OBJECT_PORT,
                f"{where}: {port!r} is an Array of Objects; its length is the length of "
                "its interface.inputs binding, one spot per element",
                where,
            )
        elif len(index) >= ranks[port]:
            # An inner Array is one level in per index; deeper than the type nests, the
            # element named is not an Array at all.
            diags.error(
                errors.LENGTH_UNKNOWN_PORT,
                f"{where}: {port!r} nests Arrays {ranks[port]} deep, so index {index} "
                "names no Array whose length could be stated",
                where,
            )
        elif index:
            stated.inner.setdefault((port, tuple(index)), length)
        else:
            stated.entry.setdefault(port, length)
    # An inner Array is one element of the Array around it: there have to be that many.
    for (port, index), _length in list(stated.inner.items()):
        outer = stated.entry.get(port) if len(index) == 1 else stated.inner.get(
            (port, index[:-1])
        )
        if outer is not None and index[-1] >= outer:
            diags.error(
                errors.LENGTH_UNKNOWN_PORT,
                f"expansion.lengths: {port!r} index {list(index)} names an element past "
                f"the {outer} stated for the Array around it",
                "expansion.lengths",
            )
            del stated.inner[(port, index)]
    return stated


def _stated_arms(expansion) -> list[tuple[int, NodePath, str]]:
    """The well-formed `expansion.arms` entries, `(position, branch path, arm)`, read
    leniently as `_boundary_lengths` reads lengths: an entry not shaped as one is the
    document validation's to report. The first entry for a path is the one used (a
    repeat is `duplicate_arm` there)."""
    entries = expansion.get("arms") if isinstance(expansion, dict) else None
    if not isinstance(entries, list):
        return []
    stated: list[tuple[int, NodePath, str]] = []
    seen: set[NodePath] = set()
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        node, arm = entry.get("node"), entry.get("arm")
        if not (isinstance(node, list) and node and arm in _ARMS):
            continue
        if not all(isinstance(x, str) or (isinstance(x, int) and not isinstance(x, bool))
                   for x in node):
            continue
        path = tuple(node)
        if path not in seen:
            seen.add(path)
            stated.append((i, path, arm))
    return stated


def _stated_loops(expansion) -> list[tuple[int, NodePath, int, bool]]:
    """The well-formed `expansion.loops` entries, `(position, loop path, count,
    ended)`, read leniently as `_stated_arms` reads arms: an entry not shaped as one is
    the document validation's to report, and the first entry for a path is the one
    used (a repeat is `duplicate_loop` there)."""
    entries = expansion.get("loops") if isinstance(expansion, dict) else None
    if not isinstance(entries, list):
        return []
    stated: list[tuple[int, NodePath, int, bool]] = []
    seen: set[NodePath] = set()
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        node, count, ended = entry.get("node"), entry.get("count"), entry.get("ended")
        if not (
            isinstance(node, list) and node
            and isinstance(count, int) and not isinstance(count, bool) and count >= 1
            and isinstance(ended, bool)
        ):
            continue
        if not all(isinstance(x, str) or (isinstance(x, int) and not isinstance(x, bool))
                   for x in node):
            continue
        path = tuple(node)
        if path not in seen:
            seen.add(path)
            stated.append((i, path, count, ended))
    return stated


def _check_stated_loops(
    stated: list[tuple[int, NodePath, int, bool]], exp, procs: dict, diags: Diagnostics
) -> None:
    """Every stated loop the expansion did not read must be one it had no reason to:
    inside an arm or an invocation that does not occur (`_does_not_occur`), or under
    something already refused. Anything else names no `do_while` of this expansion
    (`loop_unknown_node`)."""
    for i, path, _count, _ended in stated:
        if path in exp.used_loops or _does_not_occur(path, exp, procs, "do_while"):
            continue
        diags.error(
            errors.LOOP_UNKNOWN_NODE,
            f"expansion.loops[{i}]: {format_node_path(path)!r} names no do_while node of "
            "this expansion",
            f"expansion.loops[{i}]",
        )


def _check_stated_lengths(stated: _StatedLengths, exp, procs: dict, diags: Diagnostics) -> None:
    """Every stated length of a value made during the run that the expansion did not
    read must be one it had no reason to (`_does_not_occur`): the value of an activity
    inside an arm not taken or an invocation not made. Anything else -- an activity
    that is not there, or one whose value no traversal reads the length of -- is
    `length_unknown_node` (design.md D70)."""
    for (node, port, index), (i, _length) in stated.made.items():
        if exp is not None and (
            (node, port, index) in exp.used_made or _does_not_occur(node, exp, procs, None)
        ):
            continue
        diags.error(
            errors.LENGTH_UNKNOWN_NODE,
            f"expansion.lengths[{i}]: {format_node_path(node)!r} port {port!r}"
            + (f" index {list(index)}" if index else "")
            + " is not a value whose length a map or fold of this expansion reads",
            f"expansion.lengths[{i}]",
        )


def _does_not_occur(path: NodePath, exp, procs: dict, kind: str | None) -> bool:
    """Whether `path` names a node of `kind` that this expansion has no reason to
    reach: inside the arm a reached branch did not take, inside an invocation a reached
    loop has not made, or under a branch or loop that could not be expanded (already
    reported). Judged by structure -- an iteration index is not bounds-checked."""
    reached = {**exp.branch_nodes, **exp.loop_nodes}
    enclosing = [q for q in reached if len(q) < len(path) and path[: len(q)] == q]
    if not enclosing:
        return False
    q = max(enclosing, key=len)
    rest = path[len(q):]
    node = reached[q]
    if q in exp.branch_nodes:
        chosen = exp.arms.get(q)
        if chosen is None:
            return True  # under an undecided branch: refused there already
        other = node.get("else" if chosen == "then" else "then")
        other_proc = procs.get(other.get("process")) if isinstance(other, dict) else None
        return isinstance(other_proc, dict) and _names_node(other_proc, rest, procs, kind)
    loop = exp.loops.get(q)
    if loop is None:
        return True  # a loop that could not be expanded: refused there already
    if not rest or not isinstance(rest[0], int) or rest[0] < loop.count:
        return False
    target = procs.get(node.get("process"))
    return isinstance(target, dict) and _names_node(target, rest[1:], procs, kind)


def _check_stated_arms(
    stated: list[tuple[int, NodePath, str]], exp, procs: dict, diags: Diagnostics
) -> None:
    """Every stated arm the expansion did not read must be one it had no reason to:
    a branch inside an arm it did not choose, or under a branch it could not decide
    (already reported). Anything else names no branch of this expansion
    (`arm_unknown_node`) -- no branch at that path, or an invocation that is not
    there."""
    for i, path, _arm in stated:
        if path in exp.used_arms or _does_not_occur(path, exp, procs, "branch"):
            continue
        diags.error(
            errors.ARM_UNKNOWN_NODE,
            f"expansion.arms[{i}]: {format_node_path(path)!r} names no branch node of "
            "this expansion",
            f"expansion.arms[{i}]",
        )


def _names_node(proc, rel: NodePath, procs: dict, kind: str | None, depth: int = 0) -> bool:
    """Whether `rel`, read inside the composite `proc`, names a node of `kind` (a
    `branch`, a `do_while`) -- by structure alone (an iteration index after a map,
    fold or do_while is not bounds-checked: the invocations were never made). A
    branch's arms are both looked into."""
    if not rel or depth > 64 or not isinstance(proc, dict):
        return False
    head, rest = rel[0], rel[1:]
    node = _body_nodes(proc).get(head) if isinstance(head, str) else None
    if node is None:
        return False
    node_kind = node.get("kind")
    if not rest:
        return node_kind == kind
    if node_kind in ("map", "fold", "do_while"):
        if isinstance(rest[0], int):
            rest = rest[1:]
        target = procs.get(node.get("process"))
        return bool(rest) and _names_node(target, rest, procs, kind, depth + 1)
    if node_kind == "branch":
        return any(
            _names_node(procs.get(arm.get("process")), rest, procs, kind, depth + 1)
            for arm in (node.get("then"), node.get("else")) if isinstance(arm, dict)
        )
    return _names_node(procs.get(node.get("process")), rest, procs, kind, depth + 1)


def _array_rank(type_expr) -> int:
    """How deeply a type nests Arrays: 0 for `Plate`, 2 for `Array<Array<Plate>>`."""
    t = str(type_expr).strip()
    rank = 0
    while t.startswith("Array<") and t.endswith(">"):
        t = t[len("Array<") : -1].strip()
        rank += 1
    return rank


def _atomic_signature(name: str, proc: dict, domains: dict[str, str | None]) -> AtomicProcess:
    def ports(section: str) -> tuple[Port, ...]:
        return tuple(
            Port(port_name, _object_bearing(spec.get("type", ""), domains))
            for port_name, spec in (proc.get(section) or {}).items()
        )

    return AtomicProcess(name, ports("inputs"), ports("outputs"))


def _object_bearing(type_expr: str, domains: dict[str, str | None]) -> bool:
    """True iff a value of this type carries an Object slot (§5.2): an Object
    nominal type, or an Array (possibly nested) whose element type does."""
    t = type_expr.strip()
    if t.startswith("Array<") and t.endswith(">"):
        return _object_bearing(t[len("Array<") : -1], domains)
    if t in _PRIMITIVES:
        return False
    return domains.get(t) == "object"


def _expand_body(entry_name, entry_proc, procs, atomic, in_ports, exit_object_bearing,
                 interface, lengths, arms, domains, diags, assume=None, loops=None):
    """Flatten the entry composite into atomic activities, Object-bearing arcs, and
    precedence edges, following nested composites and expanding `map` / `fold`
    nodes (see `_Expander`).

    `in_ports` / `exit_object_bearing` are the entry's `{port: object_bearing}`
    tables: the first says which entry inputs are Arrays of Objects whose length the
    `interface` gives, the second tells a Pure Data return from an Object-bearing one
    (which the planner places: an exit arc, or a through arc, D60). `lengths` are the
    Pure Data Array entry inputs' stated lengths (`_boundary_lengths`), `arms` the
    branches' stated arms (`_stated_arms`), `assume` the arm to expand an unstated
    branch with whose condition is produced during the run (design.md D64)."""
    exp = _Expander(
        procs, atomic, diags, domains, interface, in_ports, lengths, arms, assume, loops
    )
    # The entry's own inputs are the workflow's boundary inputs: seed the entry
    # scope so `inputs.X` resolves to an `_EntryInput(X)` marker, which propagates
    # into nested composites and is recorded at the atomic that consumes it.
    entry_env = {name: _EntryInput(name) for name in (entry_proc.get("inputs") or {})}
    exp.expand(entry_proc, (), entry_env, (entry_name,))

    # The entry's `returns` are the workflow's boundary outputs: resolve each to the
    # atomic that produces it. Other sources reach here too:
    #  - an entry input returned verbatim (directly, or through nested composites)
    #    resolves to an `_EntryInput` marker -- a pass-through. A Pure Data one reads
    #    the boundary `()`, where the runner seeds entry inputs, so the value it
    #    returns is the one that came in. An Object-bearing one crosses the boundary
    #    twice and nothing in between: it is a *through arc*, entry boundary -> exit
    #    boundary, one per Object (D60). The planner moves it where the output is
    #    bound, or leaves it where it is.
    #  - a nested composite that returns a literal-bound input resolves to a
    #    `_Literal`, a value with no producer at all.
    #  - a `map` / `fold` output is an Array gathered from the invocations
    #    (`_Gathered`): its Objects cross the boundary one element at a time, each on
    #    an exit arc of its own.
    # Every one has a `Source` in `output_sources`, which is what the runner reads.
    siblings = _body_nodes(entry_proc)
    for out_name, source in _returns(entry_proc).items():
        value = exp._resolve(_parse_ref(source), (), entry_env, siblings, (entry_name,))
        # An undeclared port (invalid upstream) counts as Object-bearing, so that
        # nothing is recorded for it as Pure Data.
        object_bearing = exit_object_bearing.get(out_name, True)
        outputs = interface.get("outputs") if isinstance(interface, dict) else None
        if (
            object_bearing and isinstance(value, _Gathered) and value.waits
            and isinstance(outputs, dict) and isinstance(outputs.get(out_name), list)
        ):
            # As many Objects as the run turns out to make (design.md D70): a list of
            # spots says how many there are before anybody knows. Left unbound, the
            # schedule places each where it can rest, however many there are.
            diags.error(
                errors.INTERFACE_SHAPE_MISMATCH,
                f"final output {out_name!r} is an Array of Objects whose length is decided "
                "during the run, so interface.outputs cannot list a spot per element; "
                "leave it unbound and the schedule places each one",
                "interface.outputs",
            )
            continue
        if object_bearing:
            # The planner's exit: one arc per Object, the element index on the
            # boundary end -- from the activity that produced it, or, for an Object
            # that came in at the boundary and was returned untouched, from the entry
            # boundary itself (a through arc). An Array may mix the two, element by
            # element: each Object is placed on its own.
            for index, leaf in _leaves(value):
                exit_end = Endpoint((), out_name, index)
                if isinstance(leaf, _Producer) and not leaf.index:
                    arc = Arc(Endpoint(leaf.path, leaf.port), exit_end)
                    exp.exit_arcs.append(arc)
                    exp._gate_arc(arc, leaf.path)
                elif isinstance(leaf, _EntryInput):
                    arc = Arc(Endpoint((), leaf.name, leaf.index), exit_end)
                    exp.through_arcs.append(arc)
                    exp._gate_arc(arc, ())
        if (resolved := _source_of(value)) is not None:
            exp.output_sources[out_name] = resolved

    # Pure Data fan-in can occasionally add the same precedence edge twice; keep
    # each edge once, in first-seen order for a deterministic activity ordering.
    seen: set[tuple[NodePath, NodePath]] = set()
    precedence: list[tuple[NodePath, NodePath]] = []
    for edge in exp.precedence:
        if edge not in seen:
            seen.add(edge)
            precedence.append(edge)
    return exp, precedence


@dataclass(frozen=True)
class _Producer:
    """The concrete atomic output that ultimately feeds a reference, after
    resolving through any composite boundaries (a `returns` map, or a composite's
    own input). `index` selects one element of that output's Array, where a `map` /
    `fold` traverses it; empty, the whole value.

    What a value has to wait for is never carried on it: a value leaving a region not
    decided before the run comes out of one of the region's gates (`Gate`, design.md
    D66), so its producer *is* that gate, and waiting for the producer is waiting
    for the decision."""

    path: NodePath
    port: str
    index: tuple[int, ...] = ()


@dataclass(frozen=True)
class _EntryInput:
    """A reference that resolves to one of the *workflow's* own entry inputs, i.e.
    a `main`-level input port with no in-body producer. Carried (instead of a
    `_Producer`) so the atomic that ultimately consumes it can be recorded as a
    boundary connection (`Workflow.entry_arcs`, and its `input_sources`); the name
    survives nesting because
    the marker propagates through composite input environments. `index` selects one
    element of an Array entry input, as `_Producer.index` does."""

    name: str
    index: tuple[int, ...] = ()


@dataclass(frozen=True)
class _Literal:
    """A binding to a static literal value (`bind: {port: {value: ...}}`, §11), which
    has no in-body producer. Carried like `_EntryInput` so the atomic that ultimately
    consumes it can be given it as its source (`Workflow.input_sources`); the value
    survives nesting because the marker propagates through composite input
    environments. Recorded for the sibling `ofplang-run` runner alone -- the scheduler
    never reads it."""

    value: object


@dataclass(frozen=True)
class _NodeValue:
    """A value no activity produces: a structured node's own output, which the runner
    records at the node's path -- a `do_while`'s `exhausted` (design.md D65). Its
    source is `[L].exhausted`. A loop decided only during the run hands it on through
    a gate (`Gate`, D66), like everything else it hands on."""

    path: NodePath
    port: str


@dataclass(frozen=True)
class _Gathered:
    """An Array assembled element by element: the output of a `map`, or a `fold`'s
    collected output, element `i` being invocation `i`'s value. Its elements are any
    of the markers above (or None where an invocation produced nothing to read).

    `waits` is non-empty where how many elements there are is a value made during the
    run (design.md D70): the producers of that length. A traversal over it has the same
    length and the same wait -- it too may turn out to have no invocations."""

    items: tuple
    waits: tuple[NodePath, ...] = ()


# Structured node kinds the expansion does not handle. Every kind is expanded now: a
# `branch` with the arm it takes (D63, D64), a `do_while` invocation by invocation (D65).
_UNSUPPORTED_KINDS: set[str] = set()
_ARMS = ("then", "else")
# A `do_while`'s own output (v0 19.3): not any target's, so recorded at the node.
_EXHAUSTED = "exhausted"


class _Expander:
    """Flattens the entry composite into atomic activities, splicing dataflow
    across composite boundaries and expanding `map` / `fold` nodes.

    Node bindings and returns use body dataflow references (v0 §2.6.1): `inputs.X`
    names an input port of the current composite, `Node.Y` an output of a direct
    child. Flattening a nested composite therefore means:

    - inward — a child's `inputs.X` reference resolves to whatever the enclosing
      invocation bound to X;
    - outward — an enclosing `Child.Y` reference resolves through the child's
      `returns[Y]` to the atomic that actually produces the value.

    Both directions are handled by `_resolve`, which walks these boundaries down to
    the producing atomic. Only atomic invocations become activities; a binding to an
    Object-bearing atomic input yields a transport arc, one to a Pure Data input only
    a precedence edge (v0 §11).

    A `map` / `fold` node is expanded into its invocations, invocation `i` under the
    path `node_id, i` (design.md D57): each `each` source gives element `i`, each
    `bind` the whole value, and a `fold`'s carry threads invocation `i`'s output into
    invocation `i + 1`. How many invocations there are -- L -- is the length of the
    `each` sources, which must be known before the run: from an `interface` list for
    an Array of Objects at the boundary, an `expansion` length for a Pure Data one, a
    literal, or another `map` / `fold`'s output. A structured node is expanded once, the
    first time it is reached -- walking the body or resolving a reference to its
    output, whichever comes first -- and its outputs are kept, so a second reference
    reads the same invocations rather than making new ones."""

    def __init__(
        self,
        procs: dict,
        atomic: dict[str, AtomicProcess],
        diags: Diagnostics,
        domains: dict | None = None,
        interface: dict | None = None,
        entry_ports: dict[str, bool] | None = None,
        entry_lengths: _StatedLengths | None = None,
        stated_arms: dict[NodePath, str] | None = None,
        assume: str | None = None,
        stated_loops: dict[NodePath, tuple[int, bool]] | None = None,
    ) -> None:
        self.procs = procs
        self.atomic = atomic
        self.diags = diags
        self.domains = domains or {}
        # The entry composite's input ports -> Object-bearing, and the `interface`
        # bindings of its inputs: an Array of Objects at the boundary has as many
        # elements as its binding has spots (§6.8), which is where L comes from.
        self.entry_ports = entry_ports or {}
        # Read leniently: the document has not been validated yet when a workflow is
        # read (`api` parses first), so a section that is not shaped as a mapping is no
        # bindings here and is the document validation's to report.
        inputs = interface.get("inputs") if isinstance(interface, dict) else None
        self.entry_bindings = dict(inputs) if isinstance(inputs, dict) else {}
        # A Pure Data Array entry input's length, where the document states it (§6.13):
        # the runner counted it off the value it was given (design.md D62) -- the
        # outermost one, and an inner Array's of a nested one (D70). And the length of
        # a value made during the run, once the run has counted it (D70); which of
        # those were read (`used_made`), so the rest can be told apart from a mistake.
        stated = entry_lengths or _StatedLengths()
        self.entry_lengths = stated.entry
        self.inner_lengths = stated.inner
        self.made_lengths = stated.made
        self.used_made: set[tuple[NodePath, str, tuple[int, ...]]] = set()
        # Every `map` / `fold` whose length is a value made during the run (D70).
        self.length_gates: dict[NodePath, LengthGate] = {}
        # A branch's arm, where `expansion.arms` states it (§6.13): branch node path ->
        # `then` / `else`. Which of them a branch reached has read (`used_arms`), so the
        # rest can be told apart from a mistake (`check_stated_arms`).
        self.stated_arms = stated_arms or {}
        self.used_arms: set[NodePath] = set()
        # Every branch reached -> its node, the arm it was expanded with, and the ones
        # whose arm could not be decided -> where their condition comes from.
        self.branch_nodes: dict[NodePath, dict] = {}
        self.arms: dict[NodePath, str] = {}
        self.undecided: dict[NodePath, Source | None] = {}
        # The arm to expand a branch with whose condition is produced during the run and
        # whose arm nobody has stated yet -- the caller's choice, never this reader's
        # (design.md D64). None refuses such a branch (`branch_arm_unknown`).
        self.assume = assume
        # Branches whose condition is produced during the run -> their wait, and the
        # ones being expanded right now, innermost last: (branch path, the condition's
        # producer). Everything invoked inside waits for every producer on the stack.
        self.branch_gates: dict[NodePath, BranchGate] = {}
        self.gate_stack: list[tuple[NodePath, NodePath]] = []
        # A `do_while`'s invocations, where `expansion.loops` states them (D65): loop
        # node path -> (count, ended). Which were read (`used_loops`), every loop reached
        # (`loop_nodes`), and how each was expanded (`loops`).
        self.stated_loops = stated_loops or {}
        self.used_loops: set[NodePath] = set()
        self.loop_nodes: dict[NodePath, dict] = {}
        self.loops: dict[NodePath, LoopGate] = {}
        self.undecided_loops: dict[NodePath, tuple[int, Source | None, Source | None]] = {}
        self.arc_gates: dict[Arc, set[NodePath]] = {}
        # The gate nodes of the regions not decided before the run (`Gate`, D66), in
        # the order they are made.
        self.gates: list[Gate] = []
        self.activities: list[NodeInvocation] = []
        self.arcs: list[Arc] = []
        self.precedence: list[tuple[NodePath, NodePath]] = []
        self.used: dict[str, AtomicProcess] = {}
        # The Object-bearing boundary (SPEC §6.8), one arc per Object crossing it.
        self.entry_arcs: list[Arc] = []
        self.exit_arcs: list[Arc] = []
        # An Object returned exactly as it came in: entry boundary -> exit boundary.
        self.through_arcs: list[Arc] = []
        # Where every value comes from, for the runner only (see `Workflow`):
        # consuming atomic input -> its source, and main output -> its source. Never
        # read for planning, and populating it must not change the plan.
        self.input_sources: dict[Endpoint, Source] = {}
        self.output_sources: dict[str, Source] = {}
        # Nested composite invocation boundaries (D34), keyed by the composite's node
        # path -> CompositeIO. Recorded for the runner's composite contract checks
        # only; the scheduler never reads them. The entry composite
        # `()` is omitted (the runner checks it via its whole-workflow handles, D33).
        self.composites: dict[NodePath, CompositeIO] = {}
        # `map` / `fold` node path -> its invocation count, and the lengths the plan
        # assumed but only the runner can check (see `Workflow`).
        self.iterations: dict[NodePath, int] = {}
        self.length_checks: list[LengthCheck] = []
        # `map` / `fold` node path -> its outputs, once expanded (see the class doc).
        self.structured: dict[NodePath, dict] = {}
        # Atomic process -> whether it can be planned (see `_plannable`), decided once.
        self.plannable: dict[str, bool] = {}
        # Composites whose body `guards` has checked: once each, however often invoked.
        self.guarded: set[str] = set()

    def expand(
        self, comp: dict, prefix: NodePath, inputs_env: dict, stack: tuple[str, ...]
    ) -> None:
        """Expand one composite `comp` whose body node paths are prefixed by
        `prefix`. `inputs_env` maps this composite's input ports to their producer
        (resolved in the enclosing scope); `stack` is the chain of composite process
        names currently open, used to catch recursive definitions."""
        # What this body binds and returns, checked once per composite before any of it
        # is read (`guards`): the reading below drops what it cannot resolve, and a
        # document that would have it drop something is refused instead (D60 Q2).
        name = stack[-1]
        if name not in self.guarded:
            self.guarded.add(name)
            check_body(
                name, comp, self.procs,
                lambda type_expr: _object_bearing(type_expr, self.domains), self.diags,
            )
        siblings = _body_nodes(comp)
        for node in siblings.values():
            self._expand_node(node, prefix, inputs_env, siblings, stack)

    def _expand_node(
        self, node: dict, prefix: NodePath, inputs_env: dict, siblings: dict, stack: tuple[str, ...]
    ) -> None:
        node_id: str = node["id"]  # every body node has an id (see _body_nodes)
        path = prefix + (node_id,)
        kind = node.get("kind")
        if kind in ("map", "fold"):
            # Expanded here, unless a reference to one of its outputs already did.
            self._structured_outputs(node, prefix, inputs_env, siblings, stack)
            return
        if kind == "branch":
            self._branch_outputs(node, prefix, inputs_env, siblings, stack)
            return
        if kind == "do_while":
            self._loop_outputs(node, prefix, inputs_env, siblings, stack)
            return
        if kind in _UNSUPPORTED_KINDS:
            self.diags.error(
                errors.UNSUPPORTED_FEATURE,
                f"structured node {node_id!r} (kind {kind!r}) is out of scope",
            )
            return
        pname = node.get("process")
        if pname not in self.procs:
            self.diags.error(
                errors.PROCESS_NOT_DEFINED,
                f"node {node_id!r} invokes undefined process {pname!r}",
            )
            return
        assert isinstance(pname, str)  # a key of the str-keyed self.procs

        child_kind = self.procs[pname].get("kind")
        if child_kind == "atomic":
            items = [
                (port, section,
                 self._resolve(_parse_ref(binding), prefix, inputs_env, siblings, stack))
                for section in ("state", "bind")
                for port, binding in (node.get(section) or {}).items()
            ]
            self._invoke_atomic(path, pname, items)
        elif child_kind == "composite":
            # A composite invocation is structural: resolve its input bindings here,
            # then expand its body one level deeper with those producers in scope.
            if pname in stack:
                self.diags.error(
                    errors.RECURSIVE_COMPOSITE,
                    f"composite {pname!r} is recursively defined (via node {node_id!r})",
                )
                return
            child_env = self._resolve_inputs(node, prefix, inputs_env, siblings, stack)
            self.expand(self.procs[pname], path, child_env, stack + (pname,))
            # Record this composite invocation's value-layer boundary for the runner's
            # contract checks (D34): its inputs (from `child_env`) and its outputs (its
            # `returns`, resolved to producing atomics in its own scope). Value-
            # independent metadata; the scheduler never reads it.
            self._record_composite(pname, path, child_env, stack)
        else:
            self.diags.error(
                errors.UNSUPPORTED_FEATURE,
                f"node {node_id!r} invokes process {pname!r} of unsupported kind {child_kind!r}",
            )

    def _invoke_atomic(self, path: NodePath, pname: str, items: list) -> None:
        """One atomic invocation at `path`: a processing activity, with each input
        wired to its source. `items` is `(port, section, resolved value)` per bound
        input; the section is consulted only for a port the process does not declare.

        An Object-bearing port gets an Object arc (a transport) and a precedence edge,
        a Pure Data port a precedence edge; every port gets its `Source`."""
        if not self._plannable(pname):
            return
        self.activities.append(NodeInvocation(path, pname))
        sig = self.atomic[pname]
        self.used[pname] = sig
        # Inside the arm of a branch whose condition is produced during the run: nothing
        # here starts before the condition exists (design.md D64).
        for _branch, producer in self.gate_stack:
            self.precedence.append((producer, path))
        # 🔴 Whether a binding moves an Object is the target **port's type**, never
        # the section it is written under. The spec pairs the two (`state` for
        # Object-bearing ports, `bind` for Pure Data, v0 §11), but this reader does
        # not run the validator, and a section that disagrees with the port is a
        # document to diagnose upstream, not one to mis-plan: read by section, a Pure
        # Data entry input written under `state` became an Object boundary input the
        # interface was then required to place on a spot, and a literal under
        # `state` was dropped. A port the process does not declare (invalid
        # upstream) falls back to its section, which is all there is to go on.
        object_ports = {p.name: p.object_bearing for p in sig.inputs}
        for port, section, value in items:
            object_bearing = object_ports.get(port, section == "state")
            if value is None:
                continue  # an unconnected workflow input
            dst = Endpoint(path, port)
            # The runner's record of where this input's value comes from, whatever kind
            # of source it is (see `model.Source`).
            source = _source_of(value)
            if source is not None:
                self.input_sources[dst] = source
            if isinstance(value, _Literal | _NodeValue):
                # A static literal, or a node's own value the runner records: no
                # producer, no arc -- its source is all there is. (A literal on an
                # Object-bearing port is refused by the guards.)
                continue
            if isinstance(value, _EntryInput):
                # A workflow entry input -- or one element of it: no in-body producer,
                # so no precedence. An Object-bearing port is a boundary connection the
                # planner places (an element of an Array on an arc of its own); a Pure
                # Data one occupies no spot, and its source is the boundary `()`.
                if object_bearing:
                    arc = Arc(Endpoint((), value.name, value.index), dst)
                    self.entry_arcs.append(arc)
                    self._gate_arc(arc, ())
                continue
            if isinstance(value, _Gathered):
                # An Array assembled from several invocations, read whole (a Pure Data
                # port: an Object-bearing Array port is refused above). It waits for
                # every one of them; where its value comes from is `input_sources`,
                # which no per-port arc could say.
                for _index, leaf in _leaves(value):
                    if isinstance(leaf, _Producer):
                        self.precedence.append((leaf.path, path))
                continue
            self.precedence.append((value.path, path))
            if object_bearing:
                arc = Arc(Endpoint(value.path, value.port, value.index), dst)
                self.arcs.append(arc)
                self._gate_arc(arc, value.path)
            # A Pure Data one is the precedence edge above, and its source.

    def _gate_arc(
        self,
        arc: Arc,
        src: NodePath,
        region: NodePath | None = None,
        waits: tuple[NodePath, ...] = (),
    ) -> None:
        """Record what the move along `arc` waits for (design.md D64, D66): the
        condition of every region being expanded that the move enters from outside --
        an Object moved into an arm before the arm is known might have been wanted
        elsewhere. Read off the structure, from where the move starts: `src` is the
        producing activity's path, `()` for the boundary.

        `region` / `waits` name one more region the move enters, for a move into one of
        its gates, which is made once the region's own expansion is over."""
        waiting = set()
        for branch, producer in self.gate_stack:
            if src[: len(branch)] != branch:
                waiting.add(producer)
        if region is not None and src[: len(region)] != region:
            waiting.update(waits)
        if waiting:
            self.arc_gates.setdefault(arc, set()).update(waiting)

    def _through_gates(
        self,
        base: NodePath,
        region: NodePath,
        outputs: dict,
        objects: set[str],
        waits: tuple[NodePath, ...],
    ) -> dict:
        """What a region not decided before the run hands on, each output through a
        gate of its own (`Gate`, design.md D66): `base + (port,)` -- an Object-bearing
        one per Object (`_hold`), a Pure Data one whole (`_pass`)."""
        return {
            port: (
                self._hold(base + (port,), region, value, waits)
                if port in objects
                else self._pass(base + (port,), region, value, waits)
            )
            for port, value in outputs.items()
        }

    def _hold(self, path: NodePath, region: NodePath, value, waits: tuple[NodePath, ...]):
        """`value` with every Object it is made of moved into a holding gate at `path`
        (plus the element index, for an Array's element), and read from there.

        The move into the gate is the region's exit move (design.md D66): at most one
        move, from wherever the Object was left -- by the arm, or by whatever made it
        when the arm only passes it along. The gate starts after the decision, so
        whatever takes the Object from it does too."""
        if value is None:
            return None
        if isinstance(value, _Gathered):
            return _Gathered(
                tuple(
                    self._hold(path + (i,), region, item, waits)
                    for i, item in enumerate(value.items)
                )
            )
        self.gates.append(Gate(path, region, True, waits))
        dst = Endpoint(path, GATE_IN)
        source = _source_of(value)
        if source is not None:
            self.input_sources[dst] = source
        for producer in waits:
            self.precedence.append((producer, path))
        if isinstance(value, _EntryInput):
            arc = Arc(Endpoint((), value.name, value.index), dst)
            self.entry_arcs.append(arc)
            self._gate_arc(arc, (), region, waits)
        elif isinstance(value, _Producer):
            self.precedence.append((value.path, path))
            arc = Arc(Endpoint(value.path, value.port, value.index), dst)
            self.arcs.append(arc)
            self._gate_arc(arc, value.path, region, waits)
        return _Producer(path, GATE_OUT_PORT)

    def _pass(self, path: NodePath, region: NodePath, value, waits: tuple[NodePath, ...]):
        """`value`, a Pure Data output of a region not decided before the run, read
        through a gate at `path` that occupies nothing and starts after the decision
        and after everything the value is made of (design.md D66)."""
        if value is None:
            return None
        self.gates.append(Gate(path, region, False, waits))
        source = _source_of(value)
        if source is not None:
            self.input_sources[Endpoint(path, GATE_IN)] = source
        for producer in waits:
            self.precedence.append((producer, path))
        for _index, leaf in _leaves(value):
            if isinstance(leaf, _Producer):
                self.precedence.append((leaf.path, path))
        return _read_through(path, value)

    def _plannable(self, pname: str) -> bool:
        """Whether an atomic process can be planned in this stage (design.md D57): not
        if any of its ports is an Array of Objects. Each element of such an Array is an
        Object on a spot of its own, and a mode that maps a port to one spot cannot
        place them; the modes that could are not defined yet. Decided -- and reported --
        once per process, however many invocations a traversal makes of it."""
        if pname in self.plannable:
            return self.plannable[pname]
        proc = self.procs.get(pname) or {}
        arrays = [
            f"{side}.{port}"
            for side in ("inputs", "outputs")
            for port, spec in (proc.get(side) or {}).items()
            if isinstance(spec, dict)
            and _array_rank(spec.get("type", "")) > 0
            and _object_bearing(str(spec.get("type", "")), self.domains)
        ]
        self.plannable[pname] = not arrays
        if arrays:
            self.diags.error(
                errors.UNSUPPORTED_FEATURE,
                f"atomic process {pname!r} has Object-bearing Array port(s) {arrays}: each "
                "element is an Object on a spot of its own, which a mode cannot place yet; "
                "traverse the Array with a map or fold instead",
            )
        return not arrays

    def _structured_outputs(
        self, node: dict, prefix: NodePath, inputs_env: dict, siblings: dict, stack: tuple[str, ...]
    ) -> dict:
        """Expand a `map` / `fold` node once and return its outputs (port -> value)."""
        node_id = node["id"]
        path = prefix + (node_id,)
        if path in self.structured:
            return self.structured[path]
        self.structured[path] = {}  # a reference back into itself finds nothing
        kind = node.get("kind")
        pname = node.get("process")
        if pname not in self.procs:
            self.diags.error(
                errors.PROCESS_NOT_DEFINED,
                f"node {node_id!r} invokes undefined process {pname!r}",
            )
            return {}
        if pname in stack:
            self.diags.error(
                errors.RECURSIVE_COMPOSITE,
                f"composite {pname!r} is recursively defined (via node {node_id!r})",
            )
            return {}

        def resolved(section: str) -> dict:
            return {
                port: self._resolve(_parse_ref(binding), prefix, inputs_env, siblings, stack)
                for port, binding in (node.get(section) or {}).items()
            }

        each, bind = resolved("each"), resolved("bind")
        traversal = self._traversal_length(path, kind, each)
        if traversal is None:
            return {}
        length, waits = traversal
        self.iterations[path] = length
        # Whose length is a value made during the run (design.md D70): nothing of it
        # starts before that value exists, as nothing of a branch starts before its
        # condition does -- whichever length is planned.
        for producer in waits:
            self.gate_stack.append((path, producer))
        try:
            if kind == "map":
                outputs = self._expand_map(path, pname, each, bind, length, stack)
            else:
                outputs = self._expand_fold(path, node, pname, resolved("carry"), each, bind,
                                            length, stack, waits)
        finally:
            for _producer in waits:
                self.gate_stack.pop()
        if waits:
            # What it gathers is as long as it turns out to be, and so is what traverses
            # that in turn.
            outputs = {
                port: replace(value, waits=waits) if isinstance(value, _Gathered) else value
                for port, value in outputs.items()
            }
        self.structured[path] = outputs
        return outputs

    def _branch_outputs(
        self, node: dict, prefix: NodePath, inputs_env: dict, siblings: dict, stack: tuple[str, ...]
    ) -> dict:
        """Expand a `branch` node once, with its one arm, and return the outputs it
        exposes (port -> value). Design.md D63.

        The arm is the branch's own path `P`: an atomic arm is the activity at `P`, a
        composite arm's body is under `P` -- the branch invokes it as an ordinary node
        would, so no arm name enters a path. An implicit `else` invokes nothing and
        returns each Object-bearing argument as it came (v0 20).

        Which arm is decided by where the condition's value comes from: a literal
        decides it here; an entry input (or one element of one) is the run's to state,
        in `expansion.arms`; anything else is produced during the run, and is the arm
        the run states once the value exists or, until then, the one the caller says to
        assume (design.md D64) -- with nothing of the branch starting before the
        condition (`BranchGate`). Without either it is `branch_arm_unknown`: planning
        an arm nobody chose would be a guess."""
        node_id = node["id"]
        path = prefix + (node_id,)
        if path in self.structured:
            return self.structured[path]
        self.structured[path] = {}  # a reference back into itself finds nothing
        self.branch_nodes[path] = node
        arm = self._decide_arm(path, node, prefix, inputs_env, siblings, stack)
        if arm is None:
            return {}
        self.arms[path] = arm
        env = {
            port: self._resolve(_parse_ref(binding), prefix, inputs_env, siblings, stack)
            for port, binding in (node.get("args") or {}).items()
        }
        gate = self.branch_gates.get(path)
        waits = gate.waits if gate is not None else ()
        for producer in waits:
            self.gate_stack.append((path, producer))
        try:
            outputs, objects = self._expand_arm(node, path, arm, env, stack)
        finally:
            for _producer in waits:
                self.gate_stack.pop()
        if gate is not None:
            # Decided only during the run (design.md D66): everything the branch hands
            # on -- what its arm made, and an argument it returns untouched alike --
            # leaves through a gate, whichever arm was expanded, and whether or not the
            # arm is known yet. The gates are part of the shape, so a decision changes
            # what is in the arm, never what surrounds it.
            outputs = self._through_gates(path + (GATE_OUT,), path, outputs, objects, waits)
        self.structured[path] = outputs
        return outputs

    def _expand_arm(
        self, node: dict, path: NodePath, arm: str, env: dict, stack
    ) -> tuple[dict, set[str]]:
        """Invoke a branch's chosen arm at the branch's own path and return what the
        node exposes (port -> value), v0 20.1, 20.3, with the Object-bearing ones."""
        node_id = node["id"]
        arm_node = node.get(arm)
        if isinstance(arm_node, dict):
            pname = arm_node.get("process")
            if not isinstance(pname, str) or pname not in self.procs:
                self.diags.error(
                    errors.PROCESS_NOT_DEFINED,
                    f"branch {node_id!r} {arm} arm invokes undefined process {pname!r}",
                )
                return {}, set()
            if pname in stack:
                self.diags.error(
                    errors.RECURSIVE_COMPOSITE,
                    f"composite {pname!r} is recursively defined (via branch {node_id!r})",
                )
                return {}, set()
            produced = self._invoke(pname, path, env, stack)
            arm_outputs = self.procs[pname].get("outputs") or {}
            objects = {
                port for port, spec in arm_outputs.items()
                if _object_bearing(str((spec or {}).get("type", "")), self.domains)
            }
        else:
            # The implicit identity arm: each Object-bearing argument, as it came. Which
            # arguments carry an Object is read off the `then` arm's same-name inputs.
            then_node = node.get("then")
            then = then_node if isinstance(then_node, dict) else {}
            then_inputs = (self.procs.get(then.get("process")) or {}).get("inputs") or {}
            objects = {
                port for port in env
                if _object_bearing(str((then_inputs.get(port) or {}).get("type", "")),
                                   self.domains)
            }
            produced = {port: env[port] for port in objects}
        # What the node exposes (v0 20.1, 20.3): the `common` outputs of an explicit
        # `outputs`, or else the Object-bearing ones.
        section = node.get("outputs")
        if isinstance(section, dict):
            exposed = {
                port for port, spec in section.items()
                if isinstance(spec, dict) and spec.get("mode") == "common"
            }
        else:
            exposed = objects
        return {port: produced.get(port) for port in exposed}, objects & exposed

    def _decide_arm(self, path, node, prefix, inputs_env, siblings, stack) -> str | None:
        """The arm a branch at `path` is expanded with, or None (reported)."""
        where = f"branch node {format_node_path(path)!r}"
        stated = self.stated_arms.get(path)
        if stated is not None:
            self.used_arms.add(path)
        value = self._resolve(
            _parse_ref(node.get("condition")), prefix, inputs_env, siblings, stack
        )
        if value is None:
            if not any(d.severity == "error" for d in self.diags.items):
                self.undecided[path] = None
                self.diags.error(
                    errors.BRANCH_ARM_UNKNOWN,
                    f"{where}: its condition resolves to no value",
                )
            # Otherwise nothing to decide on because something upstream was already
            # refused: the arm is that refusal's consequence, not a second mistake.
            return None
        waits = _waits_of(value)
        if waits is not None:
            # Settled only during the run (design.md D64, D66): an activity's output, or
            # what a region not yet decided hands on -- which comes out of the region's
            # gate, so it waits for that decision too, being its producer. The arm is
            # the one the run states once the value is settled -- holding it to the value
            # is the run's part, since the scheduler never sees one -- or, until then,
            # the one the caller says to assume. Either way nothing of the branch starts
            # before then.
            condition = _source_of(value)
            assert condition is not None  # a value with something to wait for has a source
            if stated is not None:
                self.branch_gates[path] = BranchGate(condition, stated, False, waits)
                return stated
            self.undecided[path] = condition
            if self.assume is not None:
                self.branch_gates[path] = BranchGate(condition, self.assume, True, waits)
                return self.assume
            self.diags.error(
                errors.BRANCH_ARM_UNKNOWN,
                f"{where}: its condition is produced during the run, so which arm it takes "
                "is not known before it",
            )
            return None
        if isinstance(value, _Literal):
            # The value is in the workflow: the scheduler can read the arm off it.
            arm = "then" if value.value is True else "else"
            if stated is not None and stated != arm:
                self.diags.error(
                    errors.ARM_MISMATCH,
                    f"{where}: expansion.arms says {stated}, but its condition is the "
                    f"literal {value.value!r}, which takes the {arm} arm",
                )
                return None
            return arm
        if isinstance(value, _EntryInput):
            if stated is not None:
                return stated
            self.undecided[path] = _source_of(value)
            self.diags.error(
                errors.BRANCH_ARM_UNKNOWN,
                f"{where}: its condition is the entry input {value.name!r}, a value the "
                "scheduler is not given; the run states the arm in expansion.arms",
            )
            return None
        self.undecided[path] = _source_of(value)
        self.diags.error(
            errors.BRANCH_ARM_UNKNOWN,
            f"{where}: its condition is produced during the run, so which arm it takes "
            "is not known before it",
        )
        return None

    def _loop_outputs(
        self, node: dict, prefix: NodePath, inputs_env: dict, siblings: dict, stack: tuple[str, ...]
    ) -> dict:
        """Expand a `do_while` node once and return its outputs (port -> value).
        Design.md D65.

        Invocation `i` is under `[L, i]`, as a `fold`'s is: it gets the node's `bind`
        values and the carry -- the node's `carry` bindings first, then the previous
        invocation's carry outputs. Whether invocation `i + 1` happens is what invocation
        `i`'s condition says, so the invocations made are as many as the conditions so
        far decide: a literal one here (`true` runs to a literal `max_iterations`), one
        the run has stated in `expansion.loops`, and -- for one settled only during the
        run -- the loop is planned to end at the invocation it is in, if the caller says
        to assume (`assume`); it grows by one each time the run says it goes on.

        Nothing of invocation `i + 1` starts before invocation `i`'s condition is
        settled, and nothing the loop hands on before its last one is: its carry and
        collected outputs and `exhausted` wait for it, whichever invocation made them --
        an invocation's own work runs before its condition is known, so an Object made
        by it could otherwise leave for what follows the loop and be wanted by the next
        invocation instead."""
        node_id = node["id"]
        path = prefix + (node_id,)
        if path in self.structured:
            return self.structured[path]
        self.structured[path] = {}  # a reference back into itself finds nothing
        self.loop_nodes[path] = node
        where = f"do_while node {format_node_path(path)!r}"
        pname = node.get("process")
        if pname not in self.procs:
            self.diags.error(
                errors.PROCESS_NOT_DEFINED,
                f"node {node_id!r} invokes undefined process {pname!r}",
            )
            return {}
        if pname in stack:
            self.diags.error(
                errors.RECURSIVE_COMPOSITE,
                f"composite {pname!r} is recursively defined (via node {node_id!r})",
            )
            return {}
        assert isinstance(pname, str)  # a key of the str-keyed self.procs

        def resolved(section: str) -> dict:
            return {
                port: self._resolve(_parse_ref(binding), prefix, inputs_env, siblings, stack)
                for port, binding in (node.get(section) or {}).items()
            }

        carry, bind = resolved("carry"), resolved("bind")
        target_outputs = self.procs[pname].get("outputs") or {}
        modes = self._loop_modes(path, node, set(carry), target_outputs)
        if modes is None:
            return {}
        # The carried Objects: decided only during the run, each one is moved into a
        # holding gate at the end of every invocation (design.md D66), where the next
        # invocation takes it from and where it leaves the loop from.
        carried_objects = {
            port for port in carry
            if _object_bearing(str((target_outputs.get(port) or {}).get("type", "")),
                               self.domains)
        }
        condition_spec = node.get("condition")
        condition_port = (
            condition_spec.get("output") if isinstance(condition_spec, dict) else None
        )
        limit = self._resolve(
            _parse_ref(node.get("max_iterations")), prefix, inputs_env, siblings, stack
        )
        bound = (
            limit.value
            if isinstance(limit, _Literal) and _waits_of(limit) is None
            and isinstance(limit.value, int) and not isinstance(limit.value, bool)
            else None
        )
        stated = self.stated_loops.get(path)
        if stated is not None:
            self.used_loops.add(path)
            count, ended = stated
            if bound is not None and (count > bound or (count == bound and not ended)):
                self.diags.error(
                    errors.LOOP_COUNT_MISMATCH,
                    f"{where}: expansion.loops says {count} invocation(s), "
                    + ("ended" if ended else "not ended")
                    + f", but max_iterations is {bound}",
                )
                return {}

        def mismatch(i: int, said: str) -> dict:
            self.diags.error(
                errors.LOOP_COUNT_MISMATCH,
                f"{where}: expansion.loops says the loop {said} after invocation {i}, "
                "but its condition there is a literal that says otherwise",
            )
            return {}

        state = dict(carry)
        collected: dict[str, list] = {p: [] for p, mode in modes.items() if mode == "collect"}
        waits: tuple[NodePath, ...] = ()  # what invocation `i` waits for
        condition = None
        ended = False
        assumed = False
        i = 0
        while True:
            for producer in waits:
                self.gate_stack.append((path + (i,), producer))
            try:
                outs = self._invoke(pname, path + (i,), {**bind, **state}, stack)
            finally:
                for _producer in waits:
                    self.gate_stack.pop()
            condition = outs.get(condition_port)
            if condition is None:
                if not any(d.severity == "error" for d in self.diags.items):
                    self.diags.error(
                        errors.LOOP_COUNT_UNKNOWN,
                        f"{where}: its condition output {condition_port!r} has no value",
                    )
                return {}
            settles = _waits_of(condition)
            for port in carry:
                state[port] = outs.get(port)
                if settles is not None and port in carried_objects:
                    # The holding gate of this invocation (design.md D66): the next one
                    # takes the Object from here, and so does what follows the loop.
                    state[port] = self._hold(
                        path + (i, GATE_OUT, port), path, state[port], settles
                    )
            for port, values in collected.items():
                values.append(outs.get(port))
            literal = (
                condition.value
                if isinstance(condition, _Literal) and settles is None
                else None
            )
            limit_reached = bound is not None and i + 1 >= bound
            if stated is not None and i + 1 < stated[0]:
                if literal is not None and (literal is not True or limit_reached):
                    return mismatch(i, "goes on")
                go_on = True
            elif stated is not None and stated[1]:
                if literal is True and bound is not None and not limit_reached:
                    return mismatch(i, "ends")
                go_on = False
                ended = True
            elif literal is not None:
                if literal is True and bound is None:
                    self.undecided_loops[path] = (i + 1, _source_of(condition), _source_of(limit))
                    self.diags.error(
                        errors.LOOP_COUNT_UNKNOWN,
                        f"{where}: its condition is the literal true, so it runs to "
                        "max_iterations, which is not a literal; the run states the count "
                        "in expansion.loops",
                    )
                    return {}
                go_on = literal is True and not limit_reached
                ended = not go_on
            elif settles is not None and self.assume is not None:
                go_on = False
                assumed = True
            else:
                self.undecided_loops[path] = (i + 1, _source_of(condition), _source_of(limit))
                self.diags.error(
                    errors.LOOP_COUNT_UNKNOWN,
                    f"{where}: whether invocation {i} is followed by another is "
                    + ("an entry input's value, which the run states in expansion.loops"
                       if settles is None else "decided only during the run")
                    + ", and it is not stated",
                )
                return {}
            if not go_on:
                break
            waits = tuple(sorted(settles or ()))
            i += 1
            if i >= _MAX_INVOCATIONS:  # pragma: no cover - a guard, not a limit
                self.diags.error(errors.LOOP_COUNT_UNKNOWN, f"{where}: too many invocations")
                return {}

        last = _waits_of(condition)
        last_waits = last or ()
        self.iterations[path] = i + 1
        self.loops[path] = LoopGate(
            condition=_source_of(condition),
            waits=last_waits,
            count=i + 1,
            ended=ended,
            assumed=assumed,
            limit=_source_of(limit),
        )
        outputs: dict = {}
        for port, mode in modes.items():
            if mode == "carry":
                outputs[port] = state.get(port)
            elif mode == "collect":
                outputs[port] = _Gathered(tuple(collected[port]))
        outputs[_EXHAUSTED] = _NodeValue(path, _EXHAUSTED)
        if last is not None:
            # Decided only during the run (design.md D66): the carried Objects already
            # sit in the last invocation's holding gates; every Pure Data output --
            # carried, collected, and `exhausted` -- leaves through a gate of the loop's
            # own, after the last decision.
            outputs = {
                port: value if port in carried_objects
                else self._pass(path + (GATE_OUT, port), path, value, last_waits)
                for port, value in outputs.items()
            }
        self.structured[path] = outputs
        return outputs

    def _loop_modes(self, path, node, carry: set, target_outputs: dict) -> dict | None:
        """Each target output's mode (v0 19.1, 19.2): `outputs` explicit and complete,
        or else carry outputs as `carry` and every other one dropped. Refused where the
        reading would drop what the document says to keep, with ofplang-validate's code:
        a non-carry Object-bearing output, an entry with no mode or one `do_while`
        does not take, a listing that is not complete, a carry not listed as `carry`,
        and `exhausted` listed (it is the node's own, never listed)."""
        where = f"do_while node {format_node_path(path)!r}"
        objects = {
            port for port, spec in target_outputs.items()
            if _object_bearing(str((spec or {}).get("type", "")), self.domains)
        }
        if objects - carry:
            self.diags.error(
                v0.NONCARRY_OBJECT_OUTPUT_IN_DO_WHILE,
                f"{where}: its target's Object-bearing output(s) {sorted(objects - carry)} "
                "are not carried, which do_while forbids (spec 19)",
            )
            return None
        section = node.get("outputs")
        if not isinstance(section, dict):
            return {port: ("carry" if port in carry else "drop") for port in target_outputs}
        if _EXHAUSTED in section:
            self.diags.error(
                v0.RESERVED_OUTPUT_LISTED,
                f"{where}: {_EXHAUSTED!r} is the node's own output and is never listed",
            )
            return None
        modes = {}
        for port, spec in section.items():
            if isinstance(spec, dict) and "mode" not in spec:
                self.diags.error(
                    v0.MISSING_REQUIRED_KEY,
                    f"{where}: output {port!r} has no mode; a listed output says carry, "
                    "collect or drop (spec 21)",
                )
                return None
            mode = spec.get("mode") if isinstance(spec, dict) else None
            if mode not in ("carry", "collect", "drop") or (
                mode == "carry" and port not in carry
            ):
                self.diags.error(
                    v0.INVALID_OUTPUT_MODE,
                    f"{where}: output {port!r} has no mode do_while takes for it (19.1)",
                )
                return None
            modes[port] = mode
        for port in target_outputs:
            if port not in modes:
                self.diags.error(
                    v0.OUTPUT_NOT_LISTED,
                    f"{where}: its target's output {port!r} is not listed in the outputs "
                    "section, which lists every one (19.1)",
                )
                return None
        for port in carry:
            if modes.get(port) != "carry":
                self.diags.error(
                    v0.CARRY_OUTPUT_NOT_CARRY_MODE,
                    f"{where}: carried output {port!r} is listed as {modes.get(port)!r}; a "
                    "carry is exposed as carry (19.1)",
                )
                return None
        return modes

    def _expand_map(self, path, pname, each, bind, length, stack) -> dict:
        """`map` (§17): invocation `i` gets element `i` of every `each` source and the
        whole of every `bind`; no invocation depends on another, so none is ordered
        after another. Every target output `p` is exposed as the Array of the
        invocations' `p`, in invocation order."""
        out_ports = list((self.procs[pname].get("outputs") or {}).keys())
        collected: dict[str, list] = {p: [] for p in out_ports}
        for i in range(length):
            env = {**bind, **{port: _element(value, i) for port, value in each.items()}}
            outs = self._invoke(pname, path + (i,), env, stack)
            for p in out_ports:
                collected[p].append(outs.get(p))
        return {p: _Gathered(tuple(values)) for p, values in collected.items()}

    def _expand_fold(self, path, node, pname, carry, each, bind, length, stack,
                     waits: tuple[NodePath, ...] = ()) -> dict:
        """`fold` (§18): as `map`, plus the carry -- invocation `i + 1` gets invocation
        `i`'s carry outputs, the first gets the node's `carry` bindings. That data
        dependency is the whole of the ordering between invocations (design.md D57):
        the parts of one invocation that do not read the carry are not held back by
        the previous one. Outputs by mode (§18.1): `carry` is the last invocation's
        value (the initial one if there are none), `collect` the Array of every
        invocation's, `drop` nothing.

        Where the length is a value made during the run (`waits`, design.md D70), every
        carried Object leaves through a holding gate of the fold's own,
        `[F, "@out", port]`: from the last invocation, or -- if there turn out to be
        none -- from where it came in, so what follows takes it from one place either
        way."""
        target_outputs = self.procs[pname].get("outputs") or {}
        modes = self._fold_modes(path, node, set(carry), target_outputs)
        if modes is None:
            return {}
        carried_objects = {
            port for port in carry
            if _object_bearing(str((target_outputs.get(port) or {}).get("type", "")),
                               self.domains)
        } if waits else set()
        state = dict(carry)
        collected: dict[str, list] = {p: [] for p, mode in modes.items() if mode == "collect"}
        for i in range(length):
            env = {**bind, **{port: _element(value, i) for port, value in each.items()}, **state}
            outs = self._invoke(pname, path + (i,), env, stack)
            for port in carry:
                state[port] = outs.get(port)
            for port, values in collected.items():
                values.append(outs.get(port))
        result: dict = {}
        for port, mode in modes.items():
            if mode == "carry":
                result[port] = (
                    self._hold(path + (GATE_OUT, port), path, state.get(port), waits)
                    if port in carried_objects else state.get(port)
                )
            elif mode == "collect":
                result[port] = _Gathered(tuple(collected[port]))
        return result

    def _fold_modes(self, path, node, carry: set, target_outputs: dict) -> dict | None:
        """Each target output's mode (§18.1). An `outputs` section is explicit and
        complete; without one (§18.2) a carry output is `carry`, a Pure Data one is
        dropped, and an Object-bearing one makes the section required -- a document
        without it is not valid v0, and guessing a mode for an Object would plan it to
        go somewhere the document never said.

        The same holds of a section that is there but does not say what an Object does:
        an Object-bearing output left out of it, written without a mode, or dropped
        (§18.1 rules 6, 7, 9). Reading any of those as `drop` would plan the Objects to
        vanish without a word, so each is refused as the invalid document it is."""
        where = f"fold node {format_node_path(path)!r}"
        section = node.get("outputs")
        if isinstance(section, dict):
            modes = {}
            for port, spec in section.items():
                mode = spec.get("mode") if isinstance(spec, dict) else None
                if isinstance(spec, dict) and "mode" not in spec:
                    self.diags.error(
                        v0.MISSING_REQUIRED_KEY,
                        f"{where}: output {port!r} has no mode; a listed output says "
                        "carry, collect or drop (spec 21)",
                    )
                    return None
                if mode not in ("carry", "collect", "drop"):
                    self.diags.error(
                        v0.INVALID_OUTPUT_MODE,
                        f"{where}: output {port!r} has no mode carry, collect or drop (§18.1)",
                    )
                    return None
                modes[port] = mode
            for port, spec in target_outputs.items():
                # The section is fully explicit (§18.1 rule 9): an output left out of
                # it is refused, Pure Data or not -- read as dropped, a reference to it
                # would name nothing.
                if port not in modes:
                    self.diags.error(
                        v0.OUTPUT_NOT_LISTED,
                        f"{where}: its target's output {port!r} is not listed in the "
                        "outputs section, which lists every one (§18.1)",
                    )
                    return None
                object_bearing = _object_bearing(str((spec or {}).get("type", "")), self.domains)
                if object_bearing and modes[port] == "drop":
                    self.diags.error(
                        v0.OBJECT_OUTPUT_BAD_MODE,
                        f"{where}: its target's output {port!r} is Object-bearing, so it "
                        "cannot be dropped; expose it as carry or collect (§18.1)",
                    )
                    return None
            return modes
        modes = {}
        for port, spec in target_outputs.items():
            if port in carry:
                modes[port] = "carry"
            elif _object_bearing(str((spec or {}).get("type", "")), self.domains):
                self.diags.error(
                    v0.NONCARRY_OBJECT_OUTPUT_UNLISTED,
                    f"{where} has no outputs section, but its target's output {port!r} is "
                    "Object-bearing and not carried; v0 requires the section then (§18.2)",
                )
                return None
            else:
                modes[port] = "drop"
        return modes

    def _invoke(self, pname: str, path: NodePath, env: dict, stack: tuple[str, ...]) -> dict:
        """One invocation of a structured node's target at `path`, its inputs already
        resolved (`env`: port -> value). Returns its outputs (port -> value)."""
        kind = self.procs[pname].get("kind")
        if kind == "atomic":
            self._invoke_atomic(path, pname, [(port, "each", v) for port, v in env.items()])
            return {p.name: _Producer(path, p.name) for p in self.atomic[pname].outputs}
        if kind == "composite":
            cproc = self.procs[pname]
            self.expand(cproc, path, env, stack + (pname,))
            self._record_composite(pname, path, env, stack)
            body = _body_nodes(cproc)
            return {
                out: self._resolve(_parse_ref(source), path, env, body, stack + (pname,))
                for out, source in _returns(cproc).items()
            }
        self.diags.error(
            errors.UNSUPPORTED_FEATURE,
            f"{format_node_path(path)!r} invokes process {pname!r} of unsupported kind {kind!r}",
        )
        return {}

    def _traversal_length(
        self, path: NodePath, kind, each: dict
    ) -> tuple[int, tuple[NodePath, ...]] | None:
        """L, the common length of the `each` sources (§17, §18 -- zip-equal), and what
        the traversal waits for before it starts -- nothing, unless L is a value made
        during the run (`_made_length`, design.md D70) or follows one -- or None where
        it cannot be known (reported).

        A source whose length the scheduler can see -- an Array of Objects bound in
        `interface`, a Pure Data entry input whose length `expansion` states, a
        literal, another `map` / `fold`'s output -- decides it, and two such sources
        disagreeing is the error spec §6.2 makes it. A source whose length is a value
        only the run has -- an atomic's output, an entry input with no stated length --
        is planned at that L and recorded for the runner to check (`LengthCheck`); one
        of those alone decides nothing (design.md D57). A stated length is recorded
        for checking too: the runner states the length it counted, so the two agree,
        but a document written by hand is held to the value it is run with (D62)."""
        where = f"{kind} node {format_node_path(path)!r}"
        if any(value is None for value in each.values()) and any(
            d.severity == "error" for d in self.diags.items
        ):
            # A source that resolved to nothing after something upstream was already
            # refused -- a traversal over a map / fold that could not be expanded. Its
            # length is that refusal's consequence, not a second mistake to report.
            return None
        if not each:
            return None  # no each source at all: `guards` reported it (missing_each_source)
        known: dict[str, int] = {}
        for port, value in each.items():
            length = self._length(value)
            if length is not None:
                known[port] = length
                continue
            if isinstance(value, _EntryInput) and self.entry_ports.get(value.name):
                # An Array of Objects at the boundary whose binding gave no length: say
                # what is wrong with the binding rather than that no length is known.
                if value.name not in self.entry_bindings:
                    self.diags.error(
                        errors.INTERFACE_INPUT_MISSING,
                        f"entry input {value.name!r} is an Array of Objects traversed by "
                        f"{where}; its length is the length of its interface.inputs binding, "
                        "a list of spots, and it has none",
                    )
                else:
                    self.diags.error(
                        errors.INTERFACE_SHAPE_MISMATCH,
                        f"entry input {value.name!r} is an Array of Objects traversed by "
                        f"{where}; its interface.inputs binding must be a list of spots, one "
                        "per element, and is not one at this depth",
                    )
                return None
        made = {port: value for port, value in each.items() if isinstance(value, _Producer)}
        if made and len(made) == len(each):
            return self._made_length(path, where, made, known)
        if not known:
            self.diags.error(
                errors.ARRAY_LENGTH_UNKNOWN,
                f"{where}: none of its each sources {sorted(each)} has a length known before "
                "the run (an Array of Objects bound in interface, an entry input whose "
                "length expansion.lengths states, a literal, or a map or fold output)",
            )
            return None
        if len(set(known.values())) > 1:
            self.diags.error(
                errors.EACH_LENGTH_MISMATCH,
                f"{where} traverses each sources of different lengths {known}; they are "
                "zipped and must be equal",
            )
            return None
        length = next(iter(known.values()))
        for port, value in each.items():
            if value is None or (port in known and not self._stated(value)):
                continue
            source = _source_of(value)
            if source is not None:
                self.length_checks.append(LengthCheck(path, port, source, length))
        # Over what a traversal whose length is made during the run gathered: as long as
        # that turns out to be, so it waits for the same (design.md D70).
        inherited = sorted({
            producer for value in each.values() if isinstance(value, _Gathered)
            for producer in value.waits
        })
        return length, tuple(inherited)

    def _made_length(
        self, path: NodePath, where: str, made: dict, known: dict[str, int]
    ) -> tuple[int, tuple[NodePath, ...]] | None:
        """The length of a traversal every `each` source of which is a value made during
        the run (design.md D70): the length `expansion.lengths` states for one of them,
        or one -- assumed -- until the run counts it, if the caller says to assume
        (`assume`, as for a branch's arm). Either way it waits for those values'
        producers. A source zipped with a stated one but not stated itself is checked
        by the run, as a source zipped with a known length always is."""
        stated = {port: known[port] for port in made if port in known}
        if len(set(stated.values())) > 1:
            self.diags.error(
                errors.EACH_LENGTH_MISMATCH,
                f"{where} traverses each sources of different lengths {stated}; they are "
                "zipped and must be equal",
            )
            return None
        if stated:
            length, assumed = next(iter(stated.values())), False
        elif self.assume is not None:
            length, assumed = 1, True
        else:
            self.diags.error(
                errors.ARRAY_LENGTH_UNKNOWN,
                f"{where}: the length of its each sources {sorted(made)} is a value made "
                "during the run, and expansion.lengths does not state it",
            )
            return None
        waits = tuple(sorted({value.path for value in made.values()}))
        sources = tuple(
            source for value in made.values() if (source := _source_of(value)) is not None
        )
        self.length_gates[path] = LengthGate(sources, waits, length, assumed)
        if stated:
            for port, value in made.items():
                source = _source_of(value)
                if port not in stated and source is not None:
                    self.length_checks.append(LengthCheck(path, port, source, length))
        return length, waits

    def _length(self, value) -> int | None:
        """The length of an Array value, where it is known before the run."""
        if isinstance(value, _Gathered):
            return len(value.items)
        if isinstance(value, _Literal):
            return len(value.value) if isinstance(value.value, list) else None
        if isinstance(value, _EntryInput):
            if not self.entry_ports.get(value.name):
                # Pure Data: a value the scheduler is not given (D57), only the lengths
                # `expansion` states of it -- the outermost (D62), or an inner Array's.
                if value.index:
                    return self.inner_lengths.get((value.name, value.index))
                return self.entry_lengths.get(value.name)
            binding = self.entry_bindings.get(value.name)
            for i in value.index:
                binding = binding[i] if isinstance(binding, list) and i < len(binding) else None
            return len(binding) if isinstance(binding, list) else None
        if isinstance(value, _Producer):
            # A value made during the run: known once the run has counted it (D70).
            key = (value.path, value.port, value.index)
            stated = self.made_lengths.get(key)
            if stated is not None:
                self.used_made.add(key)
                return stated[1]
        return None  # an atomic's output: its length is a run-time value

    def _stated(self, value) -> bool:
        """Whether a known length is one `expansion` stated: the only kind the run can
        still contradict, so the only known kind recorded for it to check."""
        if isinstance(value, _Producer):
            return (value.path, value.port, value.index) in self.made_lengths
        if not isinstance(value, _EntryInput) or self.entry_ports.get(value.name):
            return False
        if value.index:
            return (value.name, value.index) in self.inner_lengths
        return value.name in self.entry_lengths

    def _resolve_inputs(
        self, node: dict, prefix: NodePath, inputs_env: dict, siblings: dict, stack: tuple[str, ...]
    ) -> dict:
        """Resolve every input binding of a composite invocation to its producer, so
        the child body's `inputs.*` references can be resolved against it."""
        env: dict = {}
        for section in ("state", "bind"):
            for port, binding in (node.get(section) or {}).items():
                env[port] = self._resolve(_parse_ref(binding), prefix, inputs_env, siblings, stack)
        return env

    def _record_composite(
        self, pname: str, path: NodePath, child_env: dict, stack: tuple[str, ...]
    ) -> None:
        """Record a composite invocation's value-layer boundary (D34): each input port
        -> its `Source` (from `child_env`), and each output port -> its `Source` (its
        `returns` resolved in the composite's own scope)."""
        cproc = self.procs[pname]
        output_sources: dict[str, Source] = {}
        for out_port, source in _returns(cproc).items():
            producer = self._resolve(
                _parse_ref(source), path, child_env, _body_nodes(cproc), stack + (pname,)
            )
            if (resolved := _source_of(producer)) is not None:
                output_sources[out_port] = resolved
        input_sources = {
            port: resolved
            for port, producer in child_env.items()
            if (resolved := _source_of(producer)) is not None
        }
        self.composites[path] = CompositeIO(
            process=pname,
            input_sources=input_sources,
            output_sources=output_sources,
        )

    def _resolve(
        self, ref, prefix: NodePath, inputs_env: dict, siblings: dict, stack: tuple[str, ...]
    ):
        """Resolve a body dataflow reference to the atomic that produces it (a
        `_Producer`), a boundary marker (`_EntryInput` / `_Literal`), the Array a
        `map` / `fold` assembles (`_Gathered`), or None for an unconnected source."""
        if ref is None:
            return None
        kind, left, right = ref
        if kind == "literal":
            # A static literal (`value`): carried to the consuming atomic (like an
            # entry input) so the runner can seed it. `left` holds the literal value.
            return _Literal(left)
        if kind == "input":
            # `inputs.X` -> whatever the enclosing invocation bound to port X.
            return inputs_env.get(left)

        # `Node.Y` -> an output of a direct child of the current body.
        child = siblings.get(left)
        if child is None:
            return None  # dangling reference; a valid v0 workflow has none
        child_kind = child.get("kind")
        if child_kind in ("map", "fold"):
            # Expanded on first reach, in this scope, and read thereafter.
            return self._structured_outputs(child, prefix, inputs_env, siblings, stack).get(right)
        if child_kind == "branch":
            return self._branch_outputs(child, prefix, inputs_env, siblings, stack).get(right)
        if child_kind == "do_while":
            return self._loop_outputs(child, prefix, inputs_env, siblings, stack).get(right)
        if child_kind is not None:
            return None  # a structured node this stage does not expand (reported)
        pname = child.get("process")
        cproc = self.procs.get(pname)
        if cproc is None:
            return None
        if cproc.get("kind") == "atomic":
            return _Producer(prefix + (left,), right)
        if cproc.get("kind") == "composite":
            if pname in stack:
                self.diags.error(
                    errors.RECURSIVE_COMPOSITE,
                    f"composite {pname!r} is recursively defined (via node {left!r})",
                )
                return None
            # Follow the child composite's `returns[Y]` to the real producer, resolved
            # in the child's own scope (its inputs resolved here, body prefixed by Node).
            child_env = self._resolve_inputs(child, prefix, inputs_env, siblings, stack)
            returns = _returns(cproc)
            return self._resolve(
                _parse_ref(returns.get(right)),
                prefix + (left,),
                child_env,
                _body_nodes(cproc),
                stack + (pname,),
            )
        return None  # an unknown child kind cannot be a scheduler source


def _element(value, i: int):
    """Element `i` of an Array value: the `i`-th item of a gathered Array or of a
    literal list, or a reference to element `i` of a producer's / entry input's
    Array. None where there is no such element."""
    if isinstance(value, _Gathered):
        return value.items[i] if i < len(value.items) else None
    if isinstance(value, _Producer | _EntryInput):
        return replace(value, index=(*value.index, i))
    if isinstance(value, _Literal):
        items = value.value
        if isinstance(items, list) and i < len(items):
            return _Literal(items[i])
        return None
    return None


# More invocations of one `do_while` than any workflow writes; a guard against a defect.
_MAX_INVOCATIONS = 100_000


def _read_through(gate: NodePath, value, index: tuple[int, ...] = ()):
    """What reading `value` through a Pure Data gate gives: the gate's output -- shaped
    as `value` is where `value` is an Array assembled element by element, each element
    read as that element of the gate's output. The shape is what a traversal takes its
    length from, and the gate does not change it (design.md D66)."""
    if isinstance(value, _Gathered):
        return _Gathered(
            tuple(_read_through(gate, item, (*index, i)) for i, item in enumerate(value.items))
        )
    return _Producer(gate, GATE_OUT_PORT, index)


def _waits_of(value) -> tuple[NodePath, ...] | None:
    """What a condition read from `value` waits for before it is settled, or None where
    it is settled before the run: a literal or an entry input (design.md D64). An
    activity's output waits for that activity -- and so does a value a region not yet
    decided hands on, its producer being the region's gate, which waits for the
    decision (D66). A node's own value (`exhausted`) is settled during the run with
    nothing of its own to wait for."""
    if isinstance(value, _Producer):
        return (value.path,)
    if isinstance(value, _NodeValue):
        return ()
    return None


def _leaves(value, index: tuple[int, ...] = ()):
    """Every (element index, value) a value is made of: itself at `()`, or -- for a
    gathered Array, recursively -- each element under its index."""
    if value is None:
        return
    if isinstance(value, _Gathered):
        for i, item in enumerate(value.items):
            yield from _leaves(item, (*index, i))
    else:
        yield index, value


def _source_of(producer) -> Source | None:
    """A resolved reference as a `Source`: a producing atomic output or the workflow
    boundary `()` (where entry inputs are seeded) as a reference -- to one element
    where it names one --, a static literal as itself, a gathered Array as the
    sequence of its elements' sources, and an unconnected source (None) as nothing."""
    if isinstance(producer, _Producer):
        return SourceRef(producer.path, producer.port, producer.index)
    if isinstance(producer, _NodeValue):
        return SourceRef(producer.path, producer.port)
    if isinstance(producer, _EntryInput):
        return SourceRef((), producer.name, producer.index)
    if isinstance(producer, _Literal):
        return SourceLiteral(producer.value)
    if isinstance(producer, _Gathered):
        items = [_source_of(item) for item in producer.items]
        if any(item is None for item in items):
            return None  # an element with no source: nothing whole to say
        return SourceSeq(tuple(item for item in items if item is not None))
    return None


def _body_nodes(comp: dict) -> dict[str, dict]:
    """The composite body's nodes keyed by id, in document order (dicts preserve
    insertion order, which fixes a deterministic activity ordering)."""
    body = comp.get("body") or {}
    result: dict[str, dict] = {}
    for node in body.get("nodes") or []:
        if isinstance(node, dict) and "id" in node:
            result[node["id"]] = node
    return result


def _returns(comp: dict) -> dict:
    body = comp.get("body") or {}
    return body.get("returns") or {}


def _parse_ref(binding):
    """Parse a binding / return source entry to a reference tuple, or None for a
    literal `value` or a malformed/absent `from`. A body dataflow reference is
    `inputs.X` (composite input) or `Node.Y` (child output), a single dot (§2.6.1);
    node ids and port names cannot contain a dot, so the first split is exact."""
    if not isinstance(binding, dict):
        return None
    frm = binding.get("from")
    if isinstance(frm, str) and "." in frm:
        left, right = frm.split(".", 1)
        if left == "inputs":
            return ("input", right, None)
        return ("node", left, right)
    # No `from`: a static literal `value` (§11) is a distinct reference so the runner
    # can seed it; anything else is an unconnected / malformed binding (None).
    if "value" in binding:
        return ("literal", binding["value"], None)
    return None
