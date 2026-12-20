"""The one invariant that keeps the reader and `ofplang-validate` from drifting apart.

`test_guards.py` holds the binding and reference guards (`scheduler/guards.py`) to
validate's codes case by case, and `test_workflow_shapes.py` does the same for the
shape pass. Neither covers the third layer -- the `outputs` mode guards inside the
expander (`_fold_modes`, `_loop_modes`, `_exposed_outputs`) -- and that is the layer
where the two have actually drifted: validate 0.4.1 had to add
`output_not_exposed` and the required `mode` on an output entry because the reader
was already refusing documents the front door passed. Every package that holds both
the front door and the reader then had to require the new validate, which is four
releases for a patch (schedule, run, ofp, labcode).

So this module pins the invariant itself rather than another list of cases:

    for any document, {codes the reader gives} ∩ {validate's vocabulary}
                      ⊆ {codes validate gives}

Read it in both directions. A code of the reader's own -- `unsupported_feature`,
`loop_count_unknown`, `branch_arm_unknown` -- is the capability gate (design.md D60
V1, class ②) and is not validate's business, so it is filtered out rather than
compared. What is left is the vocabulary the reader borrows, and there it must never
say more than validate does: the reader refusing what the front door accepts is the
failure this module exists to catch, and the only one that forces a release chain.

The reader saying *less* than validate is fine and expected -- it refuses only where
its own reading would drop something (D60 V1), and the front door catches the rest.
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
# exactly two parts (spec 2.6.1). Three implementations read that sentence:
#
#   validate  `references.py::_parse_ref`  -- `text.split(".")`, exactly two parts
#   reader    `guards.py::check_source`    -- at least one dot, both halves non-empty,
#                                             split on the *first* dot
#   reader    `workflow.py::_parse_ref`    -- any dot at all, split on the first
#
# So they disagree about every form that is not simply right or simply dotless, and
# they disagree in both directions: the reader calls `inputs.t.x` unresolved where
# validate calls it malformed, and calls `inputs.` malformed where validate calls it
# unresolved. Both always refuse, so no document is mis-read and no release is forced
# by this -- but "the two never describe one mistake in two ways" (guards.py's own
# docstring) is not true today, and these are the forms where it fails.
#
# The xfails are strict: whoever makes the reader parse the way validate does will be
# told to delete them.
_DIVERGES = "two reference parsers (guards.py vs references.py) read this form differently"


def _ref_case(ref: str, *, diverges: bool = False):
    marks = [pytest.mark.xfail(strict=True, reason=_DIVERGES)] if diverges else []
    return pytest.param(ref, marks=marks, id=repr(ref))


REFERENCE_FORMS = [
    _ref_case("nodot"),
    _ref_case(""),
    _ref_case("inputs.t "),
    _ref_case("INPUTS.t"),
    _ref_case(".", diverges=True),
    _ref_case(".t", diverges=True),
    _ref_case("inputs.", diverges=True),
    _ref_case("inputs.t.x", diverges=True),
    _ref_case("inputs..t", diverges=True),
    _ref_case("h..r", diverges=True),
    _ref_case("a.b.c.d", diverges=True),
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


@pytest.mark.parametrize("ref", REFERENCE_FORMS)
def test_a_reference_is_refused_with_the_code_validate_gives(ref: str) -> None:
    """Every ill-formed reference, read by both. Both must refuse -- and with the
    same code, which is where the two parsers part company."""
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

IMPORT_BASE = """\
spec_version: "0.5"
processes:
  heat: {kind: atomic, inputs: {}, outputs: {r: {type: Float, phase: data}}}
  main:
    kind: composite
    inputs: {}
    outputs: {r: {type: Float, phase: data}}
    body:
      nodes: [{id: h, process: heat}]
      returns: {r: {from: h.r}}
entry: main
"""


def _with_import(where: str) -> dict:
    """`IMPORT_BASE` with an import directive at one of the three places spec 3 lets
    one sit: the `types` section, the `processes` section, and a body node."""
    doc = yaml.safe_load(IMPORT_BASE)
    if where == "types":
        doc["types"] = {"$import": "./fragment.yaml"}
    elif where == "processes":
        doc["processes"]["$import"] = "./fragment.yaml"
    else:
        doc["processes"]["main"]["body"]["nodes"][0]["$import"] = "./fragment.yaml"
    return doc


@pytest.mark.parametrize(
    "where",
    [
        "processes",
        "node",
        pytest.param(
            "types",
            marks=pytest.mark.xfail(
                strict=True,
                reason="`_check_readable` skips a `$import` key under `processes` but "
                "not under `types`, so it reports the directive as a malformed type "
                "declaration before the capability gate can say 'expand it first'",
            ),
        ),
    ],
)
def test_an_unexpanded_import_is_unsupported_not_malformed(where: str) -> None:
    """A document that still holds `$import` is one the reader was handed too early,
    not a malformed one: validate accepts it (it expands first), and the reader must
    say so with its own capability code rather than with one of validate's.

    This is the last place the two still disagree about a document validate accepts.
    It is out of reach of the corpus net above, because an in-memory document holding
    an import is one validate declines to judge at all."""
    _workflow, diags = parse_workflow(_with_import(where))
    codes = {d.code for d in diags.items}
    assert codes == {"unsupported_feature"}, (
        f"$import under {where}: the reader said {sorted(codes)}; a document that only "
        "needs expanding must not be reported as malformed v0"
    )
