"""A change list applied to a copy of a finished design: what moves, what is refused, what is stale.

Every design here is a chain on the root sheet (A4): the label IN, R1 and R2 lying flat, the label OUT,
with the label MID on the middle of the wire between them. A variant adds R3 for one test. Each fixture
asserts the drawing matches its netlist first, so a fixture that stops doing so fails as a fixture.
"""

from __future__ import annotations

import gc
import tracemalloc
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import pytest
from kicad_fixtures import make_netlist, needs_library

from kicad_skill.domain.schematic.changes import (
    ChangeStatus,
    LabelMove,
    LintKey,
    Refusal,
    SheetChange,
    SymbolMove,
    apply_changes,
    lint_key,
)
from kicad_skill.domain.schematic.geometry import GRID, Orientation
from kicad_skill.domain.schematic.sheet import FLAG_STUB, flag_end
from kicad_skill.schematic import Schematic

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.domain.schematic.hierarchy import SchematicBase
    from kicad_skill.schematic import Netlist, PinRef, Sheet, SymbolLibrary

pytestmark = needs_library

TOP = "top.kicad_sch"
FLAT = Orientation(rotation=90)  # a resistor lying flat: pin 1 left, pin 2 right
R2_AT = (76.2, 50.8)

Variant = Literal["plain", "out-wire", "x-end-right", "x-end-below", "flat-r3", "tags", "tags-on-pin", "x-crossing"]


def _r3_wire(net: str, at: tuple[float, float], top_y: float) -> Callable[[Sheet], None]:
    """R3 standing at ``at``, pin 1 wired straight up to ``top_y`` with the label ``net`` there, pin 2 on GND."""

    def draw(sheet: Sheet) -> None:
        r3 = sheet.place("R3", at)
        sheet.wire(r3["1"], (at[0], top_y))
        sheet.label(net, (at[0], top_y))
        sheet.power("GND", r3["2"])

    return draw


def _flat_r3(sheet: Sheet) -> None:
    sheet.place("R3", (92.71, 53.34), orient=FLAT)  # its pin 1 at (88.9, 53.34), under OUT's wire end


def _tags(sheet: Sheet) -> None:
    r3 = sheet.place("R3", (114.3, 76.2))
    sheet.no_connect(r3["1"])
    sheet.power("+5V", r3["2"])
    # on a wire of its own down from the pin, away from R3's body, drawn by hand: power_flag refuses a wire off a
    # power symbol's point, and a move must still carry a drawing that has one
    sheet.wire(r3["2"], flag_end(r3["2"], 180, FLAG_STUB))
    sheet.power_flag(flag_end(r3["2"], 180, FLAG_STUB), rotation=180, stub=0)


def _tags_on_pin(sheet: Sheet) -> None:
    r3 = sheet.place("R3", (114.3, 76.2))
    sheet.no_connect(r3["1"])
    sheet.power("+5V", r3["2"])
    sheet.power_flag(r3["2"], stub=0)  # on the pin itself, as a generator that drew no wire for it


def _crossing(sheet: Sheet) -> None:
    """X runs under R2; C9 between +5V and GND with no IC on the sheet gives the lint an info finding too."""
    r3 = sheet.place("R3", (68.58, 63.5))
    sheet.wire(r3["1"], (68.58, 55.88), (83.82, 55.88))
    sheet.label("X", (83.82, 55.88))
    sheet.power("GND", r3["2"])
    c9 = sheet.place("C9", (127.0, 63.5))
    sheet.power("+5V", c9["1"])
    sheet.power("GND", c9["2"])


_R3: dict[Variant, tuple[dict[str, set[PinRef]], Callable[[Sheet], None]]] = {
    "out-wire": ({"OUT": {("R3", "1")}, "GND": {("R3", "2")}}, _r3_wire("OUT", (93.98, 63.5), 45.72)),
    "x-end-right": ({"X": {("R3", "1")}, "GND": {("R3", "2")}}, _r3_wire("X", (93.98, 63.5), 50.8)),
    "x-end-below": ({"X": {("R3", "1")}, "GND": {("R3", "2")}}, _r3_wire("X", (88.9, 66.04), 55.88)),
    "flat-r3": ({}, _flat_r3),
    "tags": ({"+5V": {("R3", "2")}}, _tags),
    "tags-on-pin": ({"+5V": {("R3", "2")}}, _tags_on_pin),
    "x-crossing": ({"X": {("R3", "1")}, "GND": {("R3", "2"), ("C9", "2")}, "+5V": {("C9", "1")}}, _crossing),
}


