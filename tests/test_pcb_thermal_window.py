"""Electrolytics kept in their window after placement: far enough from hot parts, near enough to their pin.

Rule 18 keeps an electrolytic away from hot parts (its life halves for every 10 C warmer); rule 13 keeps a bulk
capacitor within about 25 mm of the pin it serves. The placer moves one that breaks the first to the nearest free
spot that keeps both.
"""

from __future__ import annotations

import math

import pytest
from role_fixtures import WALLS, board, cap, ic, pad, part, wall

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.placer import Placer, Tether
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.thermal_window import Window, keep_electrolytics_cool
from kicad_skill.domain.placement import PlacementError

ELECTROLYTIC = "Capacitor_SMD:CP_Elec_6.3x7.7"


def _gap(a: Box, b: Box) -> float:
    dx = max(a.x0 - b.x1, 0.0, b.x0 - a.x1)
    dy = max(a.y0 - b.y1, 0.0, b.y0 - a.y1)
    return math.hypot(dx, dy)


def _courtyard(text: str, ref: str) -> Box:
    return read_board(text).footprint(ref).courtyard_box


def _pad(text: str, ref: str, number: str) -> Box:
    found = next(p for p in read_board(text).footprint(ref).pads if p.number == number)
    return Box.around(found.outline.points)


def _hot_and_cap(cap_x: float) -> str:
    hot = part("U1", 25, 20, pad("1", -1.5, 0, "VIN"), pad("2", 1.5, 0, "GND"))
    elec = part("C1", cap_x, 20, pad("1", -1, 0, "VIN"), pad("2", 1, 0, "GND"), fp_id=ELECTROLYTIC)
    return board(hot, elec)


def test_an_electrolytic_next_to_a_hot_part_moves_into_its_window() -> None:
    placer = Placer(_hot_and_cap(31))
    assert placer.keep_cool("C1", hot=("U1",), least=10.0, tether=Tether("1", "U1.1", 25.0)) is True
    text = placer.text()
    assert _gap(_courtyard(text, "C1"), _courtyard(text, "U1")) >= 10.0 - 1e-6
    assert _gap(_pad(text, "C1", "1"), _pad(text, "U1", "1")) <= 25.0 + 1e-6
    # the nearest such spot: no farther from where it stood than the ring 10 mm out needs
    assert _gap(_courtyard(text, "C1"), _courtyard(text, "U1")) <= 10.0 + 1.0


def test_an_electrolytic_already_in_its_window_stays_put() -> None:
    text = _hot_and_cap(40)
    placer = Placer(text)
    assert placer.keep_cool("C1", hot=("U1",), least=10.0, tether=Tether("1", "U1.1", 25.0)) is False
    assert placer.text() == text


def test_a_window_with_no_free_spot_refuses_and_leaves_the_board_alone() -> None:
    text = _hot_and_cap(31)
    placer = Placer(text)
    with pytest.raises(PlacementError, match="C1"):
        placer.keep_cool("C1", hot=("U1",), least=10.0, tether=Tether("1", "U1.1", 3.0))
    assert placer.text() == text


def test_the_tether_keeps_the_capacitor_near_its_pin() -> None:
    # without a tether the nearest cool spot may lie anywhere; with it, the supply pad stays within reach
    placer = Placer(_hot_and_cap(31))
    placer.keep_cool("C1", hot=("U1",), least=10.0, tether=Tether("1", "U1.1", 12.0))
    assert _gap(_pad(placer.text(), "C1", "1"), _pad(placer.text(), "U1", "1")) <= 12.0 + 1e-6


def _board_with_roles(*items: str) -> tuple[str, GivenRoles]:
    return board(*items), GivenRoles(heat_sources=frozenset({"U1"}))


def test_the_board_pass_moves_only_electrolytics_near_a_hot_part() -> None:
    text, given = _board_with_roles(
        ic("U1", 25, 20),
        cap("C1", 30, 20, "47u", fp_id=ELECTROLYTIC, flip=True),
        cap("C2", 25, 24, "100n", flip=True),
        cap("C3", 40, 30, "47u", fp_id=ELECTROLYTIC, flip=True),  # inside its window already
    )
    roles = derive_roles(read_board(text), given=given)
    result = keep_electrolytics_cool(text, roles)
    assert result.moved == ("C1",)
    assert result.stuck == ()
    before, after = read_board(text), read_board(result.text)
    assert after.footprint("C2").courtyard_box == before.footprint("C2").courtyard_box
    assert after.footprint("C3").courtyard_box == before.footprint("C3").courtyard_box
    assert _gap(after.footprint("C1").courtyard_box, after.footprint("U1").courtyard_box) >= 10.0 - 1e-6


def test_the_board_pass_leaves_fixed_parts_and_boards_without_heat_alone() -> None:
    text, given = _board_with_roles(ic("U1", 25, 20), cap("C1", 30, 20, "47u", fp_id=ELECTROLYTIC, flip=True))
    roles = derive_roles(read_board(text), given=given)
    fixed = keep_electrolytics_cool(text, roles, fixed=("C1",))
    assert (fixed.text, fixed.moved, fixed.stuck) == (text, (), ())
    cold = derive_roles(read_board(text), given=GivenRoles())
    assert keep_electrolytics_cool(text, cold).text == text


