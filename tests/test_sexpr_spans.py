"""Where each list and token of a KiCad file sits in its text, so an edit can replace exactly those characters."""

from __future__ import annotations

import pytest

from kicad_skill.domain.sexpr import SexprError, Span, spans

TEXT = '(kicad_pcb\n\t(footprint "R" (at 1.5 -2 90))\n\t# comment\n\t(net "a b")\n)'


def test_every_list_and_atom_knows_its_place_in_the_text() -> None:
    root = spans(TEXT)
    assert TEXT[root.start : root.end] == TEXT
    footprint = root.items[1]
    assert footprint.head == "footprint"
    at = footprint.items[2]
    assert TEXT[at.start : at.end] == "(at 1.5 -2 90)"
    assert [a.text for a in at.items] == ["at", "1.5", "-2", "90"]
    assert TEXT[at.items[2].start : at.items[2].end] == "-2"


def test_a_quoted_atom_carries_its_value_and_spans_its_quotes() -> None:
    name = spans(TEXT).items[2].items[1]
    assert (name.text, name.quoted, TEXT[name.start : name.end]) == ("a b", True, '"a b"')


def test_an_atom_is_no_list_and_has_no_head() -> None:
    atom = spans(TEXT).items[0]
    assert (atom.is_list, atom.head) == (False, "")
    assert isinstance(atom, Span)


@pytest.mark.parametrize("broken", ["(a (b)", "(a))", ""])
def test_text_that_is_not_one_whole_expression_is_refused(broken: str) -> None:
    with pytest.raises(SexprError):
        spans(broken)
