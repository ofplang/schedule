"""The one invariant that keeps the reader and `ofplang-validate` from drifting apart.

    for any document, {codes the reader gives} ∩ {validate's vocabulary}
                      ⊆ {codes validate gives}

This module was written while the reader still held rules of its own, in three layers
-- a shape pass, the binding and reference guards, and the `outputs` mode guards
inside the expander -- each a second implementation of a rule validate already had.
Two implementations of one rule drift, and the drift is always the same way round:
the reader refuses what the front door passes, and every package holding both has to
require the validate that closed the gap. That cost four releases for validate 0.4.1
(schedule, run, ofp, labcode), which added `output_not_exposed` and the required
`mode` on an output entry -- neither a new rule, both a reader guard validate had not
caught up with.

The reader has no rules of its own now (design.md D72): it runs validate and keeps
the findings whose code is in `guards.REFUSED`, so the invariant holds by
construction. These tests stay because the construction is what they check. An edit
that gives the reader a rule again, or widens one it echoes, fails here rather than
in a user's document a release later.

Read the invariant in both directions. A code of the reader's own --
`unsupported_feature`, `loop_count_unknown`, `branch_arm_unknown` -- is the capability
gate (design.md D60 V1, class ②) and is not validate's business, so it is filtered
out rather than compared. What is left is the vocabulary the reader borrows, and there
it must never say more than validate does.

The reader saying *less* than validate is fine and expected -- it echoes only the
codes in `REFUSED`, and the front door catches the rest.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from ofplang.validate import EXTENSION_TOLERANT, validate
from ofplang.validate.errors import ERROR_CODES

from ofplang.schedule.core.diagnostics import ERROR
from ofplang.schedule.scheduler.workflow import parse_workflow

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

#: Every code validate can give. The reader borrows from this vocabulary where it
#: refuses what it would otherwise drop; anything outside it is the reader's own.
V0_VOCAB = frozenset(ERROR_CODES)


def _codes(doc: dict) -> tuple[set[str], set[str]]:
    """`(what validate says, what the reader says)` about one document, errors only.

    Each gets its own copy: both are handed plain dicts, and neither promises to
    leave what it was given alone."""
    said = {
        d.code
        for d in validate(copy.deepcopy(doc), mode=EXTENSION_TOLERANT).diagnostics
        if d.severity == "error"
    }
    _workflow, diags = parse_workflow(copy.deepcopy(doc))
    read = {d.code for d in diags.items if d.severity == ERROR}
    return said, read


def _assert_reader_says_no_more(doc: dict, what: str) -> tuple[set[str], set[str]]:
    """The invariant, for one document. Returns the two code sets for a caller that
    wants to assert something further about them."""
    said, read = _codes(doc)
    extra = (read & V0_VOCAB) - said
    assert not extra, (
        f"{what}: the reader refuses with {sorted(extra)}, which validate does not "
        f"give this document (validate said {sorted(said)}). A document the front "
        f"door accepts and the reader refuses is the drift this test exists to catch."
    )
    return said, read


# --- The `outputs` mode guards (workflow.py `_fold_modes` / `_loop_modes`) --------
#
# One base per shape the guards read: a Pure Data fold and loop for the mode table
# itself, and an Object-bearing one for the rules that only an Object can break.
# Each case breaks exactly one rule, and names the code both sides must give.

FOLD = """\
spec_version: "0.5"
processes:
  step:
    kind: atomic
    inputs: {acc: {type: Int, phase: data}, x: {type: Int, phase: data}}
    outputs: {acc: {type: Int, phase: data}, note: {type: Int, phase: data}}
  main:
    kind: composite
    inputs: {}
    outputs: {acc: {type: Int, phase: data}}
    body:
      nodes:
        - id: F
          kind: fold
          process: step
          carry: {acc: {value: 0}}
          each: {x: {value: [1, 2]}}
          outputs: {acc: {mode: carry}, note: {mode: drop}}
      returns: {acc: {from: F.acc}}
entry: main
"""

LOOP = """\
spec_version: "0.5"
processes:
  step:
    kind: atomic
    inputs: {acc: {type: Int, phase: data}}
    outputs: {acc: {type: Int, phase: data}, done: {type: Bool, phase: data}}
  main:
    kind: composite
    inputs: {}
    outputs: {acc: {type: Int, phase: data}}
    body:
      nodes:
        - id: L
          kind: do_while
          process: step
          carry: {acc: {value: 0}}
          condition: {output: done}
          max_iterations: {value: 3}
          outputs: {acc: {mode: carry}, done: {mode: drop}}
      returns: {acc: {from: L.acc}}
