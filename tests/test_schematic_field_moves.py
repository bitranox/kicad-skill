"""A change list's text moves: a part's reference or value shifted, refused where the lint would report it."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

import pytest
from kicad_fixtures import make_netlist, needs_library
from test_schematic_changes import R2_AT, TOP, chain, drawing, move

from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT, read_receipt
from kicad_skill.adapters.kicad_files.sheet_changes import SHEET_CHANGES, FieldEntry, encode_sheet_changes
from kicad_skill.domain.schematic.changes import (
    ChangeStatus,
    FieldMove,
    FieldName,
    Refusal,
    apply_changes,
)
from kicad_skill.domain.schematic.sheet import Corner, FieldShifts
from kicad_skill.schematic import Schematic

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.schematic.hierarchy import SchematicBase
    from kicad_skill.domain.schematic.lint import FieldView
    from kicad_skill.schematic import SymbolLibrary

pytestmark = needs_library

VALUE, REFERENCE = FieldName.VALUE, FieldName.REFERENCE


def text(field: FieldName, dx: float, dy: float, *, at: tuple[float, float] = R2_AT, ref: str = "R2") -> FieldMove:
    return FieldMove(TOP, ref, 1, field, at, dx, dy)


def _r2_fields(design: SchematicBase[Any]) -> tuple[FieldView, ...]:
    return next(p.fields for p in design.root.geometry().parts if p.ref == "R2")


def test_a_text_move_shifts_only_that_text_and_changes_no_wire(library: SymbolLibrary) -> None:
    design = chain(library)
    reference, value = _r2_fields(design)
    assert (reference.at, value.at) == ((76.2, 47.879), (76.2, 53.721))  # above and below R2, lying flat
    changed = apply_changes(design, [text(VALUE, 0, 1.27)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    assert [f.at for f in _r2_fields(changed.design)] == [(76.2, 47.879), (76.2, 54.991)]
    assert changed.design.root.content.wires == design.root.content.wires


def test_the_reference_and_the_value_move_apart(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library), [text(REFERENCE, 0, -1.27), text(VALUE, 0, 1.27)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED] * 2
    assert [f.at for f in _r2_fields(changed.design)] == [(76.2, 46.609), (76.2, 54.991)]


def test_a_second_move_of_one_text_adds_to_the_first(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library), [text(VALUE, 0, 1.27), text(VALUE, 0, 1.27)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED] * 2
    assert _r2_fields(changed.design)[1].at == (76.2, 56.261)


def test_a_moved_text_goes_along_when_its_symbol_moves_later(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library), [text(VALUE, 0, 1.27), move("R2", R2_AT, 2, 0)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED] * 2
    assert [f.at for f in _r2_fields(changed.design)] == [(78.74, 47.879), (78.74, 54.991)]


@pytest.mark.parametrize(
    ("change", "refusal", "detail"),
    [
        (text(VALUE, 0, -2.54), Refusal.FIELD_OVERLAP, "R2 '1k' overlaps the body of R2"),
        (text(REFERENCE, -25.4, 2.54), Refusal.FIELD_OVERLAP, "R2 'R2' overlaps the body of R1"),
        (text(VALUE, 0, -6.35), Refusal.FIELD_OVERLAP, "R2 '1k' overlaps R2 'R2'"),
        (text(VALUE, -17.78, -2.54), Refusal.FIELD_OVERLAP, "R2 '1k' overlaps the wire (54.61, 50.8)-(72.39, 50.8)"),
        (
            text(VALUE, 0, 10.16),
            Refusal.FIELD_FAR,
            "R2 text '1k' at (76.2, 63.881) stands 11.11 mm from its body; keep it within 5.08 mm, beside the body",
        ),
    ],
    ids=["own-body", "another-body", "other-text", "wire", "far"],
)
def test_a_text_move_the_lint_would_report_is_refused_and_put_back(
    library: SymbolLibrary, change: FieldMove, refusal: Refusal, detail: str
) -> None:
    design = chain(library)
    changed = apply_changes(design, [change], root_file=TOP)
    assert [(o.status, o.refusal, o.detail) for o in changed.outcomes] == [(ChangeStatus.REFUSED, refusal, detail)]
    assert drawing(changed.design) == drawing(design)
    assert _r2_fields(changed.design) == _r2_fields(design)


def test_a_text_move_nearer_another_body_than_its_own_is_refused_as_far(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library), [text(VALUE, -21.59, 0)], root_file=TOP)
    (outcome,) = changed.outcomes
    assert (outcome.status, outcome.refusal) == (ChangeStatus.REFUSED, Refusal.FIELD_FAR)
    assert "stands nearer the body of R1" in outcome.detail


@pytest.mark.parametrize(
    ("change", "detail"),
    [
        (text(VALUE, 0, 1.27, at=(78.74, 50.8)), "R2 unit 1 sits at (76.2, 50.8), not at (78.74, 50.8)"),
        (text(VALUE, 0, 1.27, ref="R9"), f"R9 unit 1 is not on {TOP}"),
    ],
    ids=["moved-origin", "no-such-part"],
)
def test_a_text_move_naming_what_is_not_there_is_stale(library: SymbolLibrary, change: FieldMove, detail: str) -> None:
    changed = apply_changes(chain(library), [change], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.STALE, detail)]


def test_a_text_move_off_the_grid_or_of_unit_0_is_refused_when_built() -> None:
    with pytest.raises(ValueError, match="grid"):
        text(VALUE, 0.5, 0)
    with pytest.raises(ValueError, match="unit 0 is below 1"):
        FieldMove(TOP, "R2", 0, VALUE, R2_AT, 0, 1.27)


def test_a_stale_text_entry_is_named_by_its_text_in_the_warning_and_listed_in_the_receipt(
    library: SymbolLibrary, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / SHEET_CHANGES).write_bytes(encode_sheet_changes([text(VALUE, 0, 1.27, ref="R9")]))
    with caplog.at_level(logging.WARNING, logger="kicad_skill.adapters.kicad_files.schematic_files"):
        chain(library).write(tmp_path / TOP)
    assert [r.getMessage().split(": ", 1)[1] for r in caplog.records] == [
        f"entry 0 (value text of R9 unit 1 on {TOP}) is stale and skipped: R9 unit 1 is not on {TOP}"
    ]
    (stale,) = read_receipt(tmp_path / RECEIPT).stale
    assert stale.entry == FieldEntry.model_validate(
        {"kind": "field", "sheet": TOP, "ref": "R9", "field": "value", "from": [76.2, 50.8], "dx": 0, "dy": 1.27}
    )


@pytest.mark.parametrize(
    ("change", "status", "detail"),
    [
        (
            text(VALUE, -5.08, -2.54, at=(50.8, 50.8), ref="R1"),
            ChangeStatus.REFUSED,
            "R1 text '10k' at (45.72, 51.181) lies over the line of pin R1.1",
        ),
        (text(VALUE, -6.35, -2.54, at=(50.8, 50.8), ref="R1"), ChangeStatus.APPLIED, ""),  # one step on: past its tip
        (
            text(REFERENCE, -5.08, 2.54, at=(50.8, 50.8), ref="R1"),
            ChangeStatus.REFUSED,
            "R1 text 'R1' at (45.72, 50.419) lies over the line of pin R1.1",
        ),
    ],
    ids=["value-over-the-pin", "value-past-the-pin", "reference-over-the-pin"],
)
def test_a_text_move_onto_a_pin_s_line_is_refused_as_the_drawer_never_puts_one_there(
    library: SymbolLibrary, change: FieldMove, status: ChangeStatus, detail: str
) -> None:
    design = chain(library)
    content = design.root.content
    design.root.content = replace(content, wires=[w for w in content.wires if w[0] != (46.99, 50.8)])  # R1.1 free
    changed = apply_changes(design, [change], root_file=TOP)
    (outcome,) = changed.outcomes
    assert (outcome.status, outcome.detail) == (status, detail)
    assert outcome.refusal is (Refusal.FIELD_OVER_PIN if status is ChangeStatus.REFUSED else None)


def test_a_part_view_names_its_texts_by_field_name(library: SymbolLibrary) -> None:
    (r2,) = [p for p in chain(library).root.geometry().parts if p.ref == "R2"]
    assert (r2.field(REFERENCE).text, r2.field(VALUE).text) == ("R2", "1k")


def test_a_text_named_by_its_string_moves_that_text_in_the_shifts() -> None:
    """A raw ``"reference"`` reaching past the boundary still names the reference, never the value: the comparison
    is by equality, which a ``str`` enum member shares with its value, not by identity."""
    shifts = FieldShifts().plus(cast("FieldName", "reference"), 2.54, 0.0, corner=Corner.RIGHT)
    assert (shifts.reference, shifts.value) == ((2.54, 0.0), (0.0, 0.0))


def test_a_text_named_by_its_string_is_that_text_in_the_part_view(library: SymbolLibrary) -> None:
    (r2,) = [p for p in chain(library).root.geometry().parts if p.ref == "R2"]
    assert r2.field(cast("FieldName", "reference")).text == "R2"


def test_a_text_move_parses_its_field_name_and_refuses_an_unknown_one_when_built() -> None:
    assert FieldMove(TOP, "R2", 1, cast("FieldName", "value"), R2_AT, 0, 1.27).field is VALUE
    with pytest.raises(ValueError, match="'bogus' is not a valid FieldName"):
        FieldMove(TOP, "R2", 1, cast("FieldName", "bogus"), R2_AT, 0, 1.27)


_BUFFER = ("74xGxx:74AHCT1G125", "74AHCT1G125")  # pins on all four sides: its texts stand at the body's corners
_U3_AT, _R1_AT = (50.8, 50.8), (101.6, 101.6)


def _buffer_and_resistor(library: SymbolLibrary) -> Schematic:
    """U3 with its texts at the corners of its body, R1 far off: a later entry can move R1's pins into a corner."""
    design = Schematic(make_netlist({"U3": _BUFFER, "R1": ("Device:R", "10k")}, {}), library)
    design.root.place("U3", _U3_AT, fields="corner")
    design.root.place("R1", _R1_AT)
    return design


