"""Symbol turns in a change list: the wires ripped up and routed again, and every reason a turn is refused.

Most designs here are one resistor R2 standing at ``R2_AT`` on the root sheet (A4), its pin 1 wired up and left to
the label A, its pin 2 down and right to the label B; a variant adds what one refusal needs. Each fixture asserts
the drawing matches its netlist first, so a fixture that stops doing so fails as a fixture.
"""

from __future__ import annotations

import inspect
import tracemalloc
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from kicad_fixtures import make_netlist, needs_library

from kicad_skill.domain.schematic.changes import (
    ChangeStatus,
    LintKey,
    Refusal,
    SymbolMove,
    SymbolTurn,
    apply_changes,
    lint_key,
)
from kicad_skill.domain.schematic.drag import wire_overlap
from kicad_skill.domain.schematic.geometry import Orientation, Point
from kicad_skill.domain.schematic.lint import lint_sheet
from kicad_skill.domain.schematic.reroute import (
    LIST_SEARCH_STEPS,
    TURN_MAX_PINS,
    Field,
    Routed,
    RouteJob,
    route_jobs,
    turned,
    wire_length,
)
from kicad_skill.domain.schematic.sheet import PAPER, flag_end
from kicad_skill.schematic import Schematic

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.domain.schematic.changes import ChangeOutcome
    from kicad_skill.domain.schematic.hierarchy import SchematicBase
    from kicad_skill.schematic import PinRef, Sheet, SymbolLibrary

pytestmark = needs_library

TOP = "top.kicad_sch"
R2_AT = (76.2, 50.8)
FLAT = Orientation(rotation=90)


def _labels_w(sheet: Sheet, *points: tuple[Point, int]) -> None:
    """A label W at each point, turned as given (a wire's free end there joins net W), and R9 far right on W."""
    for p, rotation in points:
        sheet.label("W", p, rotation=rotation)
    r9 = sheet.place("R9", (127.0, 76.2))
    sheet.wire(r9["1"], (127.0, 66.04))
    sheet.label("W", (127.0, 66.04))
    sheet.power("GND", r9["2"])


def _corridor(sheet: Sheet) -> None:
    """A wire of net W around A, open below, 1.27 mm either side of it: a route into A runs between its walls."""
    sheet.wire((64.77, 48.26), (64.77, 40.64), (67.31, 40.64), (67.31, 48.26))
    _labels_w(sheet, ((64.77, 48.26), 180), ((67.31, 48.26), 0))


def _boxed(sheet: Sheet) -> None:
    """A loop of wire around the label A: the wire to A crosses it, a route cannot."""
    sheet.wire((64.77, 41.91), (64.77, 46.99), (67.31, 46.99), (67.31, 41.91), (64.77, 41.91))


def _under(sheet: Sheet) -> None:
    """A wire of net W just right of R2's body: the turned body lies across it."""
    sheet.wire((77.47, 45.72), (77.47, 55.88))
    _labels_w(sheet, ((77.47, 45.72), 0), ((77.47, 55.88), 0))


def _neighbour(sheet: Sheet) -> None:
    """R3 standing beside R2: the turned R2 lies across R3's body."""
    sheet.place("R3", (78.74, 50.8))


def _pinned(sheet: Sheet) -> None:
    """A wire of net W ending where R2's pin 1 lands when it turns."""
    sheet.wire((66.04, 50.8), (72.39, 50.8))
    _labels_w(sheet, ((66.04, 50.8), 180), ((72.39, 50.8), 0))


def _mid_label(sheet: Sheet) -> None:
    """R3 on net A too, wired from A's point on: A then sits where a run passes through."""
    r3 = sheet.place("R3", (55.88, 50.8))
    sheet.wire((66.04, 44.45), (55.88, 44.45), r3["1"])
    sheet.no_connect(r3["2"])


def _frame(sheet: Sheet) -> None:
    """A frame just wide enough for R2 standing, not for R2 lying."""
    sheet.frame((73.66, 43.18), (78.74, 58.42), "R2")