def _netlist(variant: Variant) -> Netlist:
    parts = {"R1": ("Device:R", "10k"), "R2": ("Device:R", "1k"), "R3": ("Device:R", "1k")}
    nets: dict[str, set[PinRef]] = {"IN": {("R1", "1")}, "MID": {("R1", "2"), ("R2", "1")}, "OUT": {("R2", "2")}}
    if variant == "x-crossing":
        parts["C9"] = ("Device:C", "100n")
    if variant == "plain":
        del parts["R3"]
    else:
        for net, pins in _R3[variant][0].items():
            nets.setdefault(net, set()).update(pins)
    return make_netlist(parts, nets)


def _draw_chain(sheet: Sheet) -> None:
    r1, r2 = sheet.place("R1", (50.8, 50.8), orient=FLAT), sheet.place("R2", R2_AT, orient=FLAT)
    sheet.wire(r1["1"], (38.1, 50.8))
    sheet.label("IN", (38.1, 50.8), rotation=180)
    sheet.wire(r1["2"], r2["1"])
    sheet.label("MID", (63.5, 50.8))
    sheet.wire(r2["2"], (88.9, 50.8))
    sheet.label("OUT", (88.9, 50.8))


def chain(library: SymbolLibrary, variant: Variant = "plain", *, frame: bool = False) -> Schematic:
    """The chain IN - R1 - MID - R2 - OUT on the root sheet; ``variant`` adds R3, ``frame`` a frame around it."""
    design = Schematic(_netlist(variant), library)
    sheet = design.root
    _draw_chain(sheet)
    if variant != "plain":
        _R3[variant][1](sheet)
    if frame:
        sheet.frame((30.48, 40.64), (91.44, 60.96), "Chain")
    assert design.problems() == []
    return design


def drawing(design: SchematicBase[Any]) -> tuple[object, ...]:
    """Everything a move can change on the root sheet, comparable."""
    content = design.root.content
    units = [(u.part.ref, u.unit, u.at, sorted(u.placed.pins.items())) for u in content.units]
    tags = [(t.name, t.at) for t in content.tags]
    return content.wires, tags, units, content.no_connects, content.flags


def move(ref: str, at: tuple[float, float], dx: float, dy: float, *, sheet: str = TOP, unit: int = 1) -> SymbolMove:
    return SymbolMove(sheet, ref, unit, at, dx * GRID, dy * GRID)


def label(net: str, at: tuple[float, float], dx: float, dy: float, *, sheet: str = TOP) -> LabelMove:
    return LabelMove(sheet, net, at, dx * GRID, dy * GRID)