def test_a_bulk_electrolytic_too_far_from_its_pin_is_pulled_back_within_reach() -> None:
    text, given = _board_with_roles(ic("U1", 5, 5), cap("C1", 45, 35, "47u", fp_id=ELECTROLYTIC, flip=True))
    roles = derive_roles(read_board(text), given=given)
    (served,) = [d for d in roles.decoupling if d.capacitor == "C1"]
    pin = _pad(text, served.serves.reference, served.serves.pad)
    assert _gap(_pad(text, "C1", served.supply_pad), pin) > 25.0
    result = keep_electrolytics_cool(text, roles)
    assert result.moved == ("C1",)
    assert _gap(_pad(result.text, "C1", served.supply_pad), pin) <= 25.0 + 1e-6
    assert _gap(_courtyard(result.text, "C1"), _courtyard(result.text, "U1")) >= 10.0 - 1e-6


def test_a_bulk_electrolytic_stays_within_reach_of_the_pin_it_serves() -> None:
    text, given = _board_with_roles(ic("U1", 25, 20), cap("C1", 30, 20, "47u", fp_id=ELECTROLYTIC, flip=True))
    roles = derive_roles(read_board(text), given=given)
    (served,) = [d for d in roles.decoupling if d.capacitor == "C1"]
    result = keep_electrolytics_cool(text, roles, window=Window(most=14.0))
    pin = _pad(result.text, served.serves.reference, served.serves.pad)
    assert _gap(_pad(result.text, "C1", served.supply_pad), pin) <= 14.0 + 1e-6


def test_an_electrolytic_with_no_spot_in_its_window_is_reported_stuck() -> None:
    text, given = _board_with_roles(ic("U1", 25, 20), cap("C1", 30, 20, "47u", fp_id=ELECTROLYTIC, flip=True))
    roles = derive_roles(read_board(text), given=given)
    result = keep_electrolytics_cool(text, roles, window=Window(least=10.0, most=3.0))
    assert (result.text, result.moved, result.stuck) == (text, (), ("C1",))


WALL_REFS = frozenset({"W1", "W2", "W3", "W4"})


def _walled_in() -> str:
    hot = part("U1", 25, 20, pad("1", -1.5, 0, "VIN"), pad("2", 1.5, 0, "GND"))
    elec = part("C1", 31, 20, pad("1", -1, 0, "VIN"), pad("2", 1, 0, "GND"), fp_id=ELECTROLYTIC)
    return board(hot, elec, *WALLS)


def test_parts_named_as_ignorable_do_not_block_the_window() -> None:
    with pytest.raises(PlacementError):
        Placer(_walled_in()).keep_cool("C1", hot=("U1",), least=10.0)
    placer = Placer(_walled_in())
    assert placer.keep_cool("C1", hot=("U1",), least=10.0, ignoring=WALL_REFS) is True
    assert _gap(_courtyard(placer.text(), "C1"), _courtyard(placer.text(), "U1")) >= 10.0 - 1e-6
    # ignoring holds only for that search: a later one sees the walls again, and every spot 11 mm out lies under one
    with pytest.raises(PlacementError):
        placer.keep_cool("C1", hot=("U1",), least=11.0)
    assert placer.keep_cool("C1", hot=("U1",), least=11.0, ignoring=WALL_REFS) is True


def test_the_board_pass_can_ignore_the_movable_parts() -> None:
    text, given = _board_with_roles(ic("U1", 25, 20), cap("C1", 31, 20, "47u", fp_id=ELECTROLYTIC, flip=True), *WALLS)
    roles = derive_roles(read_board(text), given=given)
    assert keep_electrolytics_cool(text, roles).stuck == ("C1",)
    result = keep_electrolytics_cool(text, roles, ignoring=WALL_REFS)
    assert (result.moved, result.stuck) == (("C1",), ())


def _two_slots() -> str:
    """U1 walled in but for one slot left and one right of it; only the left slot is in C3's reach of U1.8."""
    walls = (
        wall("W1", 0, 0, 50, 17.5),
        wall("W2", 0, 22.5, 50, 40),
        wall("W3", 0, 17.5, 6, 22.5),
        wall("W4", 13, 17.5, 22.5, 22.5),
        wall("W5", 27.5, 17.5, 37, 22.5),
        wall("W6", 44, 17.5, 50, 22.5),
    )
    other = part("C1", 19, 20, pad("1", -1, 0, "X"), pad("2", 1, 0, "GND"), fp_id=ELECTROLYTIC)
    bulk = cap("C3", 31, 20, "47u", fp_id=ELECTROLYTIC, flip=True)
    return board(ic("U1", 25, 20), other, bulk, *walls)


def test_a_capacitor_left_without_a_spot_gets_the_first_choice_on_a_second_try() -> None:
    # C1 comes first and takes the left slot, the nearer one, which is the only slot within C3's reach; tried
    # again with C3 first, C3 takes it and C1 goes right
    text = _two_slots()
    roles = derive_roles(read_board(text), given=GivenRoles(heat_sources=frozenset({"U1"})))
    result = keep_electrolytics_cool(text, roles, window=Window(least=10.0, most=13.0))
    assert (result.moved, result.stuck) == (("C1", "C3"), ())
    after = read_board(result.text)
    assert after.footprint("C3").courtyard_box.x1 < 25 < after.footprint("C1").courtyard_box.x0