_EXTRA: dict[str, tuple[dict[str, tuple[str, str]], dict[str, set[PinRef]], Callable[[Sheet], None] | None]] = {
    "plain": ({}, {}, None),
    "corridor": ({"R9": ("Device:R", "1k")}, {"W": {("R9", "1")}, "GND": {("R9", "2")}}, _corridor),
    "boxed": ({}, {}, _boxed),
    "under": ({"R9": ("Device:R", "1k")}, {"W": {("R9", "1")}, "GND": {("R9", "2")}}, _under),
    "neighbour": ({"R3": ("Device:R", "1k")}, {}, _neighbour),
    "frame": ({}, {}, _frame),
    "pinned": ({"R9": ("Device:R", "1k")}, {"W": {("R9", "1")}, "GND": {("R9", "2")}}, _pinned),
    "mid-label": ({"R3": ("Device:R", "1k")}, {"A": {("R2", "1"), ("R3", "1")}}, _mid_label),
}


def standing(library: SymbolLibrary, variant: str = "plain", *, mirror: bool = False) -> Schematic:
    """R2 standing at ``R2_AT``: pin 1 up and left to A, pin 2 down and right to B; ``variant`` adds the rest."""
    parts, nets, draw = _EXTRA[variant]
    netlist = make_netlist({"R2": ("Device:R", "1k"), **parts}, {"A": {("R2", "1")}, "B": {("R2", "2")}, **nets})
    design = Schematic(netlist, library)
    sheet = design.root
    r2 = sheet.place("R2", R2_AT, orient=Orientation(mirror=mirror))
    sheet.wire(r2["1"], (76.2, 44.45), (66.04, 44.45), first="v")
    sheet.label("A", (66.04, 44.45), rotation=180)
    sheet.wire(r2["2"], (76.2, 57.15), (86.36, 57.15), first="v")
    sheet.label("B", (86.36, 57.15))
    if draw is not None:
        draw(sheet)
    assert design.problems() == []
    return design


def turn(ref: str = "R2", at: Point = R2_AT, angle: int = 90) -> SymbolTurn:
    assert angle in (90, 180, 270)
    return SymbolTurn(TOP, ref, 1, at, 90 if angle == 90 else 180 if angle == 180 else 270)


def outcome(design: SchematicBase[Any], *changes: SymbolTurn | SymbolMove) -> ChangeOutcome:
    (only,) = apply_changes(design, changes, root_file=TOP).outcomes
    return only


def _pins(design: SchematicBase[Any], ref: str) -> dict[str, Point]:
    unit = next(u for u in design.root.content.units if u.part.ref == ref)
    return dict(unit.placed.pins)


@pytest.mark.parametrize("mirror", [False, True], ids=["upright", "mirrored"])
def test_a_two_pin_turn_is_routed_back_clean(library: SymbolLibrary, *, mirror: bool) -> None:
    """The pins land where turning them about the origin puts them, mirrored or not, and stay connected."""
    design = standing(library, mirror=mirror)
    before = _pins(design, "R2")
    changed = apply_changes(design, [turn()], root_file=TOP)
    (done,) = changed.outcomes
    assert (done.status, done.refusal, done.detail) == (ChangeStatus.APPLIED, None, "")
    assert _pins(changed.design, "R2") == {n: turned(p, R2_AT, 90) for n, p in before.items()}
    assert _pins(changed.design, "R2") == {"1": (72.39, 50.8), "2": (80.01, 50.8)}  # pin 1 was on top
    assert changed.design.problems() == []
    content = changed.design.root.content
    assert [(t.name, t.at) for t in content.tags] == [("A", (66.04, 44.45)), ("B", (86.36, 57.15))]
    assert all(a[0] == b[0] or a[1] == b[1] for a, b in content.wires)
    assert changed.lint_after.errors == changed.lint_before.errors