entry: main
"""

# A fold whose target makes an Object every iteration. The plate is not carried, so
# what the `outputs` section says about it is the whole question (spec 18.1, 18.2).
OBJECT_FOLD = """\
spec_version: "0.5"
types: {Plate: {domain: object}}
processes:
  step:
    kind: atomic
    inputs: {acc: {type: Int, phase: data}, x: {type: Int, phase: data}}
    outputs: {acc: {type: Int, phase: data}, plate: {type: Plate, phase: data}}
    objects: {create: [outputs.plate]}
  main:
    kind: composite
    inputs: {}
    outputs: {acc: {type: Int, phase: data}, plates: {type: "Array<Plate>", phase: data}}
    body:
      nodes:
        - id: F
          kind: fold
          process: step
          carry: {acc: {value: 0}}
          each: {x: {value: [1, 2]}}
          outputs: {acc: {mode: carry}, plate: {mode: collect}}
      returns: {acc: {from: F.acc}, plates: {from: F.plate}}
entry: main
"""

# A do_while that threads an Object through its carry, which is the only way spec 19
# lets one appear at all. The case below adds a second Object the target makes and
# does not carry, which 19 forbids outright -- no mode would make it legal, so the
# rule can only be broken by a document that was whole before.
OBJECT_LOOP = """\
spec_version: "0.5"
types: {Plate: {domain: object}}
processes:
  step:
    kind: atomic
    inputs: {acc: {type: Int, phase: data}, plate: {type: Plate, phase: data}}
    outputs:
      acc: {type: Int, phase: data}
      done: {type: Bool, phase: data}
      plate: {type: Plate, phase: data}
    objects: {map: {outputs.plate: inputs.plate}}
  main:
    kind: composite
    inputs: {plate: {type: Plate, phase: data}}
    outputs: {acc: {type: Int, phase: data}, plate: {type: Plate, phase: data}}
    body:
      nodes:
        - id: L
          kind: do_while
          process: step
          carry: {acc: {value: 0}, plate: {from: inputs.plate}}
          condition: {output: done}
          max_iterations: {value: 3}
          outputs: {acc: {mode: carry}, done: {mode: drop}, plate: {mode: carry}}
      returns: {acc: {from: L.acc}, plate: {from: L.plate}}
entry: main
"""


def _make_a_second_object(doc: dict) -> None:
    """Give the loop's target an Object output it creates and does not carry."""
    doc["processes"]["step"]["outputs"]["extra"] = {"type": "Plate", "phase": "data"}
    doc["processes"]["step"]["objects"]["create"] = ["outputs.extra"]
    _outputs(doc, "L")["extra"] = {"mode": "collect"}


def _outputs(doc: dict, node: str = "F") -> dict:
    """The one body node's `outputs` section, by node id."""
    nodes = doc["processes"]["main"]["body"]["nodes"]
    return next(n for n in nodes if n["id"] == node)["outputs"]


def _node(doc: dict, node: str) -> dict:
    nodes = doc["processes"]["main"]["body"]["nodes"]
    return next(n for n in nodes if n["id"] == node)


