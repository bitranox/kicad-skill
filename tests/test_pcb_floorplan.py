"""The block floorplan on hand-written boards: strip order, strip sizes, cells, and the placed result."""

from __future__ import annotations

import pytest
from role_fixtures import cap, ic, pad, part

from kicad_skill.domain.pcb.floorplan import NET_TIE_GAP, BlockPlan, FloorplanError, plan_blocks
from kicad_skill.domain.pcb.geometry import BoardGeometry, read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.placer import DECOUPLE_GAP, Placer
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import GivenRoles, Roles, derive_roles

WIDE = '\t(gr_rect (start 0 0) (end 80 40) (layer "Edge.Cuts"))'


def _board(*items: str, outline: str = WIDE) -> str:
    return "(kicad_pcb (version 20260206)\n" + "\n".join((outline, *items)) + "\n)\n"


def _terminal(ref: str, x: float, net: str) -> str:
    """A two-way terminal block at the bottom edge: an edge connector by its footprint."""
    return part(ref, x, 37, pad("1", -1, 0, net), pad("2", 1, 0, "GND"), fp_id="TerminalBlock:TB_1x02")


def _plan(
    text: str,
    blocks: dict[str, str],
    *,
    fixed: tuple[str, ...] = (),
    order: tuple[str, ...] | None = None,
    regions: dict[str, Box] | None = None,
) -> tuple[BoardGeometry, Roles, BlockPlan]:
    geometry = read_board(text)
    roles = derive_roles(geometry, given=GivenRoles(blocks=blocks))
    return geometry, roles, plan_blocks(geometry, roles, fixed=fixed, order=order, regions=regions)


def _two_blocks() -> tuple[str, dict[str, str]]:
    text = _board(
        _terminal("J1", 70, "IN"),
        _terminal("J2", 10, "OUT"),
        part("R1", 40, 20, pad("1", -1, 0, "IN"), pad("2", 1, 0, "MID")),
        part("R2", 40, 20, pad("1", -1, 0, "MID"), pad("2", 1, 0, "X")),
        part("R3", 40, 20, pad("1", -1, 0, "Y"), pad("2", 1, 0, "OUT")),
    )
    return text, {"J1": "input", "R1": "input", "R2": "input", "J2": "output", "R3": "output"}


def test_blocks_run_in_the_order_their_fixed_edge_connectors_sit() -> None:
    text, blocks = _two_blocks()
    _, _, plan = _plan(text, blocks, fixed=("J1", "J2"))
    assert plan.order == ("output", "input")
    assert plan.regions["output"].x1 == pytest.approx(plan.regions["input"].x0)


def test_a_strip_is_sized_to_its_blocks_need() -> None:
    text, blocks = _two_blocks()
    _, _, plan = _plan(text, blocks, fixed=("J1", "J2"))
    assert plan.need["input"] == pytest.approx(2 * plan.need["output"])
    assert plan.room["input"] == pytest.approx(plan.room["output"], rel=0.1)


def test_strips_run_across_the_axis_the_edge_connectors_spread_along() -> None:
    text, blocks = _two_blocks()
    _, _, plan = _plan(text, blocks, fixed=("J1", "J2"))
    for box in plan.regions.values():
        assert (box.y0, box.y1) == pytest.approx((1.5, 38.5))


def test_a_block_without_a_fixed_part_sits_between_the_blocks_it_shares_nets_with() -> None:
    text, blocks = _two_blocks()
    middle = part("R4", 40, 20, pad("1", -1, 0, "X"), pad("2", 1, 0, "Y"))
    _, _, plan = _plan(text.replace("\n)\n", f"\n{middle}\n)\n"), {**blocks, "R4": "middle"}, fixed=("J1", "J2"))
    assert plan.order == ("output", "middle", "input")