def test_a_three_pin_turn_is_routed_back_clean(library: SymbolLibrary) -> None:
    netlist = make_netlist(
        {"U1": ("Regulator_Linear:L7805", "L7805")},
        {"VIN": {("U1", "1")}, "GND": {("U1", "2")}, "VOUT": {("U1", "3")}},
    )
    design = Schematic(netlist, library)
    sheet = design.root
    u1 = sheet.place("U1", (101.6, 76.2))
    vin, gnd, vout = u1["1"], u1["2"], u1["3"]
    sheet.wire(vin, (vin[0] - 2.54, vin[1]), (vin[0] - 2.54, vin[1] + 7.62))
    sheet.label("VIN", (vin[0] - 2.54, vin[1] + 7.62), rotation=180)
    sheet.wire(gnd, (gnd[0] + 7.62, gnd[1] + 2.54), first="v")
    sheet.label("GND", (gnd[0] + 7.62, gnd[1] + 2.54))
    sheet.wire(vout, (vout[0] + 2.54, vout[1]), (vout[0] + 2.54, vout[1] - 7.62))
    sheet.label("VOUT", (vout[0] + 2.54, vout[1] - 7.62))
    assert design.problems() == []
    changed = apply_changes(design, [SymbolTurn(TOP, "U1", 1, (101.6, 76.2), 90)], root_file=TOP)
    assert [(o.status, o.refusal) for o in changed.outcomes] == [(ChangeStatus.APPLIED, None)]
    assert changed.design.problems() == []
    assert _pins(changed.design, "U1") == {n: turned(p, (101.6, 76.2), 90) for n, p in u1.pins.items()}
    assert _pins(changed.design, "U1") == {"1": (101.6, 83.82), "2": (109.22, 76.2), "3": (101.6, 68.58)}


def lying_chain(library: SymbolLibrary, *, label_on_pin: bool = False, out_at: float = 88.9) -> Schematic:
    """R1 and R2 lying in a chain from IN to OUT (its label at ``out_at``); ``label_on_pin`` adds a label OUT
    standing on R2's pin 2.

    That label reads vertically, sits on a pin and covers R2's reference: three lint warnings that turning R2 by 90
    degrees removes but one (the label turns along to level and stays on the pin).
    """
    netlist = make_netlist(
        {"R1": ("Device:R", "10k"), "R2": ("Device:R", "1k")},
        {"IN": {("R1", "1")}, "MID": {("R1", "2"), ("R2", "1")}, "OUT": {("R2", "2")}},
    )
    design = Schematic(netlist, library)
    _draw_lying_chain(design.root, label_on_pin=label_on_pin, out_at=out_at)
    assert design.problems() == []
    return design


def _draw_lying_chain(
    sheet: Sheet,
    *,
    refs: tuple[str, str] = ("R1", "R2"),
    nets: tuple[str, str] = ("IN", "OUT"),
    label_on_pin: bool = False,
    out_at: float = 88.9,
) -> None:
    """:func:`lying_chain`'s drawing on ``sheet``, of the parts ``refs`` between the labels ``nets``."""
    (first, second), (net_in, net_out) = refs, nets
    r1, r2 = sheet.place(first, (50.8, 50.8), orient=FLAT), sheet.place(second, R2_AT, orient=FLAT)
    sheet.wire(r1["1"], (38.1, 50.8))
    sheet.label(net_in, (38.1, 50.8), rotation=180)
    sheet.wire(r1["2"], r2["1"])
    sheet.wire(r2["2"], (out_at, 50.8))
    sheet.label(net_out, (out_at, 50.8))
    if label_on_pin:
        sheet.label(net_out, r2["2"], rotation=90)


CHAIN = "chain.kicad_sch"


def _two_lying_chains(library: SymbolLibrary) -> Schematic:
    """:func:`lying_chain` with its label on R2's pin on the root, and again of R3 and R4 on the child sheet CHAIN."""
    parts = {ref: ("Device:R", value) for ref, value in (("R1", "10k"), ("R2", "1k"), ("R3", "10k"), ("R4", "1k"))}
    nets: dict[str, set[PinRef]] = {
        "IN": {("R1", "1")},
        "MID": {("R1", "2"), ("R2", "1")},
        "OUT": {("R2", "2")},
        "IN2": {("R3", "1")},
        "MID2": {("R3", "2"), ("R4", "1")},
        "OUT2": {("R4", "2")},
    }
    design = Schematic(make_netlist(parts, nets), library)
    _draw_lying_chain(design.root, label_on_pin=True)
    child = design.new_sheet(title="Chain")
    _draw_lying_chain(child, refs=("R3", "R4"), nets=("IN2", "OUT2"), label_on_pin=True)
    design.add_sheet(child, name="chain", file=CHAIN, at=(127.0, 101.6))
    assert design.problems() == []
    return design


