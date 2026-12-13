"""Block entries in a change list: a netlist block (or a list of parts) moved or turned as one.

Most designs here are one block ``amp`` (R2 and R3 in SKiDL's group ``/amp1/``) in its frame ``Amp`` on the root
sheet (A4), beside R1 of block ``src``: R1's pin 1 is wired to R2's pin 1 (the wire crossing the block's boundary),
R2's pin 2 to R3's pin 2 with a free text ``MID`` above that wire, and R3's pin 1 up to the label OUT (both the
block's own). Each fixture asserts the drawing matches its netlist first.
"""

from __future__ import annotations

import tracemalloc
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from kicad_fixtures import divider_netlist, make_netlist, needs_library
from test_schematic_hierarchy import draw_design
from test_schematic_turns import R2_AT, lying_chain

from kicad_skill.domain.schematic.changes import (
    BlockChange,
    ChangeStatus,
    LintKey,
    Refusal,
    SymbolMove,
    SymbolTurn,
    apply_changes,
    lint_key,
)
from kicad_skill.domain.schematic.geometry import Orientation
from kicad_skill.domain.schematic.netlist import Netlist
from kicad_skill.domain.schematic.reroute import TURN_MAX_PINS, wire_length
from kicad_skill.schematic import Schematic

if TYPE_CHECKING:
    from kicad_skill.domain.schematic.changes import BlockAngle, ChangeOutcome
    from kicad_skill.domain.schematic.geometry import Point
    from kicad_skill.domain.schematic.hierarchy import SchematicBase
    from kicad_skill.schematic import SymbolLibrary

pytestmark = needs_library

TOP = "top.kicad_sch"
CENTRE = (82.55, 50.8)  # R2 and R3 with their pins span 75.2-89.9 by 46.99-54.61


def amp(
    library: SymbolLibrary, *, outer: bool = False, tee: bool = False, crossed: bool = False, wide: bool = False
) -> Schematic:
    """Block ``amp`` (R2, R3) in its frame beside R1.

    With ``outer`` a frame ``All`` holds every part; with ``tee`` the wire R2-R3 carries a label MID on its middle
    and a stub down from its middle (a tee) to a second label MID; with ``crossed`` a wire of net W (R9's, far
    right) stands inside the frame left of R2's pin 1, where the wire R3-OUT lies once the block turns a quarter;
    with ``wide`` the frame is wide and flat and R9 stands below it, where the frame reaches once it turns a quarter
    (the units do not).
    """
    parts = {"R1": ("Device:R", "1k"), "R2": ("Device:R", "1k"), "R3": ("Device:R", "1k")}
    nets = {"IN": {("R1", "1"), ("R2", "1")}, "GND": {("R1", "2")}, "MID": {("R2", "2"), ("R3", "2")}}
    if crossed or wide:
        parts["R9"] = ("Device:R", "1k")
        nets = {**nets, "GND": {("R1", "2"), ("R9", "2")}, "W": {("R9", "1")}}
    plain = make_netlist(parts, {**nets, "OUT": {("R3", "1")}})
    paths = {"R1": "/src1/", "R2": "/amp1/", "R3": "/amp1/", "R9": "/src1/"}
    grouped = {ref: replace(part, sheetpath=paths[ref]) for ref, part in plain.parts.items()}
    design = Schematic(Netlist(grouped, plain.nets, "SKiDL (3.0.0)"), library)
    sheet = design.root
    r1, r2, r3 = sheet.place("R1", (50.8, 50.8)), sheet.place("R2", (76.2, 50.8)), sheet.place("R3", (88.9, 50.8))
    sheet.wire(r1["1"], (50.8, 44.45), (76.2, 44.45), r2["1"])
    sheet.wire(r1["2"], (50.8, 57.15))
    sheet.power("GND", (50.8, 57.15))
    sheet.wire(r2["2"], (76.2, 57.15), (88.9, 57.15), r3["2"])
    sheet.annotate("MID", (80.01, 55.88))
    sheet.wire(r3["1"], (88.9, 43.18))
    sheet.label("OUT", (88.9, 43.18), rotation=90)
    sheet.frame(*(((63.5, 43.18), (101.6, 58.42)) if wide else ((71.12, 38.1), (93.98, 62.23))), "Amp")
    sheet.annotate("NOTE", (50.8, 76.2))  # outside every frame: it stays
    if outer:
        sheet.frame((40.64, 30.48), (101.6, 68.58), "All")
    if tee:
        sheet.label("MID", (80.01, 57.15))
        sheet.wire((82.55, 57.15), (82.55, 59.69))
        sheet.label("MID", (82.55, 59.69), rotation=270)
    if crossed:
        sheet.wire((77.47, 39.37), (77.47, 46.99))
        sheet.label("W", (77.47, 39.37), rotation=90)
        sheet.label("W", (77.47, 46.99), rotation=270)
    if crossed or wide:
        x, y = (127.0, 76.2) if crossed else (86.36, 69.85)
        r9 = sheet.place("R9", (x, y))
        sheet.wire(r9["1"], (x, y - 10.16))
        sheet.label("W", (x, y - 10.16), rotation=90)
        sheet.power("GND", r9["2"])
    assert design.problems() == []
    return design