def test_a_move_along_its_wires_stretches_and_shortens_them_and_keeps_every_connection(
    library: SymbolLibrary,
) -> None:
    changed = apply_changes(chain(library), [move("R2", R2_AT, 2, 0)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED]
    assert changed.design.root.content.wires == [
        ((46.99, 50.8), (38.1, 50.8)),
        ((54.61, 50.8), (74.93, 50.8)),
        ((82.55, 50.8), (88.9, 50.8)),
    ]
    assert changed.design.problems() == []


def test_a_move_across_its_wires_adds_the_corner_that_keeps_each_wire_s_direction_from_its_fixed_end(
    library: SymbolLibrary,
) -> None:
    changed = apply_changes(chain(library), [move("R2", R2_AT, 0, 2)], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    assert changed.design.root.content.wires == [
        ((46.99, 50.8), (38.1, 50.8)),
        ((54.61, 50.8), (72.39, 50.8)),
        ((72.39, 50.8), (72.39, 53.34)),
        ((80.01, 53.34), (80.01, 50.8)),
        ((80.01, 50.8), (88.9, 50.8)),
    ]
    assert changed.design.problems() == []


def test_when_the_direction_keeping_corner_runs_over_a_pin_the_other_corner_is_drawn(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library, "flat-r3"), [label("OUT", (88.9, 50.8), 0, 4)], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    assert changed.design.root.content.wires[2:] == [((80.01, 50.8), (80.01, 55.88)), ((80.01, 55.88), (88.9, 55.88))]


def test_the_labels_power_symbols_flags_and_no_connects_on_a_moved_pin_move_with_it(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library, "tags"), [move("R3", (114.3, 76.2), 2, 2)], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    content = changed.design.root.content
    assert content.no_connects == [(116.84, 74.93)]
    assert [(t.name, t.at) for t in content.tags if t.name == "+5V"] == [("+5V", (116.84, 82.55))]
    assert content.flags == [((116.84, 85.09), 180)]  # one stub below the moved pin, as it stood below the old one
    assert ((116.84, 82.55), (116.84, 85.09)) in content.wires  # its wire went along, straight
    assert ((114.3, 80.01), (114.3, 82.55)) not in content.wires


def test_a_flag_drawn_on_the_pin_itself_moves_with_the_pin(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library, "tags-on-pin"), [move("R3", (114.3, 76.2), 2, 2)], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    assert changed.design.root.content.flags == [((116.84, 82.55), 0)]


def _flag_off_out(design: Schematic) -> None:
    """A flag on a wire of its own up from OUT's label, at the end of R2's wire, the wire drawn by hand.

    power_flag refuses a wire off a label's point; a label move must still carry a drawing that has one.
    """
    design.root.wire((88.9, 50.8), (88.9, 48.26))
    design.root.power_flag((88.9, 48.26), stub=0)


def test_a_flag_on_a_wire_of_its_own_off_a_moved_label_goes_along(library: SymbolLibrary) -> None:
    design = chain(library)
    _flag_off_out(design)
    changed = apply_changes(design, [label("OUT", (88.9, 50.8), 0, 4)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    content = changed.design.root.content
    assert content.flags == [((88.9, 53.34), 0)]
    assert ((88.9, 55.88), (88.9, 53.34)) in content.wires
    assert changed.design.problems() == []


def test_a_flag_whose_point_holds_another_wire_stays_where_it_stands(library: SymbolLibrary) -> None:
    design = chain(library)
    _flag_off_out(design)  # its wire up from OUT's label ...
    design.root.wire((88.9, 48.26), (93.98, 48.26))  # ... but its point is a bend of a line going on: not its own
    changed = apply_changes(design, [label("OUT", (88.9, 50.8), 0, 4)], root_file=TOP)
    assert [(o.status, o.detail) for o in changed.outcomes] == [(ChangeStatus.APPLIED, "")]
    content = changed.design.root.content
    assert content.flags == [((88.9, 48.26), 0)]
    assert ((88.9, 48.26), (93.98, 48.26)) in content.wires


def test_a_label_at_a_wire_end_takes_the_end_along(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library), [label("OUT", (88.9, 50.8), 0, 4)], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    content = changed.design.root.content
    assert content.wires[2:] == [((80.01, 50.8), (88.9, 50.8)), ((88.9, 50.8), (88.9, 55.88))]
    assert [(t.name, t.at) for t in content.tags if t.name == "OUT"] == [("OUT", (88.9, 55.88))]


def test_a_label_on_a_wire_s_middle_slides_along_its_wire_and_the_wire_stays(library: SymbolLibrary) -> None:
    design = chain(library)
    changed = apply_changes(design, [label("MID", (63.5, 50.8), 2, 0)], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    assert [(t.name, t.at) for t in changed.design.root.content.tags if t.name == "MID"] == [("MID", (66.04, 50.8))]
    assert changed.design.root.content.wires == design.root.content.wires


def test_a_label_on_a_wire_s_middle_may_slide_to_the_end_of_its_wire(library: SymbolLibrary) -> None:
    changed = apply_changes(chain(library), [label("MID", (63.5, 50.8), 7, 0)], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    assert [(t.name, t.at) for t in changed.design.root.content.tags if t.name == "MID"] == [("MID", (72.39, 50.8))]


def test_a_label_at_a_tee_slides_along_the_wire_it_sits_on_and_never_drags_the_branch(library: SymbolLibrary) -> None:
    design = chain(library)
    design.root.wire((63.5, 50.8), (63.5, 45.72))
    design.root.label("MID", (63.5, 45.72))
    assert design.problems() == []
    changes = [label("MID", (63.5, 50.8), 0, -2), label("MID", (63.5, 50.8), 2, 0)]
    changed = apply_changes(design, changes, root_file=TOP)
    assert [(o.status, o.refusal) for o in changed.outcomes] == [
        (ChangeStatus.REFUSED, Refusal.OFF_WIRE_LABEL),
        (ChangeStatus.APPLIED, None),
    ]
    assert changed.design.root.content.wires == design.root.content.wires


def test_a_problem_the_drawing_had_before_an_entry_never_refuses_it_and_one_the_entry_brings_back_does(
    library: SymbolLibrary,
) -> None:
    parts = {"R1": ("Device:R", "10k"), "R2": ("Device:R", "1k"), "R3": ("Device:R", "1k")}
    nets: dict[str, set[PinRef]] = {"IN": {("R1", "1")}, "MID": {("R1", "2"), ("R2", "1")}, "OUT": {("R2", "2")}}
    design = Schematic(make_netlist(parts, nets), library)
    _draw_chain(design.root)
    design.root.place("R3", (60.96, 54.61))  # its pin 1 on the middle of the wire MID: a problem from the start
    assert design.problems() == ["root sheet: pin R3.1 at (60.96, 50.8) lies on the middle of a wire"]
    unrelated = apply_changes(design, [move("R2", R2_AT, 2, 0)], root_file=TOP)
    assert [o.status for o in unrelated.outcomes] == [ChangeStatus.APPLIED]
    away_and_back = [move("R3", (60.96, 54.61), 0, 4), move("R3", (60.96, 59.69), 0, -4)]
    changed = apply_changes(design, away_and_back, root_file=TOP)
    assert [(o.status, o.refusal) for o in changed.outcomes] == [
        (ChangeStatus.APPLIED, None),
        (ChangeStatus.REFUSED, Refusal.CONNECTIONS_CHANGED),
    ]


@dataclass(frozen=True)
class Refused:
    """A fixture, an entry that damages it, the reason it is refused for, and a part of the refusal's detail."""

    variant: Variant
    change: SheetChange
    refusal: Refusal
    detail: str
    frame: bool = False


REFUSED = [
    Refused("x-end-right", label("OUT", (88.9, 50.8), 4, 0), Refusal.CONNECTIONS_CHANGED, "joins nets OUT and X"),
    Refused("plain", move("R2", R2_AT, -20, 0), Refusal.BODY_OVERLAP, "the bodies of R1 unit 1 and R2 unit 1"),
    Refused("plain", move("R2", R2_AT, 20, 0), Refusal.WIRE_OVERLAP, "lie on one stretch"),
    Refused("out-wire", label("OUT", (88.9, 50.8), 4, 0), Refusal.WIRE_ON_WIRE, "another wire at (93.98, 50.8)"),
    Refused("plain", move("R2", R2_AT, 12, 0), Refusal.LEFT_FRAME, "it leaves its frame 'Chain'", frame=True),
    Refused("plain", move("R1", (50.8, 50.8), -30, 0), Refusal.LEFT_FRAME, "it leaves the drawing area"),
    Refused("plain", label("MID", (63.5, 50.8), 0, 2), Refusal.OFF_WIRE_LABEL, "may only slide along it"),
    Refused(
        "x-end-below",
        label("OUT", (88.9, 50.8), 0, 4),
        Refusal.NO_CLEAN_CORNERS,
        "none of 2 corner choices is clean; the first: connections-changed: root sheet: a wire joins nets OUT and X",
    ),
]


@pytest.mark.parametrize("case", REFUSED, ids=[f"{r.refusal.value}-{i}" for i, r in enumerate(REFUSED)])
def test_a_damaging_entry_is_refused_with_its_reason_and_leaves_the_drawing_as_it_was(
    library: SymbolLibrary, case: Refused
) -> None:
    design = chain(library, case.variant, frame=case.frame)
    changed = apply_changes(design, [case.change], root_file=TOP)
    (outcome,) = changed.outcomes
    assert (outcome.status, outcome.refusal) == (ChangeStatus.REFUSED, case.refusal)
    assert case.detail in outcome.detail
    assert drawing(changed.design) == drawing(design)


def test_a_later_entry_runs_after_a_refused_one(library: SymbolLibrary) -> None:
    changes = [move("R2", R2_AT, 20, 0), move("R2", R2_AT, 2, 0)]
    changed = apply_changes(chain(library), changes, root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.REFUSED, ChangeStatus.APPLIED]
    assert [u.at for u in changed.design.root.content.units] == [(50.8, 50.8), (78.74, 50.8)]


@pytest.mark.parametrize(
    ("change", "detail"),
    [
        (move("R2", (78.74, 50.8), 2, 0), "R2 unit 1 sits at (76.2, 50.8), not at (78.74, 50.8)"),
        (move("R2", R2_AT, 2, 0, sheet="gone.kicad_sch"), "the design has no sheet file gone.kicad_sch"),
        (move("R9", R2_AT, 2, 0), "R9 unit 1 is not on top.kicad_sch"),
        (move("R2", R2_AT, 2, 0, unit=2), "R2 unit 2 is not on top.kicad_sch"),
        (label("NOPE", (88.9, 50.8), 0, 4), "no label NOPE at (88.9, 50.8) on top.kicad_sch"),
        (label("OUT", (88.9, 53.34), 0, 4), "no label OUT at (88.9, 53.34) on top.kicad_sch"),
    ],
    ids=["moved-since", "unknown-sheet", "unknown-ref", "unknown-unit", "unknown-label", "label-moved-since"],
)
def test_an_entry_naming_what_is_not_there_is_stale_and_changes_nothing(
    library: SymbolLibrary, change: SheetChange, detail: str
) -> None:
    design = chain(library)
    changed = apply_changes(design, [change], root_file=TOP)
    assert [(o.status, o.refusal, o.detail) for o in changed.outcomes] == [(ChangeStatus.STALE, None, detail)]
    assert drawing(changed.design) == drawing(design)


def test_an_entry_moves_only_the_unit_it_names(library: SymbolLibrary) -> None:
    design = Schematic(make_netlist({"U1": ("Amplifier_Operational:LM358", "LM358")}, {}), library)
    design.root.place("U1", (50.8, 50.8), unit=1)
    design.root.place("U1", (101.6, 50.8), unit=2)
    assert design.problems() == []
    changed = apply_changes(design, [move("U1", (101.6, 50.8), 2, 0, unit=2)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED]
    assert [u.at for u in changed.design.root.content.units] == [(50.8, 50.8), (104.14, 50.8)]


def test_a_part_named_twice_is_moved_twice_only_when_the_second_entry_names_where_the_first_left_it(
    library: SymbolLibrary,
) -> None:
    design = chain(library)
    again = apply_changes(design, [move("R2", R2_AT, 2, 0), move("R2", R2_AT, 2, 0)], root_file=TOP)
    assert [o.status for o in again.outcomes] == [ChangeStatus.APPLIED, ChangeStatus.STALE]
    chained = apply_changes(design, [move("R2", R2_AT, 2, 0), move("R2", (78.74, 50.8), 2, 0)], root_file=TOP)
    assert [o.status for o in chained.outcomes] == [ChangeStatus.APPLIED, ChangeStatus.APPLIED]
    assert chained.design.root.content.units[1].at == (81.28, 50.8)


def test_the_caller_s_design_never_changes_and_each_call_applies_the_list_once(library: SymbolLibrary) -> None:
    design = chain(library)
    original = drawing(design)
    first = apply_changes(design, [move("R2", R2_AT, 2, 0)], root_file=TOP)
    second = apply_changes(design, [move("R2", R2_AT, 2, 0)], root_file=TOP)
    assert drawing(design) == original
    assert first.design is not design
    assert first.design.root.content.units[1].at == second.design.root.content.units[1].at == (78.74, 50.8)
    assert first.design.library is design.library


@pytest.mark.parametrize(
    ("variant", "change", "before", "after"),
    [
        ("plain", move("R2", R2_AT, 12, 0), LintKey(0, 0, 0), LintKey(3, 1, 0)),
        ("x-crossing", move("R2", R2_AT, 0, 6), LintKey(0, 3, 0), LintKey(0, 4, 2)),
    ],
    ids=["errors-and-a-warning", "crossings"],
)
def test_the_lint_is_counted_before_and_after_the_list(
    library: SymbolLibrary, variant: Variant, change: SheetChange, before: LintKey, after: LintKey
) -> None:
    design = chain(library, variant)
    changed = apply_changes(design, [change], root_file=TOP)
    assert changed.outcomes[0].status is ChangeStatus.APPLIED
    assert (changed.lint_before, changed.lint_after) == (before, after)
    assert (lint_key(design), lint_key(changed.design)) == (before, after)


def test_the_outcomes_are_listed_by_status_in_list_order(library: SymbolLibrary) -> None:
    changes = [move("R2", R2_AT, 20, 0), move("R9", R2_AT, 2, 0), move("R2", R2_AT, 2, 0), move("R1", R2_AT, 2, 0)]
    changed = apply_changes(chain(library), changes, root_file=TOP)
    assert [o.index for o in changed.applied] == [2]
    assert [o.index for o in changed.stale] == [1, 3]
    assert [o.index for o in changed.refused] == [0]


def _with_child(library: SymbolLibrary) -> Schematic:
    """The plain chain on the root, and R5 between +5V and GND on the child sheet ``block.kicad_sch``."""
    nets: dict[str, set[PinRef]] = {
        "IN": {("R1", "1")},
        "MID": {("R1", "2"), ("R2", "1")},
        "OUT": {("R2", "2")},
        "+5V": {("R5", "1")},
        "GND": {("R5", "2")},
    }
    parts = {"R1": ("Device:R", "10k"), "R2": ("Device:R", "1k"), "R5": ("Device:R", "1k")}
    design = Schematic(make_netlist(parts, nets), library)
    _draw_chain(design.root)
    child = design.new_sheet(title="Block")
    r5 = child.place("R5", (50.8, 50.8))
    child.power("+5V", r5["1"])
    child.power("GND", r5["2"])
    design.add_sheet(child, name="block", file="block.kicad_sch", at=(127.0, 76.2))
    assert design.problems() == []
    return design


def test_an_entry_names_its_sheet_by_file_and_the_root_by_the_root_file(library: SymbolLibrary) -> None:
    changes = [move("R5", (50.8, 50.8), 2, 0, sheet="block.kicad_sch"), move("R5", (50.8, 50.8), 2, 0)]
    changed = apply_changes(_with_child(library), [*changes, move("R2", R2_AT, 2, 0)], root_file=TOP)
    assert [o.status for o in changed.outcomes] == [ChangeStatus.APPLIED, ChangeStatus.STALE, ChangeStatus.APPLIED]
    (_, child), *_ = changed.design.children
    assert child.content.units[0].at == (53.34, 50.8)


def test_a_root_file_that_is_a_child_s_file_is_refused(library: SymbolLibrary) -> None:
    with pytest.raises(ValueError, match=r"block\.kicad_sch is the file of a sheet"):
        apply_changes(_with_child(library), [], root_file="block.kicad_sch")


@pytest.mark.parametrize(
    "make",
    [
        lambda: SymbolMove(TOP, "R1", 1, (50.8, 50.8), 1.0, 0.0),
        lambda: SymbolMove(TOP, "R1", 1, (50.8, 50.9), 0.0, 0.0),
        lambda: LabelMove(TOP, "IN", (38.1, 50.8), 0.0, 0.5),
    ],
    ids=["shift-off-grid", "at-off-grid", "label-shift-off-grid"],
)
def test_an_entry_off_the_grid_is_refused_when_it_is_made(make: Callable[[], SheetChange]) -> None:
    with pytest.raises(ValueError, match=r"must lie on the 1\.27 mm grid"):
        make()


def test_an_entry_for_unit_0_is_refused_when_it_is_made() -> None:
    with pytest.raises(ValueError, match="unit 0 is below 1"):
        SymbolMove(TOP, "R1", 0, (50.8, 50.8), 0.0, 0.0)


def _peak(design: Schematic, count: int) -> int:
    """Peak traced bytes of applying ``count`` moves of R2, right and back, each against where the last left it."""
    changes = [move("R2", (76.2 + 2 * GRID * (i % 2), 50.8), -2 if i % 2 else 2, 0) for i in range(count)]
    # tracemalloc counts the blocks the interpreter's free lists keep for reuse (tuples, floats, ...), so the
    # peak depends on how full the tests before this one left them: 571 to 981 bytes per entry on 3.11 for
    # the same code. A full collection empties them, so every measurement starts from the same state.
    gc.collect()
    tracemalloc.start()
    try:
        changed = apply_changes(design, changes, root_file=TOP)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(changed.applied) == count
    return peak


def test_each_entry_keeps_only_its_outcome_once_it_is_done(library: SymbolLibrary) -> None:
    design = chain(library)
    _peak(design, 2)  # warm the symbol caches the first call fills
    # from 64 entries on the free lists have stopped filling, so the slope is what one entry costs: measured
    # about 720 bytes on 3.11 and 3.12 and about 120 on 3.14; between 8 and 64 entries their filling added
    # some 180 bytes more on 3.11
    small, large = _peak(design, 64), _peak(design, 256)
    assert (large - small) / (256 - 64) < 1024, (small, large)