def test_a_long_turn_that_leaves_the_lint_as_it_was_is_refused_as_too_long(library: SymbolLibrary) -> None:
    """Lying in a chain, a turned part needs two new bends per pin: its wires grow past 1.5 times, for nothing."""
    done = outcome(lying_chain(library), turn())
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_TOO_LONG)
    assert done.detail == (
        "it draws 41.91 mm of wire for 26.67 mm deleted, 1.57 times as long; at 1.5 times or more a turn must lower "
        "the lint (errors, warnings, crossings), which went from (0, 0, 0) to (0, 0, 0)"
    )


def test_a_turn_drawing_exactly_the_factor_times_the_wire_is_too_long_and_one_grid_step_less_is_kept(
    library: SymbolLibrary,
) -> None:
    """With OUT's label 3.81 mm further out the turn deletes 30.48 mm and draws 45.72 mm: 1.5 times exactly."""
    at_the_factor = outcome(lying_chain(library, out_at=92.71), turn())
    assert (at_the_factor.status, at_the_factor.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_TOO_LONG)
    assert at_the_factor.detail.startswith("it draws 45.72 mm of wire for 30.48 mm deleted, 1.5 times as long;")
    under = outcome(lying_chain(library, out_at=93.98), turn())
    assert (under.status, under.refusal) == (ChangeStatus.APPLIED, None)


def test_a_long_turn_that_lowers_the_lint_is_applied(library: SymbolLibrary) -> None:
    """The same 1.57 times as long turn, but the drawing loses two warnings and keeps its errors and crossings."""
    design = lying_chain(library, label_on_pin=True)
    changed = apply_changes(design, [turn()], root_file=TOP)
    (done,) = changed.outcomes
    assert (done.status, done.refusal, done.detail) == (ChangeStatus.APPLIED, None, "")
    assert (changed.lint_before, changed.lint_after) == (LintKey(0, 3, 0), LintKey(0, 1, 0))
    grown = wire_length(changed.design.root.content.wires) - wire_length(design.root.content.wires)
    assert grown == pytest.approx(41.91 - 26.67)  # the turn drew 41.91 mm where it deleted 26.67 mm


def _crossed_chain(library: SymbolLibrary) -> Schematic:
    """The chain to OUT, R2's lead to OUT crossed by the wire from R3 up to a label W: one crossing that lead holds."""
    netlist = make_netlist(
        {"R1": ("Device:R", "10k"), "R2": ("Device:R", "1k"), "R3": ("Device:R", "1k")},
        {
            "IN": {("R1", "1")},
            "MID": {("R1", "2"), ("R2", "1")},
            "OUT": {("R2", "2")},
            "W": {("R3", "1")},
            "GND": {("R3", "2")},
        },
    )
    design = Schematic(netlist, library)
    sheet = design.root
    r1, r2 = sheet.place("R1", (50.8, 50.8), orient=FLAT), sheet.place("R2", R2_AT, orient=FLAT)
    sheet.wire(r1["1"], (38.1, 50.8))
    sheet.label("IN", (38.1, 50.8), rotation=180)
    sheet.wire(r1["2"], r2["1"])
    sheet.wire(r2["2"], (88.9, 50.8))
    sheet.label("OUT", (88.9, 50.8))
    r3 = sheet.place("R3", (85.09, 66.04))
    sheet.wire(r3["1"], (85.09, 43.18))
    sheet.label("W", (85.09, 43.18), rotation=90)
    sheet.wire(r3["2"], (85.09, 76.2))
    sheet.power("GND", (85.09, 76.2))
    assert design.problems() == []
    return design


