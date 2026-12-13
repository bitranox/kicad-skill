"""A change list's flag moves: a PWR_FLAG slid along its line, its own wire drawn again, refused off the line.

Also the flag a symbol move or turn carries: R1 standing alone (``_lone``) with a flag on its pin 1, the flag's own
wire drawn by ``power_flag`` or by hand in either point order.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import make_netlist, needs_library
from test_schematic_changes import TOP, chain, drawing

from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT, read_receipt
from kicad_skill.adapters.kicad_files.sheet_changes import SHEET_CHANGES, FlagEntry, encode_sheet_changes
from kicad_skill.domain.schematic.changes import (
    ChangeStatus,
    FlagMove,
    Refusal,
    SymbolMove,
    SymbolTurn,
    apply_changes,
)
from kicad_skill.schematic import Schematic

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.schematic import SymbolLibrary

pytestmark = needs_library

LEAVES, FLAG = (58.42, 50.8), (58.42, 48.26)  # on the wire from R1 to R2, the flag 2.54 mm above


def _flagged(library: SymbolLibrary) -> Schematic:
    design = chain(library)
    assert design.root.power_flag(LEAVES) == FLAG
    assert design.problems() == []
    return design


def flag(dx: float, dy: float, *, at: tuple[float, float] = FLAG) -> FlagMove:
    return FlagMove(TOP, at, dx, dy)


def test_a_flag_slides_along_its_line_with_its_own_wire(library: SymbolLibrary) -> None:
    design = _flagged(library)
    changed = apply_changes(design, [flag(2.54, 0)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    sheet = changed.design.root
    assert sheet.content.flags == [((60.96, 48.26), 0)]
    assert ((60.96, 50.8), (60.96, 48.26)) in sheet.content.wires
    assert (LEAVES, FLAG) not in sheet.content.wires
    assert sheet.drawing().junctions == [(60.96, 50.8)]  # the dot moved with it
    assert changed.design.problems() == []


def test_a_flag_drawn_on_its_line_gets_a_wire_of_its_own(library: SymbolLibrary) -> None:
    design = chain(library)
    design.root.power_flag((60.96, 50.8), stub=0)  # on the middle of the wire, as flags were drawn before
    changed = apply_changes(design, [flag(0, 0, at=(60.96, 50.8))], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED]
    assert changed.design.root.content.flags == [((60.96, 48.26), 0)]
    assert ((60.96, 50.8), (60.96, 48.26)) in changed.design.root.content.wires
    assert changed.design.problems() == []


@pytest.mark.parametrize(
    ("change", "refusal", "detail"),
    [
        (
            flag(0, -2.54),
            Refusal.OFF_LINE_FLAG,
            "the flag's wire leaves its line at (58.42, 50.8), and (58.42, 48.26) is on no wire through it",
        ),
        (
            flag(-2.54, 0),
            Refusal.FLAG_NEAR_BODY,
            "power flag at (55.88, 48.26) stands 2.16 mm from the body of R1; keep 2.54 mm clear, so it does not "
            "read as that part's",
        ),
    ],
    ids=["off-line", "near-body"],
)
def test_a_flag_move_off_its_line_or_onto_a_part_is_refused_and_put_back(
    library: SymbolLibrary, change: FlagMove, refusal: Refusal, detail: str
) -> None:
    design = _flagged(library)
    changed = apply_changes(design, [change], root_file=TOP)
    assert [(o.status, o.refusal, o.detail) for o in changed.outcomes] == [(ChangeStatus.REFUSED, refusal, detail)]
    assert drawing(changed.design) == drawing(design)


def test_a_flag_move_naming_no_flag_is_stale(library: SymbolLibrary) -> None:
    changed = apply_changes(_flagged(library), [flag(2.54, 0, at=LEAVES)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [
        (ChangeStatus.STALE, f"no power flag at (58.42, 50.8) on {TOP}")
    ]


def test_a_flag_move_off_the_grid_is_refused_when_built() -> None:
    with pytest.raises(ValueError, match="grid"):
        flag(0.5, 0)


def test_a_stale_flag_entry_is_named_by_its_point_in_the_warning_and_listed_in_the_receipt(
    library: SymbolLibrary, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / SHEET_CHANGES).write_bytes(encode_sheet_changes([flag(2.54, 0, at=(12.7, 12.7))]))
    with caplog.at_level(logging.WARNING, logger="kicad_skill.adapters.kicad_files.schematic_files"):
        chain(library).write(tmp_path / TOP)
    assert [r.getMessage().split(": ", 1)[1] for r in caplog.records] == [
        f"entry 0 (power flag at (12.7, 12.7) on {TOP}) is stale and skipped: no power flag at (12.7, 12.7) on {TOP}"
    ]
    (stale,) = read_receipt(tmp_path / RECEIPT).stale
    assert stale.entry == FlagEntry.model_validate(
        {"kind": "flag", "sheet": TOP, "from": [12.7, 12.7], "dx": 2.54, "dy": 0}
    )


def test_a_flag_at_the_end_of_a_line_takes_no_part_of_the_line_as_its_own_wire(library: SymbolLibrary) -> None:
    design = chain(library)
    design.root.power_flag((88.9, 50.8), stub=0)  # on the OUT end of the wire from R2: that wire is the line
    changed = apply_changes(design, [flag(-2.54, 0, at=(88.9, 50.8))], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED]
    assert changed.design.root.content.flags == [((86.36, 48.26), 0)]
    assert ((80.01, 50.8), (88.9, 50.8)) in changed.design.root.content.wires  # the line stays whole
    assert changed.design.problems() == []


def test_a_flag_drawn_on_a_bend_gets_a_wire_of_its_own_though_the_line_runs_toward_its_graphic(
    library: SymbolLibrary,
) -> None:
    design = chain(library)
    bend = (60.96, 45.72)
    design.root.wire((60.96, 50.8), bend, (66.04, 45.72))  # up off R1's wire, then right: the wire up meets the bend
    design.root.power_flag(bend, stub=0)  # on the bend, its graphic up, the way the wire from below runs
    before = design.root.content.wires
    changed = apply_changes(design, [flag(0, 0, at=bend)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    content = changed.design.root.content
    assert content.flags == [((60.96, 43.18), 0)]
    assert content.wires == [*before, (bend, (60.96, 43.18))]  # the line kept whole, the flag's wire added


def test_a_wire_under_a_flag_s_graphic_is_not_its_own_wire(library: SymbolLibrary) -> None:
    design = chain(library)
    design.root.wire((60.96, 50.8), (60.96, 45.72))
    design.root.power_flag((60.96, 45.72), rotation=180, stub=0)  # its graphic points down, back over the wire
    changed = apply_changes(design, [flag(0, 0, at=(60.96, 45.72))], root_file=TOP)
    (outcome,) = changed.outcomes
    assert (outcome.status, outcome.refusal) == (ChangeStatus.REFUSED, Refusal.WIRE_OVERLAP)  # a new wire there
    assert changed.design.root.content.flags == [((60.96, 45.72), 180)]  # put back where it stood


R1_AT, PIN_1 = (50.8, 50.8), (50.8, 46.99)  # R1 upright: pin 1 above its origin
ABOVE = (50.8, 44.45)  # one flag wire's length above pin 1


def _lone(library: SymbolLibrary, *, own_wire: str = "power_flag") -> Schematic:
    """R1 at ``R1_AT``, its pin 2 wired to R2, its pin 1 on net VIN with nothing but a PWR_FLAG.

    ``own_wire`` says how the flag's wire is drawn: ``"power_flag"`` by ``power_flag`` itself (from the pin to the
    flag), ``"pin-first"`` and ``"flag-first"`` by hand in that point order, the flag then drawn with ``stub=0``.
    """
    netlist = make_netlist(
        {"R1": ("Device:R", "1k"), "R2": ("Device:R", "1k")},
        {"VIN": {("R1", "1")}, "A": {("R1", "2"), ("R2", "1")}, "B": {("R2", "2")}},
    )
    design = Schematic(netlist, library)
    sheet = design.root
    r1, r2 = sheet.place("R1", R1_AT), sheet.place("R2", (76.2, 50.8))
    sheet.wire(r1["2"], (50.8, 60.96), (63.5, 60.96), (63.5, 44.45), (76.2, 44.45), r2["1"])
    sheet.no_connect(r2["2"])
    if own_wire == "power_flag":
        assert sheet.power_flag(r1["1"]) == ABOVE
    else:
        sheet.wire(*((r1["1"], ABOVE) if own_wire == "pin-first" else (ABOVE, r1["1"])))
        sheet.power_flag(ABOVE, stub=0)
    assert design.problems() == []
    return design


def test_a_part_moved_by_its_flag_s_wire_toward_the_flag_takes_the_flag_and_its_wire_along(
    library: SymbolLibrary,
) -> None:
    """The pin lands where the flag stood: the flag and its wire still go along, never left on the pin."""
    changed = apply_changes(_lone(library), [SymbolMove(TOP, "R1", 1, R1_AT, 0, -2.54)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    content = changed.design.root.content
    assert content.flags == [((50.8, 41.91), 0)]
    assert (ABOVE, (50.8, 41.91)) in content.wires
    assert [f.message for f in changed.design.lint() if f.rule == "label-needs-wire"] == []


@pytest.mark.parametrize("own_wire", ["pin-first", "flag-first"])
def test_a_flag_s_own_wire_drawn_in_either_point_order_is_its_own_for_a_flag_move(
    library: SymbolLibrary, own_wire: str
) -> None:
    changed = apply_changes(_lone(library, own_wire=own_wire), [flag(0, 0, at=ABOVE)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    content = changed.design.root.content
    assert content.flags == [(ABOVE, 0)]  # its wire drawn again where it was, from the pin
    assert [w for w in content.wires if ABOVE in w] == [(PIN_1, ABOVE)]
    assert changed.design.problems() == []


@pytest.mark.parametrize("own_wire", ["pin-first", "flag-first"])
def test_a_flag_s_own_wire_drawn_in_either_point_order_turns_with_its_pin(
    library: SymbolLibrary, own_wire: str
) -> None:
    turned = apply_changes(_lone(library, own_wire=own_wire), [SymbolTurn(TOP, "R1", 1, R1_AT, 90)], root_file=TOP)
    drawn = apply_changes(_lone(library), [SymbolTurn(TOP, "R1", 1, R1_AT, 90)], root_file=TOP)
    assert [(o.status, o.detail) for o in turned.outcomes] == [(ChangeStatus.APPLIED, "")]
    assert turned.design.root.content.flags == drawn.design.root.content.flags
    assert turned.design.problems() == []


def test_a_flag_move_at_a_point_holding_two_flags_is_refused_and_names_them(library: SymbolLibrary) -> None:
    """Two flags drawn on one point (stub=0), turned apart: one entry cannot say which it moves."""
    design = chain(library)
    design.root.power_flag(LEAVES, stub=0)
    design.root.power_flag(LEAVES, rotation=180, stub=0)
    changed = apply_changes(design, [flag(0, 0, at=LEAVES)], root_file=TOP)
    (outcome,) = changed.outcomes
    assert (outcome.status, outcome.refusal) == (ChangeStatus.REFUSED, Refusal.FLAGS_SHARE_POINT)
    assert outcome.detail == (
        "2 power flags stand at (58.42, 50.8), at rotations 0 and 180; a flag entry moves one flag, so draw them "
        "apart first"
    )
    assert drawing(changed.design) == drawing(design)


def test_a_flag_move_that_takes_the_flag_off_the_drawing_area_is_refused(library: SymbolLibrary) -> None:
    """The line runs up to (38.1, 2.54), above the page's border: the flag slid to its top end would stand off it."""
    design = chain(library)
    design.root.wire((38.1, 50.8), (38.1, 2.54))  # up from IN's wire end
    design.root.power_flag((38.1, 30.48), stub=0)  # on the line, inside the drawing area
    changed = apply_changes(design, [flag(0, -27.94, at=(38.1, 30.48))], root_file=TOP)
    (outcome,) = changed.outcomes
    assert (outcome.status, outcome.refusal, outcome.detail) == (
        ChangeStatus.REFUSED,
        Refusal.LEFT_FRAME,
        "it leaves the drawing area",
    )
    assert drawing(changed.design) == drawing(design)