# what -> (the code both sides must give, the base document, how to break it)
MODE_CASES = {
    # An entry with no mode at all (spec 21). The gap validate 0.4.1 closed.
    "fold: an output entry with no mode":
        ("missing_required_key", FOLD, lambda d: _outputs(d).__setitem__("note", {})),
    "do_while: an output entry with no mode":
        ("missing_required_key", LOOP, lambda d: _outputs(d, "L").__setitem__("done", {})),
    # A mode the kind does not take (18.1, 19.1).
    "fold: a mode fold does not take":
        ("invalid_output_mode", FOLD,
         lambda d: _outputs(d).__setitem__("note", {"mode": "common"})),
    "do_while: a mode do_while does not take":
        ("invalid_output_mode", LOOP,
         lambda d: _outputs(d, "L").__setitem__("done", {"mode": "common"})),
    # The section is fully explicit: an output left out of it is refused (18.1, 19.1).
    "fold: a target output not listed":
        ("output_not_listed", FOLD, lambda d: _outputs(d).pop("note")),
    "do_while: a target output not listed":
        ("output_not_listed", LOOP, lambda d: _outputs(d, "L").pop("done")),
    # `exhausted` is the node's own output and is never listed (19.3).
    "do_while: the reserved output listed":
        ("reserved_output_listed", LOOP,
         lambda d: _outputs(d, "L").__setitem__("exhausted", {"mode": "collect"})),
    # A carry is exposed as a carry (19.1).
    "do_while: a carry listed as collect":
        ("carry_output_not_carry_mode", LOOP,
         lambda d: _outputs(d, "L").__setitem__("acc", {"mode": "collect"})),
    # An Object-bearing output cannot be dropped (18.1 rules 6, 7, 9).
    "fold: an Object output dropped":
        ("object_output_bad_mode", OBJECT_FOLD,
         lambda d: _outputs(d).__setitem__("plate", {"mode": "drop"})),
    # Without a section a non-carry Object output has no mode to read (18.2).
    "fold: an Object output and no section":
        ("noncarry_object_output_unlisted", OBJECT_FOLD, lambda d: _node(d, "F").pop("outputs")),
    # do_while forbids a non-carry Object output outright (spec 19, requirement 3).
    "do_while: an Object output not carried":
        ("noncarry_object_output_in_do_while", OBJECT_LOOP, _make_a_second_object),
    # A reference to an output the node's own section drops (spec 18-21).
    "fold: a reference to a dropped output":
        ("output_not_exposed", FOLD,
         lambda d: d["processes"]["main"]["body"]["returns"].__setitem__(
             "acc", {"from": "F.note"})),
    "do_while: a reference to a dropped output":
        ("output_not_exposed", LOOP,
         lambda d: d["processes"]["main"]["body"]["returns"].__setitem__(
             "acc", {"from": "L.done"})),
}


def _broken(base: str, mutate) -> dict:
    doc = yaml.safe_load(base)
    mutate(doc)
    return doc


@pytest.mark.parametrize("what", sorted(MODE_CASES))
def test_a_mode_guard_answers_with_validates_code(what: str) -> None:
    """Each `outputs` rule the reader enforces, and validate's verdict on the same
    document. Both must refuse, with the same code, and the reader must say nothing
    from validate's vocabulary that validate does not say."""
    code, base, mutate = MODE_CASES[what]
    doc = _broken(base, mutate)
    said, read = _assert_reader_says_no_more(doc, what)
    assert code in read, (what, "the reader did not refuse", sorted(read))
    assert code in said, (what, "validate did not refuse", sorted(said))


@pytest.mark.parametrize("name", sorted(MODE_CASES))
def test_each_mode_base_is_valid_before_it_is_broken(name: str) -> None:
    """The bases themselves are valid v0, so each case's finding is the mutation's
    and not something the base was carrying all along."""
    _code, base, _mutate = MODE_CASES[name]
    assert validate(yaml.safe_load(base), mode=EXTENSION_TOLERANT).ok, base


# --- The invariant over every document this suite can reach -----------------------


def _example_workflows() -> list[Path]:
    return sorted(EXAMPLES.glob("*.workflow.yaml"))


