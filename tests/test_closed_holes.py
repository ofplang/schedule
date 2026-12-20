"""The four shapes the reader used to read past without a word.

Before design.md D72 the reader held v0's rules itself, and what it held was a
*subset* of validate's: these four were the gaps. Each document below is well formed
YAML and well formed v0 shape, so no shape guard fired, and no reference guard had a
rule for it -- the reader built a workflow and scheduled it. Measured, not assumed:
with ofplang-schedule 0.20.2 and ofplang-validate 0.5.0, `parse_workflow` returned a
workflow and an empty diagnostics list for all four, while `validate` refused all four.

That is the drift D60 V1 was meant to prevent, running the other way round for once:
not the reader refusing what the front door passes, but the reader *accepting* what
the front door refuses. A document that reaches `parse_workflow` without passing the
front door -- `--no-validate`, or a caller holding one in memory -- was read, planned
and run.

The reader now runs validate and echoes the findings whose code is in
`guards.REFUSED` (D72), which closes all four at once. They get a test of their own
because closing them was the point of the change and nothing else names them: the
agreement tests pin the invariant (the reader never says more than validate), and the
invariant holds just as well for a reader that says nothing at all.

`object_input_multi_source` also shows the allow-list doing its work. Validate draws
three findings on that document -- the same mistake seen from three ends -- and only
one is in `REFUSED`, so that is the one the reader answers with. A code the reader has
not declared stays the front door's business.
"""

from __future__ import annotations

import pytest
import yaml
from ofplang.validate import validate

from ofplang.schedule.scheduler.guards import REFUSED
from ofplang.schedule.scheduler.workflow import parse_workflow

DUPLICATE_NODE_ID = """
spec_version: "0.1"
processes:
  step:
    kind: atomic
    inputs: {n: {type: Int, phase: data}}
    outputs: {m: {type: Int, phase: data}}
  main:
    kind: composite
    inputs: {n: {type: Int, phase: data}}
    outputs: {m: {type: Int, phase: data}}
    body:
      nodes:
        - {id: dup, process: step, bind: {n: {from: inputs.n}}}
        - {id: dup, process: step, bind: {n: {value: 1}}}
      returns: {m: {from: dup.m}}
entry: main
"""

UNKNOWN_NODE_KIND = """
spec_version: "0.0"
processes:
  wash:
    kind: atomic
    inputs: {}
    outputs: {}
  main:
    kind: composite
    inputs: {}
    outputs: {}
    body:
      nodes:
        - {id: w, kind: frobnicate, process: wash}
      returns: {}
entry: main
"""

NODE_DEPENDENCY_CYCLE = """
spec_version: "0.1"
processes:
  step:
    kind: atomic
    inputs: {n: {type: Int, phase: data}}
    outputs: {m: {type: Int, phase: data}}
  main:
    kind: composite
    outputs: {m: {type: Int, phase: data}}
    body:
      nodes:
        - {id: a, process: step, bind: {n: {from: b.m}}}
        - {id: b, process: step, bind: {n: {from: a.m}}}
      returns: {m: {from: a.m}}
entry: main
"""

OBJECT_INPUT_MULTI_SOURCE = """
spec_version: "0.0"
types:
  Cup: {domain: object}
processes:
  make:
    kind: atomic
    outputs: {cup: {type: Cup, phase: data}}
    objects: {create: [outputs.cup]}
  wash:
    kind: atomic
    inputs: {cup: {type: Cup, phase: data}}
    objects: {consume: [inputs.cup]}
  main:
    kind: composite
    body:
      nodes:
        - {id: m, process: make}
        - {id: w, process: wash, state: {cup: {from: m.cup}}, bind: {cup: {from: m.cup}}}
      returns: {}
entry: main
"""

# name -> (document, the code the reader answers with, where it points)
CLOSED = {
    "two nodes of one body sharing an id": (
        DUPLICATE_NODE_ID,
        "duplicate_node_id",
        "processes.main.body.nodes[1].id",
    ),
    "a node kind v0 does not define": (
        UNKNOWN_NODE_KIND,
        "unknown_node_kind",
        "processes.main.body.nodes[0].kind",
    ),
    "two nodes waiting on each other": (
        NODE_DEPENDENCY_CYCLE,
        "node_dependency_cycle",
        "processes.main.body.nodes",
    ),
    "an Object input with two sources": (
        OBJECT_INPUT_MULTI_SOURCE,
        "object_input_multi_source",
        "processes.main.body.nodes.w.cup",
    ),
}


def _doc(text: str) -> dict:
    return yaml.safe_load(text)


@pytest.mark.parametrize("what", sorted(CLOSED))
def test_the_reader_refuses_it(what: str) -> None:
    """The hole itself: a workflow must not be built from any of these."""
    text, code, path = CLOSED[what]
    workflow, diags = parse_workflow(_doc(text))
    assert workflow is None, f"{what}: this document was scheduled"
    assert [(d.code, d.path) for d in diags.items] == [(code, path)]


@pytest.mark.parametrize("what", sorted(CLOSED))
def test_the_refusal_is_validates_own(what: str) -> None:
    """Not a rule of the reader's: validate draws the same finding on the document."""
    text, code, _path = CLOSED[what]
    assert code in {d.code for d in validate(_doc(text)).diagnostics}


@pytest.mark.parametrize("what", sorted(CLOSED))
def test_the_code_is_declared(what: str) -> None:
    """Each is in the vocabulary the reader declares, which is why it is echoed."""
    _text, code, _path = CLOSED[what]
    assert code in REFUSED


def test_a_code_the_reader_has_not_declared_is_left_to_the_front_door() -> None:
    """The allow-list is what keeps this narrow.

    Validate reports the Object mistake from three ends. Two of those codes are not in
    `REFUSED`, and the reader stays silent about them rather than inventing a
    translation: refusing the document once, with the code it declared, is enough.
    """
    doc = _doc(OBJECT_INPUT_MULTI_SOURCE)
    by_validate = {d.code for d in validate(doc).diagnostics}
    assert {"object_fanout", "object_via_bind"} <= by_validate
    assert not {"object_fanout", "object_via_bind"} & REFUSED

    _workflow, diags = parse_workflow(doc)
    assert {d.code for d in diags.items} == {"object_input_multi_source"}