def test_the_callers_order_and_regions_win() -> None:
    text, blocks = _two_blocks()
    _, _, plan = _plan(text, blocks, fixed=("J1", "J2"), order=("input", "output"))
    assert plan.order == ("input", "output")
    boxes = {"input": Box(2, 2, 30, 30), "output": Box(40, 2, 70, 30)}
    _, _, given = _plan(text, blocks, fixed=("J1", "J2"), regions=boxes)
    assert given.regions == boxes


def test_regions_or_order_leaving_out_a_block_are_refused() -> None:
    text, blocks = _two_blocks()
    with pytest.raises(ValueError, match="output"):
        _plan(text, blocks, fixed=("J1", "J2"), regions={"input": Box(2, 2, 30, 30)})
    with pytest.raises(ValueError, match="output"):
        _plan(text, blocks, fixed=("J1", "J2"), order=("input",))


def test_fixed_names_an_unknown_part() -> None:
    text, blocks = _two_blocks()
    with pytest.raises(ValueError, match="J9"):
        _plan(text, blocks, fixed=("J9",))


def test_locked_parts_and_mounting_holes_stay() -> None:
    hole = (
        '\t(footprint "MountingHole:MountingHole_3.2mm_M3" (layer "F.Cu") (at 4 4)'
        ' (property "Reference" "H1" (at 0 -3) (layer "F.Fab"))'
        ' (pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu")))'
    )
    locked = part("R9", 30, 30).replace('(layer "F.Cu") (at', '(layer "F.Cu") (locked yes) (at')
    _, _, plan = _plan(_board(hole, locked, part("R1", 40, 20)), {})
    assert {"H1", "R9"} <= plan.fixed
    assert plan.spec.refs() == {"R1"}


def test_a_board_whose_parts_all_stay_has_no_blocks_to_lay_out() -> None:
    text, blocks = _two_blocks()
    _, _, plan = _plan(text, blocks, fixed=("J1", "J2", "R1", "R2", "R3"))
    assert (plan.order, dict(plan.regions), plan.spec.refs()) == ((), {}, set())
    assert plan.fixed == {"J1", "J2", "R1", "R2", "R3"}


def test_small_capacitors_and_net_ties_go_to_their_pins_and_bulk_caps_near_them() -> None:
    tie = part("NT1", 50, 30, pad("1", -0.5, 0, "GND"), pad("2", 0.5, 0, "GNDA"), fp_id="NetTie:NetTie-2_SMD_Pad0.5mm")
    text = _board(ic("U1", 40, 20), cap("C1", 10, 10, "100n"), cap("C2", 10, 30, "47u"), tie)
    _, _, plan = _plan(text, {})
    cells = {dec.cap: (dec.pin, dec.gap) for dec in plan.spec.decouple}
    assert cells == {"C1": ("U1.8", DECOUPLE_GAP), "NT1": ("U1.4", NET_TIE_GAP)}
    assert dict(plan.spec.near) == {"C2": "U1.8"}
    assert all("C1" not in region.refs and "NT1" not in region.refs for region in plan.spec.regions)


def test_the_power_entry_chain_leads_its_block_and_ics_come_before_the_rest() -> None:
    text = _board(
        _terminal("J1", 70, "VIN"),
        part("R1", 40, 20, pad("1", 0, 0, "A"), pad("2", 1, 0, "B")),
        part("F1", 40, 20, pad("1", -1, 0, "VIN"), pad("2", 1, 0, "V1")),
        ic("U1", 40, 20),
    )
    geometry = read_board(text)
    roles = derive_roles(geometry, given=GivenRoles(power_entry=("J1", "F1")))
    plan = plan_blocks(geometry, roles, fixed=("J1",))
    assert plan.spec.regions[0].refs == ("F1", "U1", "R1")


def test_a_board_without_an_outline_cannot_be_floorplanned() -> None:
    geometry = read_board("(kicad_pcb (version 20260206)\n" + part("R1", 5, 5) + "\n)\n")
    with pytest.raises(FloorplanError, match="outline"):
        plan_blocks(geometry, derive_roles(geometry))