def _u3_value(design: SchematicBase[Any]) -> FieldView:
    return next(p for p in design.root.geometry().parts if p.ref == "U3").field(VALUE)


def test_a_moved_corner_text_keeps_the_corner_it_was_moved_at_when_a_pin_line_later_enters_that_corner(
    library: SymbolLibrary,
) -> None:
    """R1's pin line, moved in after the text entry, lies where U3's value stood before it was moved, not where it
    stands now: the moved text stays where the entry put it rather than jumping, shift and all, to the left corner."""
    design = _buffer_and_resistor(library)
    shifted = FieldMove(TOP, "U3", 1, VALUE, _U3_AT, 0, 2.54)
    approved = _u3_value(apply_changes(design, [shifted], root_file=TOP).design)
    changed = apply_changes(design, [shifted, move("R1", _R1_AT, -32, -37)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED] * 2
    assert _u3_value(changed.design) == approved


@pytest.mark.parametrize(
    ("corner", "spot"),
    [
        (Corner.RIGHT, ((55.88, 59.055), "left")),
        (Corner.LEFT, ((43.18, 59.055), "right")),
        (Corner.OUTSIDE, ((63.5, 62.865), "left")),  # field_spots' corner, below the box with the pins
    ],
)
def test_a_moved_text_stands_at_the_corner_it_keeps_even_where_another_is_clear(
    library: SymbolLibrary, corner: Corner, spot: tuple[tuple[float, float], str]
) -> None:
    """U3 alone: both bottom corners are clear, and the drawer alone takes the right one."""
    design = _buffer_and_resistor(library)
    content = design.root.content
    (u3,) = [u for u in content.units if u.part.ref == "U3"]
    kept = replace(u3, shifts=FieldShifts(value_corner=corner))
    design.root.content = replace(content, units=[kept if u is u3 else u for u in content.units])
    value = _u3_value(design)
    assert (value.at, value.justify) == spot


@pytest.mark.parametrize(
    ("shift", "steps", "refusal", "detail"),
    [
        (
            (2.54, 0),
            (-32, -30),
            Refusal.FIELD_OVER_PIN,
            "U3 text '74AHCT1G125' at (58.42, 59.055) lies over the line of pin R1.1",
        ),
        ((0, 2.54), (-32, -30), Refusal.FIELD_OVERLAP, "U3 '74AHCT1G125' overlaps R1 'R1'"),
    ],
    ids=["over-a-pin-line", "under-another-text"],
)
def test_a_later_entry_that_puts_a_pin_line_or_a_text_on_a_moved_text_is_refused(
    library: SymbolLibrary,
    shift: tuple[float, float],
    steps: tuple[int, int],
    refusal: Refusal,
    detail: str,
) -> None:
    """The text entry was judged clean where it put the text; R1's move then lands on that text."""
    design = _buffer_and_resistor(library)
    shifted = FieldMove(TOP, "U3", 1, VALUE, _U3_AT, *shift)
    approved = apply_changes(design, [shifted], root_file=TOP).design
    changed = apply_changes(design, [shifted, move("R1", _R1_AT, *steps)], root_file=TOP)
    outcome = changed.outcomes[1]
    assert (outcome.status, outcome.refusal) == (ChangeStatus.REFUSED, refusal)
    assert outcome.detail == f"it would spoil the moved text of U3 unit 1: {detail}"
    assert drawing(changed.design) == drawing(approved)


def test_a_text_move_after_a_move_of_its_unit_names_where_that_move_put_the_origin(library: SymbolLibrary) -> None:
    """As the brief says: each entry applies to the drawing the entries before it left."""
    moved_origin = (76.2, 53.34)  # R2_AT moved 2.54 mm down
    entries = [move("R2", R2_AT, 0, 2), text(VALUE, 2.54, 0, at=moved_origin)]
    changed = apply_changes(chain(library), entries, root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED] * 2
    assert _r2_fields(changed.design)[1].at == (78.74, 56.261)
    stale = apply_changes(chain(library), [entries[0], text(VALUE, 2.54, 0)], root_file=TOP).outcomes[1]
    assert (stale.status, stale.detail) == (ChangeStatus.STALE, "R2 unit 1 sits at (76.2, 53.34), not at (76.2, 50.8)")
