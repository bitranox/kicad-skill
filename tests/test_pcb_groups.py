"""Placement groups for KiCadRoutingTools' placer, derived from the schematic blocks and the ground nets."""

from __future__ import annotations

from role_fixtures import pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.groups import PlacementGroup, placement_groups
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles

OUTLINE = '\t(gr_rect (start 0 0) (end 80 40) (layer "Edge.Cuts"))'


def _board(*items: str) -> str:
    return "(kicad_pcb (version 20260206)\n" + "\n".join((OUTLINE, *items)) + "\n)\n"


def _ic(ref: str, x: float, ground: str, *, pins: int = 4) -> str:
    pads = [pad(str(n), n - pins / 2, 0, f"{ref}_N{n}") for n in range(1, pins)]
    return part(ref, x, 20, *pads, pad(str(pins), pins / 2, 0, ground), fp_id="Package_SO:SOIC-8")


def _terminal(ref: str, x: float, net: str, ground: str) -> str:
    return part(ref, x, 37, pad("1", -1, 0, net), pad("2", 1, 0, ground), fp_id="TerminalBlock:TB_1x02")


def _groups(
    text: str, blocks: dict[str, str], order: tuple[str, ...], *, power_entry: tuple[str, ...] = ()
) -> dict[str, PlacementGroup]:
    geometry = read_board(text)
    roles = derive_roles(geometry, given=GivenRoles(blocks=blocks, power_entry=power_entry))
    return {g.name: g for g in placement_groups(geometry, roles, order=order)}


def _mixed() -> tuple[str, dict[str, str]]:
    """Power entry on the digital ground, an analog input, an MCU on both grounds (its net tie), an output."""
    text = _board(
        _terminal("J1", 5, "VIN", "GNDD"),
        _ic("U1", 10, "GNDD"),
        _terminal("J2", 25, "AIN", "GNDA"),
        part("R1", 25, 10, pad("1", -1, 0, "AIN"), pad("2", 1, 0, "GNDA")),
        _ic("U4", 40, "GNDA", pins=8),
        _ic("U2", 55, "GNDD", pins=8),
        part("NT1", 55, 10, pad("1", -1, 0, "GNDA"), pad("2", 1, 0, "GNDD")),
        _ic("U3", 70, "GNDD"),
        _terminal("J4", 70, "OUT", "GNDD"),
    )
    blocks = {
        "J1": "power",
        "U1": "power",
        "J2": "inputs",
        "R1": "inputs",
        "U4": "frontend",
        "U2": "mcu",
        "NT1": "mcu",
        "U3": "output",
        "J4": "output",
    }
    return text, blocks


ORDER = ("power", "inputs", "frontend", "mcu", "output")


def test_one_group_per_block_with_its_parts() -> None:
    text, blocks = _mixed()
    groups = _groups(text, blocks, ORDER, power_entry=("J1", "U1"))
    assert tuple(groups) == ORDER
    assert groups["mcu"].refs == ("NT1", "U2")
    assert groups["output"].refs == ("J4", "U3")


def test_near_names_the_neighbours_in_the_block_order() -> None:
    text, blocks = _mixed()
    groups = _groups(text, blocks, ORDER, power_entry=("J1", "U1"))
    assert groups["power"].near == ("inputs",)
    assert groups["inputs"].near == ("power", "frontend")
    assert groups["output"].near == ("mcu",)


def test_a_neighbour_on_the_other_ground_is_kept_apart_not_near() -> None:
    # the analog front end and the MCU are neighbours in the signal order but sit on different grounds: a near
    # hint between them would pull the pair together as hard as the apart hint pushes it away
    text, blocks = _mixed()
    groups = _groups(text, blocks, ORDER, power_entry=("J1", "U1"))
    assert groups["frontend"].near == ("inputs",)
    assert groups["mcu"].near == ("output",)
    assert "mcu" in groups["frontend"].apart
    assert all(not set(g.near) & set(g.apart) for g in groups.values())


def test_the_anchor_is_the_largest_ic_else_the_edge_connector() -> None:
    text, blocks = _mixed()
    groups = _groups(text, blocks, ORDER, power_entry=("J1", "U1"))
    assert groups["frontend"].anchor == "U4"
    assert groups["power"].anchor == "U1"
    assert groups["inputs"].anchor == "J2"


def test_blocks_on_different_grounds_are_kept_apart_except_the_power_entry_block() -> None:
    text, blocks = _mixed()
    groups = _groups(text, blocks, ORDER, power_entry=("J1", "U1"))
    assert groups["inputs"].apart == ("mcu", "output")
    assert groups["frontend"].apart == ("mcu", "output")
    assert groups["mcu"].apart == ("frontend", "inputs")
    assert groups["power"].apart == ()
    assert all("power" not in g.apart for g in groups.values())


def test_a_board_with_one_ground_keeps_nothing_apart() -> None:
    text, blocks = _mixed()
    groups = _groups(text.replace('"GNDA"', '"GNDD"'), blocks, ORDER, power_entry=("J1", "U1"))
    assert all(g.apart == () for g in groups.values())


def test_a_block_tied_evenly_to_both_grounds_takes_no_side() -> None:
    text, blocks = _mixed()
    # U2 without a ground pin leaves the net tie, one pad on each ground: an even split
    text = text.replace(_ic("U2", 55, "GNDD", pins=8), _ic("U2", 55, "U2_N8", pins=8))
    groups = _groups(text, blocks, ORDER, power_entry=("J1", "U1"))
    assert groups["mcu"].apart == ()
    assert "mcu" not in groups["inputs"].apart


def test_parts_outside_every_block_are_in_no_group() -> None:
    text, blocks = _mixed()
    hole = part("H1", 2, 2, fp_id="MountingHole:MountingHole_3.2mm_M3")
    groups = _groups(text.replace("\n)\n", f"\n{hole}\n)\n"), blocks, ORDER, power_entry=("J1", "U1"))
    assert all("H1" not in g.refs for g in groups.values())


def test_of_two_ics_the_one_with_more_pads_anchors_the_block() -> None:
    text, blocks = _mixed()
    small = _ic("U5", 45, "GNDA", pins=4)
    groups = _groups(
        text.replace("\n)\n", f"\n{small}\n)\n"), {**blocks, "U5": "frontend"}, ORDER, power_entry=("J1", "U1")
    )
    assert groups["frontend"].anchor == "U4"
    reversed_sizes = text.replace(_ic("U4", 40, "GNDA", pins=8), _ic("U4", 40, "GNDA", pins=4))
    big = _ic("U5", 45, "GNDA", pins=8)
    groups = _groups(
        reversed_sizes.replace("\n)\n", f"\n{big}\n)\n"), {**blocks, "U5": "frontend"}, ORDER, power_entry=("J1", "U1")
    )
    assert groups["frontend"].anchor == "U5"