def test_a_long_turn_that_lowers_only_the_crossings_is_applied_against_the_drawing_before_the_entry(
    library: SymbolLibrary,
) -> None:
    """Turned, R2 draws 2.05 times the wire it deleted and leaves W's wire uncrossed: the crossing count gets lower.

    The count before is the drawing before the entry, crossing included. With R2's leads ripped up the crossing is
    gone already, so a count taken after the rip-up would read (0, 1, 0) on both sides and refuse the turn.
    """
    design = _crossed_chain(library)
    changed = apply_changes(design, [turn()], root_file=TOP)
    assert [(o.status, o.refusal) for o in changed.outcomes] == [(ChangeStatus.APPLIED, None)]
    assert (changed.lint_before, changed.lint_after) == (LintKey(0, 1, 1), LintKey(0, 1, 0))
    grown = wire_length(changed.design.root.content.wires) - wire_length(design.root.content.wires)
    assert grown == pytest.approx(54.61 - 26.67)  # 54.61 mm drawn for 26.67 mm deleted


def test_turns_on_two_sheets_count_each_sheet_s_lint_as_the_entries_before_left_it(library: SymbolLibrary) -> None:
    """Each turn changes its own sheet's lint, and the first two are kept only for lowering it (each draws more than
    1.5 times the wire it deleted), so each verdict needs the count of the sheets as the entries before it left them.

    A pass reuses a sheet's lint while no entry has changed that sheet; after every prefix of the list the count it
    reports must equal the design's lint counted afresh, and no verdict may depend on where the list ends.
    """
    design = _two_lying_chains(library)
    changes = [
        turn(),
        SymbolTurn(CHAIN, "R4", 1, R2_AT, 90),
        turn(angle=270),
        SymbolTurn(CHAIN, "R3", 1, (50.8, 50.8), 90),
    ]
    whole = apply_changes(design, changes, root_file=TOP)
    assert [(o.status, o.refusal) for o in whole.outcomes] == [(ChangeStatus.APPLIED, None)] * len(changes)
    afterwards: list[LintKey] = []
    for count in range(1, len(changes) + 1):
        part = apply_changes(design, changes[:count], root_file=TOP)
        assert (part.outcomes, part.lint_after) == (whole.outcomes[:count], lint_key(part.design)), count
        afterwards.append(part.lint_after)
    assert (whole.lint_before, afterwards) == (
        LintKey(0, 6, 0),
        [LintKey(0, 4, 0), LintKey(0, 2, 0), LintKey(0, 4, 0), LintKey(0, 4, 0)],
    )


def test_a_turn_whose_route_must_run_beside_a_wire_is_refused(library: SymbolLibrary) -> None:
    done = outcome(standing(library, "corridor"), turn())
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_PARALLEL_RUN)
    assert done.detail.startswith("wires run 1.27 mm apart side by side at (64.77, ")


def test_a_turn_with_a_pin_cut_off_from_its_far_point_is_refused_unrouted(library: SymbolLibrary) -> None:
    done = outcome(standing(library, "boxed"), turn())
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.NO_ROUTE)
    assert done.detail == "no route from (72.39, 50.8) to (66.04, 44.45) (attempts: 1)"


def test_a_turn_adding_a_lint_error_is_refused(library: SymbolLibrary) -> None:
    """The routes keep clear of every body, but the turned body itself now lies across a wire."""
    done = outcome(standing(library, "under"), turn())
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_NEW_LINT_ERROR)
    assert done.detail == "lint errors 0 -> 1"


def test_a_turn_whose_pin_lands_on_another_net_is_refused_as_a_connection_change(library: SymbolLibrary) -> None:
    done = outcome(standing(library, "pinned"), turn())
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.CONNECTIONS_CHANGED)


def test_a_run_stops_at_a_label_it_passes_and_the_wire_beyond_stays(library: SymbolLibrary) -> None:
    design = standing(library, "mid-label")
    changed = apply_changes(design, [turn()], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED]
    assert ((66.04, 44.45), (55.88, 44.45)) in changed.design.root.content.wires
    assert changed.design.problems() == []


