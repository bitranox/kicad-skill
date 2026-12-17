"""The copper cost of a routed board, and which ground nets get a traced pour outline before routing."""

from __future__ import annotations

import pytest
from role_fixtures import pad, part, walled_grounds_board

from kicad_skill.adapters.operations.place_auto import with_ground_outlines
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.routing.judge import (
    VIA_MM,
    PlacementGrade,
    copper_cost,
    parts_outside_pour,
    seed_key,
    traced_grounds,
)

OUTLINE = '\t(gr_rect (start 0 0) (end 80 40) (layer "Edge.Cuts"))'


def _board(*items: str) -> str:
    return "(kicad_pcb (version 20260206)\n" + "\n".join((OUTLINE, *items)) + "\n)\n"


def _segment(x0: float, y0: float, x1: float, y1: float, net: str) -> str:
    return f'\t(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.25) (layer "F.Cu") (net "{net}"))'


def _via(x: float, y: float, net: str) -> str:
    return f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}"))'


def _zone(net: str) -> str:
    return f'\t(zone (net "{net}") (layer "F.Cu") (polygon (pts (xy 1 1) (xy 9 1) (xy 9 9) (xy 1 9))))'


def test_track_length_sums_every_track() -> None:
    board = read_board(_board(_segment(0, 0, 3, 4, "A"), _segment(10, 10, 10, 20, "GND")))
    assert copper_cost(board, frozenset({"GND"})).track_mm == pytest.approx(15.0)


def test_ground_and_own_zone_vias_are_not_signal_vias() -> None:
    board = read_board(_board(_via(1, 1, "A"), _via(2, 2, "GND"), _via(3, 3, "VIN"), _zone("VIN")))
    cost = copper_cost(board, frozenset({"GND"}))
    assert cost.signal_vias == 1
    assert cost.cost == pytest.approx(VIA_MM)


def test_seeds_rank_by_open_then_errors_then_a_split_pour_then_parts_outside_then_floorplan_errors_then_cost() -> None:
    """The user's order: unconnected, DRC errors, pour split (none first), parts outside (2026-12-10), then the
    placer's floorplan errors ("Pour first", 2026-12-15), then cost."""

    def key(
        open_: int, errors: int, cost: float, outside: int = 0, *, split: bool = False, floorplan: int = 0
    ) -> tuple[float, ...]:
        return seed_key(open_, errors, cost, grade=PlacementGrade(floorplan, pour_split=split, outside_pour=outside))

    keys = [
        key(0, 1, 10.0),
        key(1, 0, 1.0),
        key(0, 0, 500.0),
        key(0, 0, 400.0),
        key(0, 0, 100.0, outside=5),
        key(0, 0, 50.0, split=True),
        key(0, 0, 5.0, floorplan=1),
    ]
    assert sorted(keys) == [
        key(0, 0, 400.0),
        key(0, 0, 500.0),
        key(0, 0, 5.0, floorplan=1),
        key(0, 0, 100.0, outside=5),
        key(0, 0, 50.0, split=True),
        key(0, 1, 10.0),
        key(1, 0, 1.0),
    ]


def _two_grounds(entry_ground: str = "GNDD") -> str:
    return _board(
        part("J1", 5, 37, pad("1", -1, 0, "VIN"), pad("2", 1, 0, entry_ground), fp_id="TerminalBlock:TB_1x02"),
        part("R1", 30, 20, pad("1", -1, 0, "A"), pad("2", 1, 0, "GNDA")),
        part("R2", 60, 20, pad("1", -1, 0, "B"), pad("2", 1, 0, "GNDD")),
        part("R3", 62, 20, pad("1", -1, 0, "B"), pad("2", 1, 0, "GNDD")),
    )


def test_every_ground_but_the_power_entrys_gets_a_traced_outline() -> None:
    board = read_board(_two_grounds())
    roles = derive_roles(board, given=GivenRoles(blocks={"J1": "power"}, power_entry=("J1",)))
    assert traced_grounds(board, roles) == ("GNDA",)
    flipped = read_board(_two_grounds(entry_ground="GNDA"))
    roles = derive_roles(flipped, given=GivenRoles(blocks={"J1": "power"}, power_entry=("J1",)))
    assert traced_grounds(flipped, roles) == ("GNDD",)


def test_without_a_power_entry_the_ground_with_most_pads_pours_the_rest() -> None:
    board = read_board(_two_grounds())
    assert traced_grounds(board, derive_roles(board, given=GivenRoles())) == ("GNDA",)


def test_a_board_without_a_ground_gets_no_traced_outline() -> None:
    board = read_board(_board(part("R1", 30, 20, pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))))
    assert traced_grounds(board, derive_roles(board, given=GivenRoles())) == ()


def test_one_ground_or_a_ground_with_its_own_zone_gets_no_traced_outline() -> None:
    single = read_board(_two_grounds().replace('"GNDA"', '"GNDD"'))
    assert traced_grounds(single, derive_roles(single, given=GivenRoles())) == ()
    drawn = read_board(_two_grounds().replace("\n)\n", f"\n{_zone('GNDA')}\n)\n"))
    assert traced_grounds(drawn, derive_roles(drawn, given=GivenRoles())) == ()


def test_the_parts_a_walled_ground_leaves_off_its_pour_are_counted_from_the_parts_not_the_drawn_zones() -> None:
    text = walled_grounds_board()
    roles = derive_roles(read_board(text))
    outside = parts_outside_pour(text, roles)
    assert outside
    placed, _ = with_ground_outlines(text, ("GNDB",), frozenset(roles.grounds))
    assert parts_outside_pour(placed, roles) == outside


def test_a_board_with_one_ground_leaves_no_part_off_a_pour() -> None:
    text = walled_grounds_board().replace('"GNDB"', '"GNDA"')
    assert parts_outside_pour(text, derive_roles(read_board(text))) == ()
