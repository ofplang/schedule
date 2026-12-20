"""What the workflow reader does with a document that is not shaped as v0 requires.

It assumes valid v0 -- deciding what is valid v0 is `ofplang-validate`'s job -- but it
cannot assume it was *given* valid v0: `--no-validate` says the caller already
validated, and a caller holding a document in memory may not have. So it runs validate
itself and keeps the findings whose code it answers with (`guards.REFUSED`).

Two outcomes are unacceptable and are what these tests pin. Raising, because the
function's contract is to return diagnostics and both CLIs catch only `YAMLError`, so
an exception arrives as a traceback. And reading the document *partially*, because a
workflow with fewer activities than the document describes schedules successfully and
says nothing about what it dropped.

Every refusal here is one validate made, at the position validate gives it, so the two
cannot describe one mistake in two ways (design.md D60 V1, D72). A document may draw
more than one: the shape that was mutated, and then the references that no longer name
anything. Each case below pins the first, which is the cause.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from ofplang.validate import validate

from ofplang.schedule.scheduler.api import ASSUMED_ARM
from ofplang.schedule.scheduler.workflow import parse_workflow

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

VALID = {
    "spec_version": "0.0",
    "types": {"Cup": {"domain": "object"}},
    "processes": {
        "make": {
            "kind": "atomic",
            "outputs": {"o": {"type": "Cup", "phase": "data"}},
            "objects": {"create": ["outputs.o"]},
        },
        "take": {
            "kind": "atomic",
            "inputs": {"i": {"type": "Cup", "phase": "data"}},
            "objects": {"consume": ["inputs.i"]},
        },
        "main": {
            "kind": "composite",
            "inputs": {},
            "outputs": {"out": {"type": "Cup", "phase": "data"}},
            "body": {
                "nodes": [
                    {"id": "M", "process": "make"},
                    {"id": "T", "process": "take", "state": {"i": {"from": "M.o"}}},
                ],
                "returns": {"out": {"from": "M.o"}},
            },
        },
    },
    "entry": "main",
}

# Shapes the reader would otherwise read partially -- it carries on with less than
# the document holds -- or could not read at all. Before validate decided conformance
# here, the second group raised and was translated into one `wrong_type` finding; now
# both groups are answered the same way, with the code and position validate gives.
#
# Each names the position the first diagnostic must point at, and is `wrong_value_kind`
# there unless it names another code.
MALFORMED = {
    "a type definition": ("types.Cup", lambda d: d["types"].__setitem__("Cup", "x")),
    "the types map": ("types", lambda d: d.__setitem__("types", "x")),
    "the entry process": ("processes.main", lambda d: d["processes"].__setitem__("main", "x")),
    "an atomic process": ("processes.make", lambda d: d["processes"].__setitem__("make", "x")),
    "the processes map": ("processes", lambda d: d.__setitem__("processes", "x")),
    "the entry name": ("entry", lambda d: d.__setitem__("entry", ["main"])),
    "a port map": (
        "processes.make.outputs",
        lambda d: d["processes"]["make"].__setitem__("outputs", "x"),
    ),
    "a port declaration": (
        "processes.make.outputs.o",
        lambda d: d["processes"]["make"]["outputs"].__setitem__("o", "x"),
    ),
    "a body": (
        "processes.main.body",
        lambda d: d["processes"]["main"].__setitem__("body", "x"),
    ),
    "a body written as a sequence": (
        "processes.main.body",
        lambda d: d["processes"]["main"].__setitem__("body", []),
    ),
    "a node list": (
        "processes.main.body.nodes",
        lambda d: d["processes"]["main"]["body"].__setitem__("nodes", "x"),
    ),
    "a node list written as a mapping": (
        "processes.main.body.nodes",
        lambda d: d["processes"]["main"]["body"].__setitem__("nodes", {"M": {}}),
    ),
    "a node": (
        "processes.main.body.nodes[0]",
        lambda d: d["processes"]["main"]["body"]["nodes"].__setitem__(0, "x"),
    ),
    "a node id": (
        "processes.main.body.nodes[0].id",
        lambda d: d["processes"]["main"]["body"]["nodes"][0].__setitem__("id", 5),
        "invalid_identifier",
    ),
    "a node kind": (
        "processes.main.body.nodes[0].kind",
        lambda d: d["processes"]["main"]["body"]["nodes"][0].__setitem__("kind", ["m"]),
        "section_not_valid_for_kind",
    ),
    "a binding section": (
        "processes.main.body.nodes[1].state",
        lambda d: d["processes"]["main"]["body"]["nodes"][1].__setitem__("state", "x"),
    ),
    "a binding source": (
        "processes.main.body.nodes[1].state.i",
        lambda d: d["processes"]["main"]["body"]["nodes"][1]["state"].__setitem__("i", "x"),
    ),
    "a return source": (
        "processes.main.body.returns.out",
        lambda d: d["processes"]["main"]["body"]["returns"].__setitem__("out", "x"),
    ),
    "the returns map": (
        "processes.main.body.returns",
        lambda d: d["processes"]["main"]["body"].__setitem__("returns", "x"),
    ),
}


def _mutated(mutate) -> dict:
    doc = copy.deepcopy(VALID)
    mutate(doc)
    return doc


def test_the_valid_document_parses() -> None:
    workflow, diags = parse_workflow(copy.deepcopy(VALID))
    assert workflow is not None and not diags.items
    assert len(workflow.activities) == 2


@pytest.mark.parametrize("what", sorted(MALFORMED))
def test_a_malformed_shape_is_reported_at_its_position(what: str) -> None:
    path, mutate, *code = MALFORMED[what]
    workflow, diags = parse_workflow(_mutated(mutate))
    assert workflow is None, f"{what}: a partially read document must not be scheduled"
    assert diags.items, f"{what}: a malformed document must produce a diagnostic"
    first = diags.items[0]
    assert (first.code, first.path) == (code[0] if code else "wrong_value_kind", path)


@pytest.mark.parametrize("what", sorted(MALFORMED))
def test_it_answers_with_the_code_validate_gives(what: str) -> None:
    _path, mutate, *_ = MALFORMED[what]
    _, diags = parse_workflow(_mutated(mutate))
    by_validate = {d.code for d in validate(_mutated(mutate)).diagnostics}
    assert {d.code for d in diags.items} <= by_validate, (what, by_validate)


@pytest.mark.parametrize("what", sorted(MALFORMED))
def test_no_malformed_shape_raises(what: str) -> None:
    """None of these may raise, and none may pass silently."""
    _path, mutate, *_ = MALFORMED[what]
    workflow, diags = parse_workflow(_mutated(mutate))  # must not raise
    assert diags.items
    assert workflow is None


def test_a_value_yaml_cannot_spell_becomes_a_diagnostic() -> None:
    """The one refusal with no `ofplang-validate` code to answer with.

    A caller holding a document in memory can put a value in it that no v0 document
    could hold. Validate will not judge such a document -- it raises -- and this
    function's contract is to answer with diagnostics, so the refusal keeps this
    package's own code. The offending position survives into the message.
    """
    doc = copy.deepcopy(VALID)
    doc["processes"]["make"]["outputs"]["o"]["type"] = {"Cup"}  # a set
    workflow, diags = parse_workflow(doc)
    assert workflow is None
    assert [d.code for d in diags.items] == ["wrong_type"]
    assert "processes.make.outputs.o" in diags.items[0].message


def test_a_do_while_is_read_now_and_refused_by_what_it_breaks() -> None:
    """Every structured kind is expanded now (design.md D65), so turning a node into a
    `do_while` is no longer a capability finding: this one creates a cup it does not
    carry, which do_while forbids, and is refused with ofplang-validate's code -- not
    with a shape one.

    Note what this one does *not* assert: the reader still returns the workflow it
    built around the refused node. That is safe because the entry point refuses any
    document with an error diagnostic (`api.schedule`).
    """
    doc = copy.deepcopy(VALID)
    node = doc["processes"]["main"]["body"]["nodes"][0]
    node.update({"kind": "do_while", "max_iterations": {"value": 3}})
    _workflow, diags = parse_workflow(doc)
    assert "noncarry_object_output_in_do_while" in {d.code for d in diags.items}


@pytest.mark.parametrize(
    "path", sorted(EXAMPLES.glob("*.workflow.yaml")), ids=lambda p: p.stem
)
def test_the_examples_still_parse_without_a_diagnostic(path: Path) -> None:
    """The guards must reject nothing that was read before.

    Read with the example's own `interface` and `expansion` where it has a document: a
    workflow that traverses an Array at its boundary takes its length from there, and
    without it is rightly refused (`interface_input_missing`, `array_length_unknown`)."""
    document = path.with_name(path.name.replace(".workflow.yaml", ".document.yaml"))
    loaded = (
        (yaml.safe_load(document.read_text(encoding="utf-8")) or {}) if document.is_file() else {}
    )
    workflow, diags = parse_workflow(
        yaml.safe_load(path.read_text(encoding="utf-8")),
        interface=loaded.get("interface"),
        expansion=loaded.get("expansion"),
        assume=ASSUMED_ARM,  # as the scheduler reads it (design.md D64)
    )
    assert workflow is not None
    assert not diags.items
