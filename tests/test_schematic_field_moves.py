"""A change list's text moves: a part's reference or value shifted, refused where the lint would report it."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

import pytest
from kicad_fixtures import needs_library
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
from kicad_skill.domain.schematic.sheet import FieldShifts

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
    shifts = FieldShifts().plus(cast("FieldName", "reference"), 2.54, 0.0)
    assert (shifts.reference, shifts.value) == ((2.54, 0.0), (0.0, 0.0))


def test_a_text_named_by_its_string_is_that_text_in_the_part_view(library: SymbolLibrary) -> None:
    (r2,) = [p for p in chain(library).root.geometry().parts if p.ref == "R2"]
    assert r2.field(cast("FieldName", "reference")).text == "R2"


def test_a_text_move_parses_its_field_name_and_refuses_an_unknown_one_when_built() -> None:
    assert FieldMove(TOP, "R2", 1, cast("FieldName", "value"), R2_AT, 0, 1.27).field is VALUE
    with pytest.raises(ValueError, match="'bogus' is not a valid FieldName"):
        FieldMove(TOP, "R2", 1, cast("FieldName", "bogus"), R2_AT, 0, 1.27)