@pytest.mark.parametrize("path", _example_workflows(), ids=lambda p: p.name)
def test_the_reader_accepts_what_the_front_door_accepts(path: Path) -> None:
    """Every shipped example: the front door validates it, so the reader must not
    refuse it with one of validate's codes.

    This is the direction that costs releases. The reader may still report its own
    capability findings (an example read without its `interface` cannot always be
    expanded), and those are not compared."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert validate(copy.deepcopy(doc), mode=EXTENSION_TOLERANT).ok, f"{path.name} is not valid"
    _assert_reader_says_no_more(doc, path.name)


@pytest.mark.parametrize("what", sorted(MODE_CASES))
def test_the_invariant_holds_for_each_broken_mode_document(what: str) -> None:
    """The same invariant over the broken documents: a document both refuse must
    still not draw a validate code from the reader that validate withholds."""
    _code, base, mutate = MODE_CASES[what]
    _assert_reader_says_no_more(_broken(base, mutate), what)


# --- The net: every workflow this repository carries ------------------------------
#
# Two sources, because the suite keeps its documents in two places. On disk, the
# `examples/` workflows and the yaml fixtures. In the test modules, the YAML written
# inline as string constants -- which is where the structured shapes live (the folds,
# the loops, the branches), and so exactly the material the drift was in. Those are
# harvested with `ast`, reading the files rather than importing them: collection must
# not run another module's test code, and a parse gives the same strings.
#
# An environment document also has a `processes` section, so a workflow is recognised
# by a process that declares `kind: atomic` or `kind: composite` -- the two a v0
# workflow defines, and neither of which an environment writes.
_REPO = Path(__file__).resolve().parents[1]
_CORPUS_ROOTS = ("tests", "examples")
_WORKFLOW_KINDS = {"atomic", "composite"}


def _is_workflow(doc: object) -> bool:
    processes = doc.get("processes") if isinstance(doc, dict) else None
    if not isinstance(processes, dict):
        return False
    return any(
        isinstance(proc, dict) and proc.get("kind") in _WORKFLOW_KINDS
        for proc in processes.values()
    )


def _documents_on_disk() -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    for root in _CORPUS_ROOTS:
        for path in sorted((_REPO / root).rglob("*.yaml")):
            try:
                doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            except yaml.YAMLError:
                continue  # a fixture that is deliberately unparseable
            if _is_workflow(doc):
                out.append((str(path.relative_to(_REPO)).replace("\\", "/"), doc))
    return out


def _documents_inline() -> list[tuple[str, dict]]:
    import ast

    out: list[tuple[str, dict]] = []
    for path in sorted((_REPO / "tests").glob("*.py")):
        if path.name == Path(__file__).name:
            continue  # this module's own documents are already exercised above
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if "processes" not in node.value:
                continue  # cheap filter before paying for a YAML parse
            try:
                doc = yaml.safe_load(node.value)
            except yaml.YAMLError:
                continue
            if _is_workflow(doc):
                out.append((f"{path.name}:{node.lineno}", doc))
    return out


_CORPUS = _documents_on_disk() + _documents_inline()


@pytest.mark.parametrize("label,doc", _CORPUS, ids=[label for label, _ in _CORPUS])
def test_the_reader_refuses_no_document_validate_accepts(label: str, doc: dict) -> None:
    """The net. Nothing in this repository that validate calls valid v0 may be
    refused by the reader with one of validate's own codes.

    This is the shape the 0.4.1 drift had: documents the front door waved through and
    the reader stopped. Had this run, it would have failed in schedule's own CI rather
    than being found after validate, schedule, run, ofp and labcode had all shipped."""
    try:
        verdict = validate(copy.deepcopy(doc), mode=EXTENSION_TOLERANT)
    except ValueError:
        # An in-memory document holding an unexpanded `$import`: validate has no base
        # directory to resolve it against and says so by raising. The front door
        # expands before validating, so this is not a document either side judges.
        pytest.skip("holds an unexpanded $import; the front door expands it first")
    if not verdict.ok:
        pytest.skip("not valid v0: the front door stops it before the reader sees it")
    _assert_reader_says_no_more(doc, label)


# --- The reference grammar: two parsers, and where they disagree -----------------
#
# A body dataflow reference is `inputs.<port>` or `<node>.<output>` -- one dot,
# exactly two parts (spec 2.6.1), and nothing said about what sits on either side.
# `guards.py::check_source` reads it that way because `references.py::_parse_ref`
# does, which is what makes these forms draw one code rather than two.
#
# The forms below are the ones that separate the two readings. Splitting on the
# first dot instead of on every dot makes `inputs.t.x` a reference to a port called
# `t.x`, and so unresolved rather than malformed; requiring both halves to be
# non-empty makes `inputs.` malformed rather than unresolved. The reader used to do
# both, and so described these mistakes differently from the front door.
REFERENCE_FORMS = [
    "nodot",
    "",
    "inputs.t ",
    "INPUTS.t",
    ".",
    ".t",
    "inputs.",
    "inputs.t.x",
    "inputs..t",
    "h..r",
    "a.b.c.d",
]

REFERENCE_BASE = """\
spec_version: "0.5"
processes:
  heat:
    kind: atomic
    inputs: {t: {type: Float, phase: run}}
    outputs: {r: {type: Float, phase: data}}
  main:
    kind: composite
    inputs: {t: {type: Float, phase: run}}
    outputs: {r: {type: Float, phase: data}}
    body:
      nodes:
        - {id: h, process: heat, bind: {t: {from: inputs.t}}}
      returns: {r: {from: h.r}}
