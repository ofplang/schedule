"""What the workflow reader refuses rather than silently leave out (design.md D60 Q2).

The reader assumes valid v0 -- deciding what is valid v0 is `ofplang-validate`'s job
-- but it cannot assume it was *given* valid v0: `--no-validate`, and a caller of the
API, hand it whatever they have. Where its own reading would then drop something
without a word, it stops instead.

It stops by **asking validate**, not by deciding for itself. That is the whole of this
module (design.md D72). It used to hold a second implementation of the rules -- which
outputs a structured node exposes, which sections each node kind takes, what an
`outputs` entry may say -- written against plain dicts beside validate's own against
its position-carrying tree. Two implementations of one rule drift, and when they do it
is always the same way round: the reader refuses what the front door passes, and every
package that holds both has to require the validate that closed the gap. That cost
four releases for validate 0.4.1, which added `output_not_exposed` and the required
`mode` on an output entry -- neither a new rule, both a reader guard validate had not
caught up with.

So the reader has no rules of its own any more. It runs validate and keeps the
findings whose code is in `REFUSED`: the vocabulary it answers with. Two things follow
by construction, and neither can be lost by an edit elsewhere:

- the reader never refuses a document validate accepts, because every refusal it makes
  is a finding validate made;
- the two never describe one mistake in two ways, because there is one description.

`REFUSED` is an allow-list, and deliberately. A code outside it is one the reader does
not answer with, so a document drawing only such findings is read and planned -- the
front door is what stops it. That is the safe direction, and it is why a validate
release that adds a rule needs nothing here: the reader simply does not echo the new
rule until someone decides it should, and until then it is narrower than the front
door rather than wider.

What is *not* here is the capability gate -- `unsupported_feature`, the lengths, the
`interface`, the arms and loops an `expansion` states (design.md D60 V1, class ②).
Whether this implementation can schedule a valid document is not validate's question,
and those refusals stay the reader's own, in `ofplang.schedule.validation.errors`.
"""

from __future__ import annotations

from ofplang.validate import errors as v0

#: The codes the reader answers with: a finding validate makes at a position the
#: reader reads, where reading on would cost the document something.
#:
#: Grouped by what the reader would otherwise lose. Each group names the reading that
#: would go wrong, which is the test for whether a code belongs here at all. The first
#: group is the one exception to "a position the reader reads", and says why.
REFUSED: frozenset[str] = frozenset({
    # A revision whose rules are not the ones being applied. The reader does not read
    # `spec_version` -- it has never held a revision of its own -- but every other code
    # here is a rule *of* a revision, and validate reads a document by the rules of the
    # revision it implements whatever the document declares (validate `shape.py`). So a
    # document from a later revision is not misread in one place that can be named: it
    # is misread throughout, and validate says as much -- "what the document was
    # written to mean is not known here". Reading on costs the document its meaning,
    # which is the largest thing it has to lose.
    #
    # The reader refused an `unsupported_feature` it could not schedule long before it
    # refused this (`ofplang.schedule.validation.errors`), which left it turning away
    # a feature it did not know while planning a *language* it did not know.
    v0.UNSUPPORTED_SPEC_VERSION,

    # A shape the reader would read only partly: a type whose domain it cannot see
    # (so an Object counts as Pure Data and its transport arc disappears), a body or
    # node list it cannot walk (so the workflow comes out with no activities in it),
    # a node without a usable id, a binding or return whose source it cannot read.
    v0.WRONG_VALUE_KIND,
    v0.INVALID_IDENTIFIER,
    v0.MISSING_REQUIRED_KEY,
    # Two nodes of one body under one id: the reader keys nodes by id, so it would
    # plan one activity where the document describes two, and say nothing.
    v0.DUPLICATE_NODE_ID,
    # A node kind the reader has no expansion for: it would skip the node whole.
    v0.UNKNOWN_NODE_KIND,

    # A binding it cannot read, or does not look at.
    v0.BINDING_SOURCE_ARITY,
    v0.MALFORMED_REFERENCE,
    v0.UNKNOWN_REFERENCE,
    v0.OUTPUT_NOT_EXPOSED,
    v0.SECTION_NOT_VALID_FOR_KIND,
    v0.BINDING_PORT_NOT_FOUND,
    v0.LITERAL_ON_OBJECT_PORT,

    # A port with no value to read, or more sources than one value can come from.
    v0.DATA_INDEGREE,
    v0.OBJECT_INPUT_NO_SOURCE,
    v0.OBJECT_INPUT_MULTI_SOURCE,

    # A structured node whose shape the reader could only guess at: no `each` to
    # index the traversal by, or an `outputs` section that does not say what becomes
    # of an output -- where guessing `drop` would plan an Object to vanish.
    v0.MISSING_EACH_SOURCE,
    v0.INVALID_OUTPUT_MODE,
    v0.OUTPUT_NOT_LISTED,
    v0.CARRY_OUTPUT_NOT_CARRY_MODE,
    v0.OBJECT_OUTPUT_BAD_MODE,
    v0.NONCARRY_OBJECT_OUTPUT_UNLISTED,
    v0.NONCARRY_OBJECT_OUTPUT_IN_DO_WHILE,
    v0.RESERVED_OUTPUT_LISTED,

    # A composite boundary that does not correspond: an output with no value behind
    # it, or a value returned to no output (spec 12.3).
    v0.OUTPUT_NOT_RETURNED,
    v0.RETURN_PORT_NOT_FOUND,

    # A body the reader cannot order, or a definition it cannot flatten.
    v0.NODE_DEPENDENCY_CYCLE,
    v0.RECURSIVE_PROCESS_DEPENDENCY,

    # No process to start from. The reader looks for `entry`, or `main`; without one
    # there is nothing to expand and nothing to plan.
    v0.NO_ENTRY_PROCESS,
    v0.UNKNOWN_ENTRY_PROCESS,
})
