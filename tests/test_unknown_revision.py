"""A revision the stack does not implement, read as though it did.

The reader never read `spec_version`: `grep` found the name nowhere in this package,
before D72 and after it. Validate does read it, and says of a later revision that
"what the document was written to mean is not known here" -- then reads the document
by the rules of the revision it implements anyway, because that is the only set of
rules it has. Up to D73 the reader did not echo that finding, so the document was
read by those rules, planned, and nothing was said.

Measured before the fix, on the published 0.21.0 and 0.5.0: a document declaring
`spec_version: "1.0"` -- another generation of the language -- was built with an empty
diagnostics list, while the validate the reader had just asked called it an error.
`EXTENSION_TOLERANT` makes no difference; it softens `unknown_key` and `x-` feature
names and nothing else.

This is the one member of `REFUSED` that is not a finding at a position the reader
reads. It is there because every other member is a rule *of* a revision: a document
from a revision this stack does not implement is not misread at one position, it is
misread at all of them. The asymmetry it removes was the clearest argument for it --
the reader turned away an `unsupported_feature` it could not schedule while planning
a language it did not know.

The version is taken from validate rather than written out, so the test still asks
the question it means to ask when the next revision lands.
"""

from __future__ import annotations

import pytest
import yaml
from ofplang.validate import EXTENSION_TOLERANT, validate
from ofplang.validate.version import SPEC_VERSION

from ofplang.schedule.scheduler.guards import REFUSED
from ofplang.schedule.scheduler.workflow import parse_workflow

WORKFLOW = """
spec_version: "{version}"
processes:
  step:
    kind: atomic
    inputs: {{n: {{type: Int, phase: data}}}}
    outputs: {{m: {{type: Int, phase: data}}}}
  main:
    kind: composite
    inputs: {{n: {{type: Int, phase: data}}}}
    outputs: {{m: {{type: Int, phase: data}}}}
    body:
      nodes:
        - {{id: s, process: step, bind: {{n: {{from: inputs.n}}}}}}
      returns: {{m: {{from: s.m}}}}
entry: main
"""

_MAJOR, _MINOR = (int(part) for part in SPEC_VERSION.split("."))

#: What this stack implements, so the document means what it says.
IMPLEMENTED = SPEC_VERSION
#: A revision after it: v0 rules this reader has never seen.
LATER_MINOR = f"{_MAJOR}.{_MINOR + 1}"
#: A different generation of the language altogether.
ANOTHER_MAJOR = f"{_MAJOR + 1}.0"
#: A revision before it. Still read: v0's revisions are read by the newest rules
#: (spec 2.1), and where an older document breaks one, that is an ordinary finding
#: with a position, not this one.
EARLIER_MINOR = f"{_MAJOR}.{_MINOR - 1}"

UNKNOWN = (LATER_MINOR, ANOTHER_MAJOR)
READ = (IMPLEMENTED, EARLIER_MINOR)


def _doc(version: str) -> dict:
    return yaml.safe_load(WORKFLOW.format(version=version))


@pytest.mark.parametrize("version", UNKNOWN)
def test_a_revision_we_do_not_implement_is_not_planned(version: str) -> None:
    """The hole itself: these were read and scheduled without a word."""
    workflow, diags = parse_workflow(_doc(version))
    assert workflow is None, f"spec_version {version} was scheduled"
    assert [(d.code, d.path) for d in diags.items] == [
        ("unsupported_spec_version", "spec_version")
    ]


@pytest.mark.parametrize("version", UNKNOWN)
def test_the_refusal_is_validates_own(version: str) -> None:
    """Not a rule of the reader's -- it still holds none."""
    assert "unsupported_spec_version" in {d.code for d in validate(_doc(version)).diagnostics}


@pytest.mark.parametrize("version", UNKNOWN)
def test_tolerant_mode_does_not_soften_it(version: str) -> None:
    """The mode the reader asks in. It softens unknown keys, not the revision."""
    found = validate(_doc(version), mode=EXTENSION_TOLERANT).diagnostics
    assert "unsupported_spec_version" in {d.code for d in found}


def test_the_code_is_declared() -> None:
    """Which is why the reader echoes it rather than inventing a refusal."""
    assert "unsupported_spec_version" in REFUSED


@pytest.mark.parametrize("version", READ)
def test_a_revision_we_do_implement_is_still_read(version: str) -> None:
    """The narrowing stops where it should: this is not a version pin."""
    workflow, diags = parse_workflow(_doc(version))
    assert workflow is not None, f"spec_version {version} stopped being readable"
    assert [d.code for d in diags.items] == []