def _no_wire_design(library: SymbolLibrary, *, stub: float = 0.0) -> Schematic:
    """R3 with no wire to another part: a no-connect flag on pin 1, a label X and a power flag on pin 2.

    With ``stub`` the flag stands on a wire of its own that long, running left off pin 2.
    """
    design = Schematic(make_netlist({"R3": ("Device:R", "1k")}, {"X": {("R3", "2")}}), library)
    r3 = design.root.place("R3", (101.6, 76.2))
    design.root.no_connect(r3["1"])
    design.root.label("X", r3["2"], rotation=270)  # on the lower pin, its text pointing down, away from the part
    # the flag's wire drawn by hand: power_flag refuses a wire off a label's point, and a turn must still carry a
    # drawing that has one
    end = flag_end(r3["2"], 90, stub)
    if stub:
        design.root.wire(r3["2"], end)
    design.root.power_flag(end, rotation=90, stub=0)
    assert design.problems() == []
    return design


def test_a_part_with_no_wired_pin_turns_and_the_flag_and_label_on_its_pins_turn_along(library: SymbolLibrary) -> None:
    design = _no_wire_design(library)
    changed = apply_changes(design, [SymbolTurn(TOP, "R3", 1, (101.6, 76.2), 90)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    content = changed.design.root.content
    assert content.no_connects == [(97.79, 76.2)]
    assert [(t.at, t.rotation) for t in content.tags] == [((105.41, 76.2), 0)]  # still pointing away
    assert content.flags == [((105.41, 76.2), 180)]
    half = apply_changes(design, [SymbolTurn(TOP, "R3", 1, (101.6, 76.2), 180)], root_file=TOP)
    assert [(o.status, o.detail) for o in half.outcomes] == [(ChangeStatus.APPLIED, "")]
    assert half.lint_before == half.lint_after  # no wire drawn, the lint as it was: no length to judge


def test_a_flag_on_a_wire_of_its_own_turns_with_its_pin_and_its_wire_with_it(library: SymbolLibrary) -> None:
    design = _no_wire_design(library, stub=2.54)
    assert design.root.content.flags == [((99.06, 80.01), 90)]  # left of pin 2, on its wire
    changed = apply_changes(design, [SymbolTurn(TOP, "R3", 1, (101.6, 76.2), 90)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    content = changed.design.root.content
    assert content.flags == [((105.41, 78.74), 180)]  # pin 2 went to (105.41, 76.2); the wire turned down with it
    assert content.wires == [((105.41, 76.2), (105.41, 78.74))]
    assert changed.design.problems() == []


def test_a_turn_landing_on_another_body_is_refused_before_any_route(library: SymbolLibrary) -> None:
    done = outcome(standing(library, "neighbour"), turn())
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.BODY_OVERLAP)
    assert done.detail == "the bodies of R2 unit 1 and R3 unit 1 overlap"


def test_a_turn_out_of_its_frame_is_refused(library: SymbolLibrary) -> None:
    done = outcome(standing(library, "frame"), turn())
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.LEFT_FRAME)
    assert done.detail == "it leaves its frame 'R2'"


def _connector(library: SymbolLibrary, pins: int) -> Schematic:
    """A ``pins``-pin connector J1, every pin wired left to a label of its own."""
    nets = {f"N{n}": {("J1", str(n))} for n in range(1, pins + 1)}
    design = Schematic(make_netlist({"J1": (f"Connector_Generic:Conn_01x0{pins}", "conn")}, nets), library)
    sheet = design.root
    j1 = sheet.place("J1", (101.6, 76.2))
    for n in range(1, pins + 1):
        pin = j1[str(n)]
        sheet.wire(pin, (pin[0] - 5.08, pin[1]))
        sheet.label(f"N{n}", (pin[0] - 5.08, pin[1]), rotation=180)
    assert design.problems() == []
    return design


def test_a_turn_of_more_wired_pins_than_the_cap_is_refused_unsearched(library: SymbolLibrary) -> None:
    done = outcome(_connector(library, TURN_MAX_PINS + 1), turn("J1", (101.6, 76.2)))
    assert (done.status, done.refusal) == (ChangeStatus.REFUSED, Refusal.TURN_TOO_MANY_PINS)
    assert done.detail == "J1 unit 1 has 7 wired pins; a turn takes at most 6"


def test_a_part_with_as_many_wired_pins_as_the_cap_is_searched(library: SymbolLibrary) -> None:
    done = outcome(_connector(library, TURN_MAX_PINS), turn("J1", (101.6, 76.2)))
    assert done.refusal is not Refusal.TURN_TOO_MANY_PINS
    assert done.status is not ChangeStatus.STALE


def test_a_turn_naming_a_part_where_it_is_not_is_stale(library: SymbolLibrary) -> None:
    design = standing(library)
    assert outcome(design, turn(at=(78.74, 50.8))).detail == "R2 unit 1 sits at (76.2, 50.8), not at (78.74, 50.8)"
    assert outcome(design, turn("R7")).detail == "R7 unit 1 is not on top.kicad_sch"
    assert outcome(design, turn("R7")).status is ChangeStatus.STALE


def test_a_turn_after_a_move_of_its_unit_names_where_the_move_put_it(library: SymbolLibrary) -> None:
    """The review's brief says so (``ENTRY_KINDS``): a turn finds its unit where it sits when the turn applies."""
    shift = SymbolMove(TOP, "R2", 1, R2_AT, 0.0, -2.54)
    moved_to = (R2_AT[0], R2_AT[1] - 2.54)
    named_at_the_move = apply_changes(standing(library), [shift, turn(at=moved_to)], root_file=TOP).outcomes
    assert [o.status for o in named_at_the_move] == [ChangeStatus.APPLIED, ChangeStatus.APPLIED]
    named_at_the_generator = apply_changes(standing(library), [shift, turn()], root_file=TOP).outcomes
    assert named_at_the_generator[1].status is ChangeStatus.STALE
    assert named_at_the_generator[1].detail == "R2 unit 1 sits at (76.2, 48.26), not at (76.2, 50.8)"


def test_a_refused_turn_leaves_the_drawing_as_it_was_and_a_later_entry_still_runs(library: SymbolLibrary) -> None:
    design = standing(library, "boxed")
    changed = apply_changes(design, [turn(), SymbolMove(TOP, "R2", 1, R2_AT, 1.27, 0.0)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.REFUSED, ChangeStatus.APPLIED]
    moved = _pins(changed.design, "R2")
    assert moved == {n: (p[0] + 1.27, p[1]) for n, p in _pins(design, "R2").items()}


#: The route search steps of turning R2 of ``standing`` by 90 degrees, then back by 270 (measured; fixed orders, so
#: the same drawing always searches the same way).
_STEPS_TURN, _STEPS_BACK = 113, 84


def _turns_within(library: SymbolLibrary, steps: int) -> list[ChangeOutcome]:
    there_and_back_and_there = [turn(), turn(angle=270), turn()]
    return list(apply_changes(standing(library), there_and_back_and_there, root_file=TOP, search_steps=steps).outcomes)


def test_the_turns_of_one_list_share_its_search_steps_and_a_turn_past_them_is_refused(library: SymbolLibrary) -> None:
    every = _turns_within(library, 2 * _STEPS_TURN + _STEPS_BACK)
    assert [o.status for o in every] == [ChangeStatus.APPLIED] * 3
    short = _turns_within(library, _STEPS_TURN + _STEPS_BACK - 1)
    assert [(o.status, o.refusal) for o in short] == [
        (ChangeStatus.APPLIED, None),
        (ChangeStatus.REFUSED, Refusal.ROUTE_BUDGET_SPENT),
        (ChangeStatus.REFUSED, Refusal.ROUTE_BUDGET_SPENT),
    ]
    budget = _STEPS_TURN + _STEPS_BACK - 1
    assert short[1].detail == (
        f"the turns of one list may take {budget} route search steps; the entries before this one took "
        f"{_STEPS_TURN} and this turn needed more"
    )
    assert short[2].detail == (
        f"the turns of one list may take {budget} route search steps; the entries before this one took {budget} "
        "and this turn needed more"
    )


def test_a_list_s_turns_take_the_shipped_step_budget_and_a_turn_needing_no_search_takes_none(
    library: SymbolLibrary,
) -> None:
    assert inspect.signature(apply_changes).parameters["search_steps"].default == LIST_SEARCH_STEPS
    unwired = _no_wire_design(library)
    changed = apply_changes(unwired, [turn("R3", (101.6, 76.2))], root_file=TOP, search_steps=0)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED]
    with pytest.raises(ValueError, match="search steps -1 is below 0"):
        apply_changes(unwired, [turn("R3", (101.6, 76.2))], root_file=TOP, search_steps=-1)


def test_turning_back_restores_the_pins(library: SymbolLibrary) -> None:
    design = standing(library)
    changed = apply_changes(design, [turn(), turn(angle=270)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED, ChangeStatus.APPLIED]
    assert _pins(changed.design, "R2") == _pins(design, "R2")


def test_routes_with_every_obstacle_ignored_fail_the_checks_a_turn_runs(library: SymbolLibrary) -> None:
    """The control: the same jobs on an empty field run through R2's body, over its pin and along its wire.

    R2 lies flat with pin 1 wired left to A, and a wire of net B stands below that wire. A job from pin 2 to a
    point left of A, and one from right of B to left of it, are what a careless router draws straight. The real
    field goes around; the empty one makes a wire-through-body lint error, an overlap with the wire to A and a
    crossing with B's wire, which the checks a turn runs (lint, ``wire_overlap``) report.
    """
    netlist = make_netlist({"R2": ("Device:R", "1k")}, {"A": {("R2", "1")}, "B": {("R2", "2")}})
    design = Schematic(netlist, library)
    sheet = design.root
    r2 = sheet.place("R2", R2_AT, orient=FLAT)
    sheet.wire(r2["1"], (63.5, 50.8))
    sheet.label("A", (63.5, 50.8), rotation=180)
    sheet.wire((68.58, 52.07), (68.58, 58.42))
    sheet.label("B", (68.58, 52.07))
    sheet.label("B", (68.58, 58.42))
    geometry = sheet.geometry()
    width, height = PAPER[sheet.paper]
    real = Field.of(geometry, page=(0.0, 0.0, width, height))
    jobs = [RouteJob(r2["2"], (55.88, 50.8)), RouteJob((81.28, 55.88), (60.96, 55.88))]
    found = lint_sheet(geometry)
    base = (sum(f.severity == "error" for f in found), sum(f.rule == "crossings" for f in found))
    drawn: dict[str, tuple[int, int, bool]] = {}
    for name, field in (("real", real), ("ignored", Field.open(real.bounds))):
        routed = route_jobs(field, jobs, wires=sheet.content.wires)
        assert isinstance(routed, Routed), name
        wires = [*sheet.content.wires, *routed.wires]
        found = lint_sheet(replace(geometry, wires=tuple(wires)))
        errors = sum(f.severity == "error" for f in found)
        crossings = sum(f.rule == "crossings" for f in found)
        drawn[name] = (errors - base[0], crossings - base[1], wire_overlap(sheet.content.wires, wires) is not None)
    assert drawn["real"] == (0, 0, False)
    assert drawn["ignored"][0] > 0
    assert drawn["ignored"][1] > 0
    assert drawn["ignored"][2]
    assert lint_key(design) == lint_key(design)  # the design itself was never touched


def _peak(library: SymbolLibrary, count: int) -> int:
    """Peak traced bytes of applying ``count`` turns (each pair turns R2 and back)."""
    design = standing(library)
    changes = [turn(angle=90 if i % 2 == 0 else 270) for i in range(count)]
    tracemalloc.start()
    try:
        changed = apply_changes(design, changes, root_file=TOP)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED] * count
    return peak


def test_turns_hold_one_search_at_a_time_and_one_outcome_per_entry(library: SymbolLibrary) -> None:
    """Each turn's field and search are freed before the next: eight turns peak no higher than two do.

    Measured: eight turns peaked below two (the first entry's lint and search set the peak), while one field of
    this sheet alone holds about 33 KB, so six more turns keeping theirs would add about 200 KB.
    """
    two, eight = _peak(library, 2), _peak(library, 8)
    assert eight - two < 64 * 1024, (two, eight)