def test_a_flag_move_that_takes_the_flag_out_of_its_frame_is_refused(library: SymbolLibrary) -> None:
    design = chain(library, frame=True)  # the frame (30.48, 40.64)-(91.44, 60.96) around the chain
    bend = (60.96, 43.18)
    design.root.wire((60.96, 50.8), bend, (66.04, 43.18))  # up off the wire from R1 to R2, then right
    design.root.power_flag(bend, stub=0)  # its graphic's top on the frame's edge; a wire of its own takes it past
    changed = apply_changes(design, [flag(0, 0, at=bend)], root_file=TOP)
    (outcome,) = changed.outcomes
    assert (outcome.status, outcome.refusal, outcome.detail) == (
        ChangeStatus.REFUSED,
        Refusal.LEFT_FRAME,
        "it leaves its frame 'Chain'",
    )


def test_a_flag_move_after_a_move_that_carried_the_flag_names_where_the_flag_stands_then(
    library: SymbolLibrary,
) -> None:
    """R1 moved up by 2.54 mm carries the flag on its pin 1 from ABOVE to (50.8, 41.91); the flag entry names that."""
    entries = [SymbolMove(TOP, "R1", 1, R1_AT, 0, -2.54), flag(0, 0, at=(50.8, 41.91))]
    changed = apply_changes(_lone(library), entries, root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")] * 2
    named_by_the_generator = [entries[0], flag(0, 0, at=ABOVE)]
    stale = apply_changes(_lone(library), named_by_the_generator, root_file=TOP).outcomes[1]
    assert (stale.status, stale.detail) == (ChangeStatus.STALE, f"no power flag at (50.8, 44.45) on {TOP}")