def test_the_plan_places_every_part_inside_its_strip_with_no_courtyard_overlap() -> None:
    text, blocks = _two_blocks()
    geometry, roles, plan = _plan(text, blocks, fixed=("J1", "J2"))
    placer = Placer(text)
    placer.apply(plan.spec)
    placed = read_board(placer.text())
    assert [f.rule for f in lint_board(placed) if f.rule == "courtyard-overlap"] == []
    for region in plan.spec.regions:
        for ref in region.refs:
            box = placed.footprint(ref).courtyard_box
            assert region.box.contains(box.centre), ref
    assert placed.footprint("J1").position == geometry.footprint("J1").position
    assert roles.blocks["R3"] == "output"


def test_a_block_with_no_fixed_part_sits_beside_the_block_its_nets_pull_it_to() -> None:
    text, blocks = _two_blocks()
    aux = _terminal("J3", 50, "Z")
    pulled = part("R4", 40, 20, pad("1", -1, 0, "Y"), pad("2", 1, 0, "W"))
    extra = part("R5", 40, 20, pad("1", -1, 0, "Z"), pad("2", 1, 0, "V"))
    text = text.replace("\n)\n", f"\n{aux}\n{pulled}\n{extra}\n)\n")
    _, _, plan = _plan(text, {**blocks, "J3": "aux", "R5": "aux", "R4": "middle"}, fixed=("J1", "J2", "J3"))
    assert plan.order == ("middle", "output", "aux", "input")


def _wide(ref: str, net: str, half: float = 6.0) -> str:
    """A part 2 * ``half`` mm wide along x and 2 mm high, like a long axial resistor lying flat."""
    return (
        f'\t(footprint "Lib:Axial" (layer "F.Cu") (at 40 20) (property "Reference" "{ref}" (at 0 -2.5) (layer "F.Fab"))'
        f' (attr through_hole) (fp_rect (start -{half} -1) (end {half} 1) (layer "F.CrtYd")) {pad("1", 0, 0, net)})'
    )


def test_a_strip_holds_its_widest_part_as_it_lies_taking_the_room_from_its_neighbours() -> None:
    crowd = [part(f"R{i}", 40, 20, pad("1", 0, 0, f"N{i}")) for i in range(1, 25)]
    text = _board(_terminal("J1", 70, "IN"), _terminal("J2", 10, "OUT"), *crowd, _wide("R99", "OUT"))
    blocks = {"J1": "busy", "J2": "lone", "R99": "lone", **{f"R{i}": "busy" for i in range(1, 25)}}
    _, _, plan = _plan(text, blocks, fixed=("J1", "J2"))
    assert plan.regions["lone"].width >= 12 + 2 * 1.0 - 1e-6
    placer = Placer(text)
    placer.apply(plan.spec)
    assert read_board(placer.text()).footprint("R99").angle == 0.0


def test_strips_that_cannot_all_hold_their_widest_part_as_it_lies_turn_the_one_shortest_of_it() -> None:
    # Six 12 mm parts in six blocks need 6 * 14 = 84 mm across a 77 mm usable width: one strip is
    # sized for its part turned (2 mm plus gaps), the others still hold theirs as they lie.
    names = [f"b{i}" for i in range(6)]
    parts = [_wide(f"R{i}", f"N{i}") for i in range(6)]
    terminals = [_terminal(f"J{i}", 7 + 13 * i, f"N{i}") for i in range(6)]
    blocks = {**{f"R{i}": names[i] for i in range(6)}, **{f"J{i}": names[i] for i in range(6)}}
    _, _, plan = _plan(_board(*terminals, *parts), blocks, fixed=tuple(f"J{i}" for i in range(6)))
    widths = sorted(plan.regions[name].width for name in names)
    assert widths[0] >= 2 + 2 * 1.0 - 1e-6
    assert widths[0] < 12 + 2 * 1.0
    assert all(width >= 12 + 2 * 1.0 - 1e-6 for width in widths[1:])