def block(dx: float = 0.0, dy: float = 0.0, angle: BlockAngle = 0, *, at: Point = CENTRE) -> BlockChange:
    return BlockChange(TOP, "amp", (), at, dx, dy, angle)


def outcome(design: SchematicBase[Any], *changes: BlockChange | SymbolMove) -> ChangeOutcome:
    (only,) = apply_changes(design, changes, root_file=TOP).outcomes
    return only


def _drawn(design: SchematicBase[Any]) -> dict[str, object]:
    content = design.root.content
    return {
        "units": sorted((u.part.ref, u.at, u.rotation) for u in content.units),
        "wires": sorted(content.wires),
        "tags": sorted((t.name, t.at, t.rotation) for t in content.tags),
        "frames": content.frames,
        "texts": content.texts,
    }


def test_a_block_moves_its_units_own_wires_label_frame_and_text_and_drags_the_wire_to_r1(
    library: SymbolLibrary,
) -> None:
    changed = apply_changes(amp(library), [block(dy=2.54)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    assert _drawn(changed.design) == {
        "units": [("R1", (50.8, 50.8), 0), ("R2", (76.2, 53.34), 0), ("R3", (88.9, 53.34), 0)],
        "wires": sorted(
            [
                ((50.8, 46.99), (50.8, 44.45)),
                ((50.8, 44.45), (76.2, 44.45)),
                ((76.2, 44.45), (76.2, 49.53)),  # dragged: its end on R2's pin 1 went along
                ((50.8, 54.61), (50.8, 57.15)),
                ((76.2, 57.15), (76.2, 59.69)),
                ((76.2, 59.69), (88.9, 59.69)),
                ((88.9, 59.69), (88.9, 57.15)),
                ((88.9, 49.53), (88.9, 45.72)),
            ]
        ),
        "tags": [("GND", (50.8, 57.15), 0), ("OUT", (88.9, 45.72), 90)],
        "frames": [((71.12, 40.64), (93.98, 64.77), "Amp")],
        "texts": [("MID", (80.01, 58.42)), ("NOTE", (50.8, 76.2))],
    }


@pytest.mark.parametrize("change", [block(dy=2.54), block(angle=90)], ids=["move", "turn"])
def test_a_label_and_a_tee_on_the_block_s_own_wire_go_along_and_the_tee_is_not_new(
    library: SymbolLibrary, change: BlockChange
) -> None:
    changed = apply_changes(amp(library, tee=True), [change], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    labels = sorted((t.at, t.rotation) for t in changed.design.root.content.tags if t.name == "MID")
    if change.angle == 0:
        assert labels == [((80.01, 59.69), 0), ((82.55, 62.23), 270)]
    else:
        assert labels == [((88.9, 53.34), 90), ((91.44, 50.8), 0)]


@pytest.mark.parametrize(
    ("change", "flag", "wire"),
    [
        (block(dy=2.54), ((73.66, 49.53), 90), ((76.2, 49.53), (73.66, 49.53))),
        (block(dx=-2.54), ((71.12, 46.99), 90), ((73.66, 46.99), (71.12, 46.99))),  # the pin lands on the flag's point
        (block(angle=90), ((78.74, 59.69), 180), ((78.74, 57.15), (78.74, 59.69))),
    ],
    ids=["move", "move-toward-the-flag", "turn"],
)
def test_a_flag_on_a_wire_of_its_own_off_a_boundary_pin_goes_along_with_the_pin(
    library: SymbolLibrary, change: BlockChange, flag: tuple[Point, int], wire: tuple[Point, Point]
) -> None:
    design = amp(library)
    design.root.power_flag((76.2, 46.99), rotation=90)  # left off R2's pin 1, whose wire runs to R1
    changed = apply_changes(design, [change], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    assert changed.design.root.content.flags == [flag]
    assert wire in changed.design.root.content.wires
    assert changed.design.problems() == []


def test_a_block_named_by_its_parts_moves_as_the_block_named_by_the_netlist(library: SymbolLibrary) -> None:
    design = amp(library)
    by_name = apply_changes(design, [block(dy=2.54)], root_file=TOP).design
    by_parts = apply_changes(design, [BlockChange(TOP, None, ("R2", "R3"), CENTRE, 0.0, 2.54)], root_file=TOP)
    assert [o.status for o in by_parts.outcomes] == [ChangeStatus.APPLIED]
    assert _drawn(by_parts.design) == _drawn(by_name)


def test_a_block_turns_about_its_centre_its_label_turning_with_it_and_its_frame_too(library: SymbolLibrary) -> None:
    changed = apply_changes(amp(library), [block(angle=90)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    drawn = _drawn(changed.design)
    assert drawn["units"] == [("R1", (50.8, 50.8), 0), ("R2", (82.55, 57.15), 90), ("R3", (82.55, 44.45), 90)]
    assert drawn["tags"] == [("GND", (50.8, 57.15), 0), ("OUT", (74.93, 44.45), 180)]  # pointing away from R3
    assert drawn["frames"] == [((69.85, 39.37), (93.98, 62.23), "Amp")]
    assert drawn["texts"] == [("MID", (87.63, 53.34)), ("NOTE", (50.8, 76.2))]
    own = {((86.36, 57.15), (88.9, 57.15)), ((88.9, 57.15), (88.9, 44.45)), ((88.9, 44.45), (86.36, 44.45))}
    assert own <= set(changed.design.root.content.wires)  # the wire R2-R3, turned with them
    assert ((78.74, 44.45), (74.93, 44.45)) in changed.design.root.content.wires  # R3 to OUT


def test_a_block_turn_routes_its_boundary_wire_again_and_refuses_one_too_long(library: SymbolLibrary) -> None:
    """Turned a half, the wire to R1 grows past 1.5 times and the lint stays as it was: OUT still reads vertically."""
    done = outcome(amp(library), block(angle=180))
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_TOO_LONG)
    assert done.detail == (
        "it draws 63.5 mm of wire for 30.48 mm deleted, 2.08 times as long; at 1.5 times or more a turn must lower the "
        "lint (errors, warnings, crossings), which went from (0, 1, 0) to (0, 1, 0)"
    )


def test_a_long_block_turn_that_lowers_the_lint_is_applied(library: SymbolLibrary) -> None:
    """R2 alone, a label OUT standing on its pin 2: turned a half it draws twice the wire, and the lint gets lower.

    The same turn without that label leaves the lint at (0, 0, 0) and is refused, so the lint decides, not the length.
    """
    lowering = lying_chain(library, label_on_pin=True)
    turned = BlockChange(TOP, None, ("R2",), R2_AT, 0.0, 0.0, 180)
    changed = apply_changes(lowering, [turned], root_file=TOP)
    assert [(o.status, o.refusal) for o in changed.outcomes] == [(ChangeStatus.APPLIED, None)]
    assert (lint_key(lowering), lint_key(changed.design)) == (LintKey(0, 3, 0), LintKey(0, 2, 0))
    grown = wire_length(changed.design.root.content.wires) - wire_length(lowering.root.content.wires)
    assert grown == pytest.approx(35.56 - 17.78)  # 35.56 mm drawn for 17.78 mm deleted, as the plain turn says
    plain = outcome(lying_chain(library), turned)
    assert (plain.status, plain.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_TOO_LONG)
    assert plain.detail == (
        "it draws 35.56 mm of wire for 17.78 mm deleted, 2 times as long; at 1.5 times or more a turn must lower the "
        "lint (errors, warnings, crossings), which went from (0, 0, 0) to (0, 0, 0)"
    )


_STEPS_R1, _STEPS_AFTER_R1 = 467, 1824  # measured: R1's turn, then the block's quarter turn on the drawing it left


def test_a_block_turn_takes_its_search_steps_from_the_list_s_one_budget(library: SymbolLibrary) -> None:
    """Listed after R1's turn, the block's turn gets only what R1's left; with one step less it is refused."""
    changes = [SymbolTurn(TOP, "R1", 1, (50.8, 50.8), 90), block(angle=90)]
    steps = _STEPS_R1 + _STEPS_AFTER_R1
    enough = apply_changes(amp(library), changes, root_file=TOP, search_steps=steps).outcomes
    assert [(o.status, o.refusal) for o in enough] == [(ChangeStatus.APPLIED, None)] * 2
    short = apply_changes(amp(library), changes, root_file=TOP, search_steps=steps - 1).outcomes
    assert [(o.status, o.refusal) for o in short] == [
        (ChangeStatus.APPLIED, None),
        (ChangeStatus.REFUSED, Refusal.ROUTE_BUDGET_SPENT),
    ]
    assert short[1].detail == (
        f"the turns of one list may take {steps - 1} route search steps; the entries before this one took "
        f"{_STEPS_R1} and this turn needed more"
    )


def test_a_block_turn_that_lays_its_own_wire_across_another_is_refused(library: SymbolLibrary) -> None:
    done = outcome(amp(library, crossed=True), block(angle=90))
    assert (done.status, done.refusal, done.detail) == (
        ChangeStatus.REFUSED,
        Refusal.TURN_NEW_CROSSING,
        "wire crossings 0 -> 1",
    )


@pytest.mark.parametrize(
    ("dx", "detail"),
    [
        (-25.4, "the bodies of R1 unit 1 and R2 unit 1 overlap"),
        (-20.32, "the bodies of R1 unit 1 and frame 'Amp' overlap"),  # R2 clears R1, the frame does not
    ],
)
def test_a_block_landing_on_another_body_with_a_unit_or_its_frame_is_refused(
    library: SymbolLibrary, dx: float, detail: str
) -> None:
    done = outcome(amp(library), block(dx=dx))
    assert (done.status, done.refusal, done.detail) == (ChangeStatus.REFUSED, Refusal.BODY_OVERLAP, detail)


def test_a_block_leaving_the_drawing_area_or_a_frame_around_more_than_it_is_refused(library: SymbolLibrary) -> None:
    done = outcome(amp(library), block(dx=254.0))
    assert (done.refusal, done.detail) == (Refusal.LEFT_FRAME, "it leaves the drawing area")
    done = outcome(amp(library, outer=True), block(dx=10.16))  # the frame leaves 'All', the units stay inside
    assert (done.refusal, done.detail) == (Refusal.LEFT_FRAME, "it leaves its frame 'All'")


@pytest.mark.parametrize("angle", [90, 270])
def test_a_block_turn_whose_frame_lands_on_another_body_is_refused_before_any_route(
    library: SymbolLibrary, angle: BlockAngle
) -> None:
    done = outcome(amp(library, wide=True), block(angle=angle))
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.BODY_OVERLAP)
    assert done.detail == "the bodies of R9 unit 1 and frame 'Amp' overlap"


def test_a_frame_around_other_parts_too_stays_where_it_is(library: SymbolLibrary) -> None:
    changed = apply_changes(amp(library, outer=True), [block(dx=2.54)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED]
    assert changed.design.root.content.frames == [
        ((73.66, 38.1), (96.52, 62.23), "Amp"),
        ((40.64, 30.48), (101.6, 68.58), "All"),
    ]


def test_a_block_entry_naming_nothing_there_or_centred_elsewhere_is_stale(library: SymbolLibrary) -> None:
    design = amp(library)
    cases = [
        (BlockChange(TOP, "nope", (), CENTRE, 0.0, 0.0), "no unit of block nope is on top.kicad_sch"),
        (BlockChange(TOP, None, ("R2", "R9"), CENTRE, 0.0, 0.0), "R9 has no unit on top.kicad_sch"),
        (block(at=(81.28, 50.8)), "block amp on top.kicad_sch is centred at (82.55, 50.8), not at (81.28, 50.8)"),
        (BlockChange("other.kicad_sch", "amp", (), CENTRE, 0.0, 0.0), "the design has no sheet file other.kicad_sch"),
    ]
    for change, detail in cases:
        assert (outcome(design, change).status, outcome(design, change).detail) == (ChangeStatus.STALE, detail)


def test_a_refused_block_leaves_the_drawing_as_it_was_and_a_later_entry_still_runs(library: SymbolLibrary) -> None:
    design = amp(library)
    changed = apply_changes(design, [block(dx=-25.4), block(dy=2.54)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.REFUSED, ChangeStatus.APPLIED]
    alone = apply_changes(design, [block(dy=2.54)], root_file=TOP).design
    assert _drawn(changed.design) == _drawn(alone)


def test_a_block_wired_to_a_sheet_pin_drags_that_wire_and_leaves_it_on_the_pin(library: SymbolLibrary) -> None:
    """C1 on the root is wired to the divider sheet's OUT pin: that wire crosses the block's boundary."""
    design = Schematic(divider_netlist(), library)
    draw_design(design)
    changed = apply_changes(design, [BlockChange(TOP, None, ("C1",), (127.0, 50.8), 0.0, 2.54)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    wires = changed.design.root.content.wires
    assert ((101.6, 27.94), (127.0, 27.94)) in wires  # still on the sheet pin
    assert ((127.0, 27.94), (127.0, 49.53)) in wires  # down to C1's pin 1, moved with it


def _connectors(library: SymbolLibrary, pins: int) -> Schematic:
    """J1 beside J2 (mirrored), each pin of J1 wired straight to the same pin of J2: ``pins`` boundary wires."""
    nets = {f"N{n}": {("J1", str(n)), ("J2", str(n))} for n in range(1, pins + 1)}
    lib_id = f"Connector_Generic:Conn_01x0{pins}"
    design = Schematic(make_netlist({"J1": (lib_id, "conn"), "J2": (lib_id, "conn")}, nets), library)
    sheet = design.root
    j1 = sheet.place("J1", (101.6, 76.2))
    j2 = sheet.place("J2", (81.28, 76.2), orient=Orientation(mirror=True))
    for n in range(1, pins + 1):
        sheet.wire(j2[str(n)], j1[str(n)])
    assert design.problems() == []
    return design


def test_a_block_turn_with_more_boundary_pins_than_the_cap_is_refused_unsearched(library: SymbolLibrary) -> None:
    done = outcome(_connectors(library, TURN_MAX_PINS + 1), BlockChange(TOP, None, ("J1",), (101.6, 76.2), 0, 0, 90))
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_TOO_MANY_PINS)
    assert done.detail == "block J1 has 7 wired pins on its boundary; a turn takes at most 6"


def test_a_block_turn_with_as_many_boundary_pins_as_the_cap_is_searched(library: SymbolLibrary) -> None:
    done = outcome(_connectors(library, TURN_MAX_PINS), BlockChange(TOP, None, ("J1",), (101.6, 77.47), 0, 0, 90))
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_TOO_LONG)  # routed, then judged
    assert done.detail == (
        "it draws 180.34 mm of wire for 60.96 mm deleted, 2.96 times as long; at 1.5 times or more a turn must lower "
        "the lint (errors, warnings, crossings), which went from (0, 2, 0) to (0, 4, 0)"
    )  # the turned J1 lands nearer J2's texts than J2's body: two field-distance warnings


def _peak(library: SymbolLibrary, count: int) -> int:
    """Peak traced bytes of applying ``count`` block entries (each pair moves the block and back)."""
    design = amp(library)
    there = [block(dy=2.54), block(dy=-2.54, at=(CENTRE[0], CENTRE[1] + 2.54))]
    changes = there * (count // 2)
    apply_changes(design, changes[:2], root_file=TOP)  # warm the caches
    tracemalloc.start()
    try:
        changed = apply_changes(design, changes, root_file=TOP)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED] * count
    return peak


def test_block_entries_hold_one_block_at_a_time_and_one_outcome_per_entry(library: SymbolLibrary) -> None:
    """Each entry's grouping and carried drawing are dropped before the next: 8 entries hold little more than 2."""
    grown = _peak(library, 8) - _peak(library, 2)
    assert grown < 64 * 1024, grown