entry: main
"""


@pytest.mark.parametrize("ref", REFERENCE_FORMS, ids=repr)
def test_a_reference_is_refused_with_the_code_validate_gives(ref: str) -> None:
    """Every ill-formed reference, read by both. Both must refuse, and with the same
    code: `malformed_reference` where the text is not a reference at all,
    `unknown_reference` where it is one and names nothing."""
    doc = yaml.safe_load(REFERENCE_BASE)
    doc["processes"]["main"]["body"]["nodes"][0]["bind"]["t"] = {"from": ref}
    said, read = _codes(doc)
    assert read & V0_VOCAB, f"{ref!r}: the reader accepted an ill-formed reference"
    assert said, f"{ref!r}: validate accepted an ill-formed reference"
    assert (read & V0_VOCAB) <= said, (
        f"{ref!r}: the reader says {sorted(read & V0_VOCAB)}, validate says "
        f"{sorted(said)} -- one mistake described two ways"
    )


def test_the_reference_base_is_valid() -> None:
    assert validate(yaml.safe_load(REFERENCE_BASE), mode=EXTENSION_TOLERANT).ok


# --- An unexpanded `$import`: refused as unsupported, never as malformed ----------

# Carries a `types` section, a binding and a `returns` entry, so every position an
# import can sit in is there to put one in.
IMPORT_BASE = """\
spec_version: "0.5"
types: {Plate: {domain: object}}
processes:
  heat:
    kind: atomic
    inputs: {t: {type: Float, phase: run}}
    outputs: {r: {type: Float, phase: data}}
  main:
    kind: composite
    inputs: {t: {type: Float, phase: run}}
    outputs: {r: {type: Float, phase: data}}
    body:
      nodes:
        - {id: h, process: heat, bind: {t: {from: inputs.t}}}
      returns: {r: {from: h.r}}
entry: main
"""


# Spec 3.2 puts a directive in *any* mapping, and as an item of any sequence of
# them, so every position the shape guard walks is one it can meet an import in.
# These are those positions, which is why the reader decides the import before it
# reads any shape rather than tolerating a directive at each place in turn.
_IMPORT_POSITIONS = {
    "top level": lambda d: d.__setitem__("$import", "./fragment.yaml"),
    "types": lambda d: d.__setitem__("types", {"$import": "./fragment.yaml"}),
    "processes": lambda d: d["processes"].__setitem__("$import", "./fragment.yaml"),
    "a process": lambda d: d["processes"]["main"].__setitem__("$import", "./fragment.yaml"),
    "a body": lambda d: d["processes"]["main"]["body"].__setitem__(
        "$import", "./fragment.yaml"),
    "a node list item": lambda d: d["processes"]["main"]["body"]["nodes"].append(
        {"$import": "./fragment.yaml"}),
    "a node": lambda d: d["processes"]["main"]["body"]["nodes"][0].__setitem__(
        "$import", "./fragment.yaml"),
    "a binding map": lambda d: d["processes"]["main"]["body"]["nodes"][0]["bind"].__setitem__(
        "$import", "./fragment.yaml"),
    "a returns map": lambda d: d["processes"]["main"]["body"]["returns"].__setitem__(
        "$import", "./fragment.yaml"),
}


@pytest.mark.parametrize("where", sorted(_IMPORT_POSITIONS))
def test_an_unexpanded_import_is_unsupported_not_malformed(where: str) -> None:
    """A document that still holds `$import` is one the reader was handed too early,
    not a malformed one: validate accepts it (it expands first), so the reader must
    answer with its own capability code rather than with one of validate's.

    Out of reach of the corpus net above, because an in-memory document holding an
    import is one validate declines to judge at all -- which is also why the reader
    saying `wrong_value_kind` here went unnoticed."""
    doc = yaml.safe_load(IMPORT_BASE)
    _IMPORT_POSITIONS[where](doc)
    _workflow, diags = parse_workflow(doc)
    codes = {d.code for d in diags.items}
    assert codes == {"unsupported_feature"}, (
        f"$import in {where}: the reader said {sorted(codes)}; a document that only "
        "needs expanding must not be reported as malformed v0"
    )
