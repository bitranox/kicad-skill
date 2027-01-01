"""A board as the engine's numbers: one behaviour a test on boards of a few parts, and the THT fixture with its own."""

from __future__ import annotations

import math
import os
import subprocess
import sys
from dataclasses import replace
from itertools import permutations
from typing import TYPE_CHECKING

import pytest
from board_fixtures import FROZEN_BOARD_DIR
from cooled_board_fixtures import cooled_tht_board
from role_fixtures import OUTLINE, board, cap, ic, pad, part, pts, via

from kicad_skill.domain.pcb.copper_fit import StandingVia
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import heat_parts
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.part_kinds import Quarter
from kicad_skill.domain.pcb.plug_room import AxisRoom, PlugRoom
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.row_problem import (
    MOST_MOVING,
    MOST_PARTS,
    PartLength,
    PartRole,
    RowPart,
    RowProblem,
    RowProblemError,
    RowProblemReason,
    RowRequest,
    row_problem,
)
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from collections.abc import Iterable

NOTHING = RowRequest(hot=frozenset())
VH = "Connector_JST:JST_VH_B4P-VH_1x04_P3.96mm_Vertical"
HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
SOCKET = "Connector_PinSocket_2.54mm:PinSocket_1x02_P2.54mm_Vertical"
ELECTROLYTIC = "Capacitor_THT:CP_Radial_D8.0mm_P3.50mm"
TERMINAL = "TerminalBlock:TerminalBlock_1x02"


def _pads(one: str = "A", two: str = "B") -> tuple[str, str]:
    return (pad("1", -1, 0, one), pad("2", 1, 0, two))


def _resistor(ref: str, x: float, y: float, *, fp_id: str = "Lib:R") -> str:
    return part(ref, x, y, *_pads(), fp_id=fp_id)


def _turned(item: str, angle: float) -> str:
    """The part turned by ``angle``; its courtyard and pads turn with it."""
    head, _, tail = item.partition(' (property "Reference"')
    return f'{head[:-1]} {angle}) (property "Reference"{tail}'


def _all_round(room: float) -> PlugRoom:
    return PlugRoom(AxisRoom(room, room), AxisRoom(room, room))


def _locked(item: str) -> str:
    return item.replace(' (layer "F.Cu")', ' (locked yes) (layer "F.Cu")', 1)


def _shaped(item: str, *drawings: str) -> str:
    """The part with ``drawings`` as its courtyard in place of the 4 x 2 mm box."""
    plain = '(fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd"))'
    assert item.count(plain) == 1
    return item.replace(plain, " ".join(drawings))


def _outline(*corners: tuple[float, float], layer: str = "F.CrtYd") -> str:
    points = " ".join(f"(xy {x} {y})" for x, y in corners)
    return f'(fp_poly (pts {points}) (layer "{layer}"))'


def _keep_out(box: tuple[float, float, float, float], *, footprints: str = "not_allowed") -> str:
    rules = f"(tracks allowed) (vias allowed) (pads allowed) (copperpour allowed) (footprints {footprints})"
    return f'(zone (net 0) (net_name "") (layer "F.Cu") (keepout {rules}) (polygon {pts(box)}))'


def _problem(text: str, given: GivenRoles | None = None, request: RowRequest = NOTHING) -> RowProblem:
    view = read_board(text)
    return row_problem(view, derive_roles(view, given=given), request)


def _part(found: RowProblem, reference: str) -> RowPart:
    return found.parts[found.references.index(reference)]


def _named(found: RowProblem, numbers: Iterable[int]) -> list[str]:
    return [found.references[number] for number in numbers]


def _refused(text: str, request: RowRequest = NOTHING) -> tuple[RowProblemReason, str]:
    with pytest.raises(RowProblemError) as caught:
        _problem(text, request=request)
    return caught.value.reason, str(caught.value)


# --- numbers and order ---------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_parts_are_numbered_by_reference_and_nets_where_they_are_first_met() -> None:
    found = _problem(
        board(
            part("R2", 30, 10, *_pads("X", "N")),
            part("R10", 20, 10, *_pads("N", "GND")),
            part("C1", 10, 10, *_pads("M", "N")),
        )
    )
    assert found.references == ("C1", "R10", "R2")
    # M and N are met at C1, GND at R10, X at R2
    assert [[end.net for end in one.pads] for one in found.parts] == [[0, 1], [1], [3, 1]]
    assert found.board == (0, 0, 50, 40)


@pytest.mark.os_agnostic
def test_the_order_of_the_file_changes_nothing() -> None:
    items = (
        ic("U1", 10, 10),
        cap("C1", 15, 15, "100n"),
        part("H2", 45, 5, fp_id="MountingHole:MountingHole_3.2mm"),
        part("H1", 45, 35, fp_id="MountingHole:MountingHole_3.2mm"),
        _keep_out((30, 5, 35, 8)),
        _keep_out((20, 30, 25, 33)),
        _locked(part("X", 30, 20, *_pads("P", "Q"))),
        _locked(part("X", 22, 20, *_pads("Q", "R"))),
    )
    problems = set[str]()
    for order in list(permutations(items))[::97]:
        view = read_board(board(*order))
        vias = tuple(StandingVia(one) for one in read_board(board(via(5, 5, "GND"), via(4, 9, "+5V"))).vias)
        request = RowRequest(hot=frozenset(), vias=vias if order[0] is items[0] else vias[::-1])
        problems.add(repr(row_problem(view, derive_roles(view), request)))
    assert len(problems) == 1
    assert "references=('C1', 'H1', 'H2', 'U1', 'X', 'X', '', '')" in problems.pop()


@pytest.mark.os_agnostic
def test_the_problem_does_not_follow_the_hash_seed() -> None:
    code = "from test_row_problem import tht_problem; print(repr(tht_problem()))"
    paths = os.pathsep.join(path for path in sys.path if path)
    answers = {
        subprocess.run(  # noqa: S603 - fixed argv: this interpreter on this test module
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": paths},
            capture_output=True,
            check=True,
            encoding="utf-8",
        ).stdout
        for seed in ("1", "2", "3")
    }
    assert len(answers) == 1
    assert "RowPart(" in answers.pop()


# --- who moves -----------------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_a_small_decoupling_capacitor_moves_alone_a_bulk_one_and_all_others_are_free() -> None:
    found = _problem(
        board(ic("U1", 10, 10), cap("C1", 15, 15, "100n"), cap("C2", 20, 20, "47u"), _resistor("R1", 30, 30))
    )
    roles = {ref: _part(found, ref).role for ref in found.references}
    assert roles == {"C1": PartRole.ALONE, "C2": PartRole.FREE, "R1": PartRole.FREE, "U1": PartRole.FREE}


@pytest.mark.os_agnostic
def test_a_part_that_stands_has_no_room_to_keep_to_the_edge() -> None:
    found = _problem(board(_locked(_resistor("R1", 10, 10)), _resistor("R2", 30, 10), _resistor("R3", 30, 20)))
    assert [one.role for one in found.parts] == [PartRole.STANDS, PartRole.FREE, PartRole.FREE]
    assert [one.pad_box is None for one in found.parts] == [True, False, False]


@pytest.mark.os_agnostic
def test_a_part_the_caller_fixes_stands() -> None:
    text = board(_resistor("R1", 10, 10), _resistor("R2", 30, 10))
    found = _problem(text, request=replace(NOTHING, fixed=frozenset({"R2"})))
    assert [one.role for one in found.parts] == [PartRole.FREE, PartRole.STANDS]


# --- kinds ---------------------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_parts_of_one_kind_carry_one_number_the_locked_and_the_fixed_ones_too() -> None:
    found = _problem(
        board(
            _resistor("R1", 10, 10),
            _locked(_resistor("R2", 20, 10)),
            _resistor("R3", 30, 10),
            part("L1", 40, 10, *_pads()),
        ),
        request=replace(NOTHING, fixed=frozenset({"R3"})),
    )
    assert {ref: _part(found, ref).kind for ref in found.references} == {"L1": 0, "R1": 1, "R2": 1, "R3": 1}


@pytest.mark.os_agnostic
def test_a_net_tie_stands_and_keeps_the_kind_of_its_footprint() -> None:
    tie = part("NT1", 10, 10, *_pads(), fp_id="NetTie:NetTie-2_SMD_Pad0.5mm")
    found = _problem(board(tie, _resistor("R1", 20, 10)))
    assert (_part(found, "NT1").role, _part(found, "NT1").kind) == (PartRole.STANDS, 0)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("locked", [False, True])
def test_a_part_that_stands_for_what_it_is_has_no_kind_whether_locked_or_not(locked: bool) -> None:
    edge = part("J1", 3, 10, *_pads(), fp_id=TERMINAL)
    found = _problem(board(_locked(edge) if locked else edge, _resistor("R1", 20, 10)))
    assert _part(found, "J1").role is PartRole.STANDS
    assert (_part(found, "J1").kind, _part(found, "R1").kind) == (None, 0)


@pytest.mark.os_agnostic
def test_pin_headers_are_square_polar_and_of_one_kind() -> None:
    found = _problem(board(part("J1", 10, 10, *_pads(), fp_id=HEADER), part("JP7", 20, 10, *_pads(), fp_id="Lib:Any")))
    seen = [(one.header, one.kind, one.long, one.polar, one.plug) for one in found.parts]
    assert seen == [(True, 0, PartLength.SQUARE, True, _all_round(1.5))] * 2


@pytest.mark.os_agnostic
def test_a_socket_is_no_header_but_its_pin_one_counts() -> None:
    socket = _part(_problem(board(part("J1", 10, 10, *_pads(), fp_id=SOCKET))), "J1")
    assert (socket.header, socket.long, socket.polar, socket.plug) == (False, PartLength.LEVEL, True, _all_round(1.0))


@pytest.mark.os_agnostic
def test_plug_room_is_told_of_a_part_that_stands_too() -> None:
    found = _problem(board(part("J1", 3, 10, *_pads(), fp_id=TERMINAL), _resistor("R1", 20, 10)))
    terminal = PlugRoom(AxisRoom(1.0, 1.5), AxisRoom(1.0, 1.5))
    assert [(one.role, one.plug) for one in found.parts] == [(PartRole.STANDS, terminal), (PartRole.FREE, None)]


@pytest.mark.os_agnostic
def test_plug_room_is_told_as_the_part_lies_and_by_what_the_caller_asks() -> None:
    text = board(part("J1", 10, 10, *_pads(), fp_id=VH), _turned(part("J2", 25, 10, *_pads(), fp_id=VH), 90))
    found = _problem(text)
    assert [one.plug and one.plug.beside_tall for one in found.parts] == [(1, 3), (3, 1)]
    asked = _problem(text, request=replace(NOTHING, plug_room=0.75))
    assert [one.plug for one in asked.parts] == [_all_round(0.75)] * 2


@pytest.mark.os_agnostic
def test_a_flat_chip_part_is_told_as_low() -> None:
    chip = part("R1", 10, 10, *_pads(), fp_id="Resistor_SMD:R_0603_1608Metric")
    found = _problem(board(chip, part("C1", 25, 10, *_pads("X", "Y"), fp_id="Capacitor_SMD:CP_Elec_5x5.4")))
    assert {name: one.low for name, one in zip(found.references, found.parts, strict=True)} == {"C1": False, "R1": True}


# --- how a part lies -----------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_a_turned_part_tells_its_turn_its_box_and_its_length_as_it_lies() -> None:
    found = _problem(board(_resistor("R1", 10, 10), _turned(_resistor("R2", 20, 12), 270), _resistor("R3", 30, 10)))
    level, upright = _part(found, "R1"), _part(found, "R2")
    assert (level.turn, level.at, level.size, level.long) == (0, (10, 10), (4, 2), PartLength.LEVEL)
    assert (upright.turn, upright.at, upright.size, upright.long) == (3, (20, 12), (2, 4), PartLength.UPRIGHT)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("width", "long"), [(2.58, PartLength.SQUARE), (2.62, PartLength.LEVEL)])
def test_a_part_is_long_from_three_tenths_more_than_wide(width: float, long: PartLength) -> None:
    half = width / 2
    shape = _outline((-half, -1), (half, -1), (half, 1), (-half, 1))
    assert _part(_problem(board(_shaped(_resistor("R1", 10, 10), shape))), "R1").long is long


@pytest.mark.os_agnostic
def test_places_are_told_from_the_middle_of_the_courtyard_not_from_the_origin() -> None:
    shape = _outline((-2, -1), (6, -1), (6, 3), (-2, 3))
    one = _part(_problem(board(_shaped(_resistor("R1", 10, 10), shape))), "R1")
    assert (one.at, one.size, one.courtyard) == ((12, 11), (8, 4), ((-4, -2, 4, 2),))
    assert one.pads == ((0, -3, -1), (1, -1, -1))
    assert one.copper == ((-3.5, -1.5, -2.5, -0.5), (-1.5, -1.5, -0.5, -0.5))
    assert one.pad_box is not None
    assert one.pad_box == (1.51, -3.5, -1.5, -0.5, -0.5)


# --- courtyards ----------------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_a_courtyard_with_a_corner_missing_is_cut_into_rectangles() -> None:
    shape = _outline((-3, -2), (3, -2), (3, 2), (1, 2), (1, 0), (-3, 0))
    one = _part(_problem(board(_shaped(_resistor("R1", 10, 10), shape))), "R1")
    assert one.courtyard == ((-3, -2, 1, 0), (1, -2, 3, 2))
    assert set(one.covers) == {*one.courtyard, (-3, -2, 3, 0), (1, 0, 3, 2)}


@pytest.mark.os_agnostic
def test_a_courtyard_with_a_notch_leaves_the_notch_free() -> None:
    shape = _outline((-3, -2), (3, -2), (3, 2), (-3, 2), (-3, 1), (-1, 1), (-1, -1), (-3, -1))
    one = _part(_problem(board(_shaped(_resistor("R1", 10, 10), shape))), "R1")
    assert one.courtyard == ((-3, -2, -1, -1), (-3, 1, -1, 2), (-1, -2, 3, 2))


@pytest.mark.os_agnostic
def test_a_courtyard_with_round_corners_counts_by_its_box() -> None:
    circle = '(fp_circle (center 0 0) (end 3 0) (layer "F.CrtYd"))'
    one = _part(_problem(board(_shaped(_resistor("R1", 10, 10), circle))), "R1")
    (box,) = one.courtyard
    # drawn as straight pieces that stay within 0.05 mm of the round
    assert box == pytest.approx((-3, -3, 3, 3), abs=0.05)


@pytest.mark.os_agnostic
def test_a_plug_meets_the_level_pieces_as_rectangles_and_the_slanted_ones_as_they_are_drawn() -> None:
    level, slanted = _outline((-3, -1), (-1, -1), (-1, 1), (-3, 1)), _outline((1, -1), (3, -1), (3, 1), (2, 1))
    one = _part(_problem(board(_shaped(_resistor("R1", 10, 10), level, slanted))), "R1")
    assert one.covers == ((-3, -1, -1, 1),)
    assert one.outlines == (((1, -1), (3, -1), (3, 1), (2, 1)),)


@pytest.mark.os_agnostic
def test_a_plug_meets_a_mounting_hole_as_a_round_one_whatever_is_drawn() -> None:
    hole = _shaped(_resistor("H1", 10, 10), _outline((-3, -3), (3, -3), (3, 3), (-3, 3)))
    one = _part(_problem(board(hole)), "H1")
    assert one.covers == ()
    (rim,) = one.outlines
    assert [math.hypot(x, y) for x, y in rim] == [pytest.approx(3, abs=1e-5)] * len(rim)
    assert len(rim) > 30


@pytest.mark.os_agnostic
def test_a_courtyard_of_two_pieces_stays_two() -> None:
    pieces = (_outline((-3, -1), (-1, -1), (-1, 1), (-3, 1)), _outline((1, -1), (3, -1), (3, 1), (1, 1)))
    one = _part(_problem(board(_shaped(_resistor("R1", 10, 10), *pieces))), "R1")
    assert sorted(one.courtyard) == [(-3, -1, -1, 1), (1, -1, 3, 1)]


@pytest.mark.os_agnostic
def test_what_takes_no_room_is_no_part() -> None:
    bare = '(footprint "Lib:Note" (layer "F.Cu") (at 5 5) (property "Reference" "N1" (at 0 0) (layer "F.Fab")))'
    assert _problem(board(bare, _resistor("R1", 20, 10))).references == ("R1",)


# --- links, faces and marks ----------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_links_leave_out_grounds_that_faces_and_copper_keep() -> None:
    one = _part(_problem(board(part("R1", 10, 10, *_pads("AGND", "SIG")))), "R1")
    assert one.pads == ((1, 1, 0),)
    assert one.faces == ((0, Quarter.LEFT), (1, Quarter.RIGHT))
    assert len(one.copper) == 2


@pytest.mark.os_agnostic
def test_pads_on_one_place_are_one_end_of_a_link() -> None:
    tab = part("Q1", 10, 10, pad("1", -1, 0, "IN"), pad("2", 1, 0, "OUT", w=2), pad("2", 1.001, 0, "OUT"))
    assert _part(_problem(board(tab)), "Q1").pads == ((0, -1, 0), (1, 1, 0))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "pads",
    [
        (*_pads(), pad("3", 0, 0.5, "C")),
        (pad("1", -1, 0, "A"), pad("2", 1, 0, "")),
        (pad("1", -1, 0, "A"), pad("1", 1, 0, "A")),
        (*_pads(), pad("2", 1, 0.5, "B")),
        (pad("1", 1, 0, "A"), pad("2", 1, 0, "B")),
    ],
    ids=["three pins", "a pad on no net", "one pin twice", "a pin of two pads", "one on the other"],
)
def test_only_a_part_of_two_joined_pads_has_faces(pads: tuple[str, ...]) -> None:
    assert _part(_problem(board(part("R1", 10, 10, *pads))), "R1").faces == ()


@pytest.mark.os_agnostic
def test_a_mark_tells_the_quarter_of_pad_one_and_a_family_for_each_letter() -> None:
    found = _problem(
        board(
            part("C1", 10, 10, *_pads(), fp_id=ELECTROLYTIC),
            part("D1", 20, 10, *_pads()),
            _turned(part("D2", 30, 10, *_pads()), 90),
            _resistor("R1", 40, 10),
        )
    )
    marks = {ref: _part(found, ref).mark for ref in found.references}
    assert marks == {"C1": (0, Quarter.LEFT), "D1": (1, Quarter.LEFT), "D2": (1, Quarter.DOWN), "R1": None}
    assert [one.polar for one in found.parts] == [True, True, True, False]


# --- what keeps parts out ------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_an_area_that_bars_footprints_is_a_part_that_stands() -> None:
    found = _problem(
        board(_resistor("R1", 10, 10), _keep_out((30, 20, 36, 24)), _keep_out((5, 30, 6, 31), footprints="allowed"))
    )
    assert found.references == ("R1", "")
    area = found.parts[1]
    assert (area.role, area.keep_out, area.at, area.size) == (PartRole.STANDS, True, (33, 22), (6, 4))
    assert area.courtyard == ((-3, -2, 3, 2),)
    assert (area.kind, area.plug, area.pads, area.copper, area.pad_box) == (None, None, (), (), None)
    assert (_part(found, "R1").keep_out, found.blocks) == (False, (None, None))


@pytest.mark.os_agnostic
def test_an_area_told_twice_is_one_and_one_with_a_corner_missing_leaves_it_free() -> None:
    corner = _keep_out((20, 20, 26, 24)).replace(
        pts((20, 20, 26, 24)), "(pts (xy 20 20) (xy 26 20) (xy 26 24) (xy 24 24) (xy 24 22) (xy 20 22))"
    )
    whole = _keep_out((20, 20, 26, 24))
    again = whole.replace(pts((20, 20, 26, 24)), "(pts (xy 26 20) (xy 26 24) (xy 20 24) (xy 20 20))")
    found = _problem(board(_resistor("R1", 10, 10), whole, again, corner))
    assert [area.courtyard for area in found.parts[1:]] == [((-3, -2, 1, 0), (1, -2, 3, 2)), ((-3, -2, 3, 2),)]


@pytest.mark.os_agnostic
def test_the_area_of_a_part_that_stands_keeps_others_out_that_of_one_that_moves_goes_with_it() -> None:
    def holding(item: str, box: tuple[float, float, float, float]) -> str:
        return item[: item.rindex(")")] + f" {_keep_out(box)})"

    inside = holding(_resistor("R1", 10, 10), (9, 9.5, 11, 10.5))
    text = board(inside, _resistor("R2", 20, 10), _locked(holding(_resistor("R3", 30, 10), (29, 9.5, 31, 10.5))))
    found = _problem(text)
    assert found.references == ("R1", "R2", "R3", "")
    assert _part(found, "R1").role is PartRole.FREE
    assert found.parts[3].at == (30, 10)


@pytest.mark.os_agnostic
def test_a_hole_is_told_by_its_part_and_by_its_middle() -> None:
    drilled = '(pad "" np_thru_hole circle (at 0.5 0) (size 3 3) (drill 3) (layers "*.Cu" "*.Mask"))'
    found = _problem(
        board(part("H1", 45, 5, drilled, fp_id="MountingHole:MountingHole_3.2mm"), _resistor("R1", 10, 10))
    )
    assert found.holes == ((45.5, 5),)
    assert [one.hole for one in found.parts] == [True, False]


@pytest.mark.os_agnostic
def test_a_via_that_stays_keeps_its_radius_and_the_widest_clearance_of_its_net() -> None:
    text = board(part("R1", 10, 10, *_pads("GND", "HV")), via(20, 20, "GND"), via(5, 6, "SIG"))
    views = {one.net: one for one in read_board(text).vias}
    wide = NetClearances(default=0.2, classes=(("High", 0.8),), patterns=(("High", "HV"),))
    request = replace(NOTHING, vias=(StandingVia(views["GND"]),), clearances=wide)
    # 0.3 mm of via and the 0.8 mm that HV wants
    assert _problem(text, request=request).vias == ((20, 20, 1.1),)
    assert _problem(text, request=replace(request, clearances=NetClearances())).vias == ((20, 20, 0.5),)
    both = replace(request, vias=(StandingVia(views["SIG"]), StandingVia(views["GND"])))
    assert [(x, y) for x, y, _ in _problem(text, request=both).vias] == [(5, 6), (20, 20)]


@pytest.mark.os_agnostic
def test_a_via_on_no_net_keeps_what_the_nets_of_the_board_want() -> None:
    text = board(part("R1", 10, 10, *_pads("HV", "HV")), via(20, 20, ""))
    wide = NetClearances(default=0.2, classes=(("High", 0.8),), patterns=(("High", "HV"),))
    (free,) = read_board(text).vias
    request = replace(NOTHING, vias=(StandingVia(free),), clearances=wide)
    assert _problem(text, request=request).vias == ((20, 20, 1.1),)
    assert _problem(board(via(20, 20, "")), request=request).vias == ((20, 20, 0.5),)


@pytest.mark.os_agnostic
def test_overhang_and_the_power_entry_come_from_the_roles() -> None:
    text = board(part("J1", 3, 10, *_pads(), fp_id=TERMINAL), _resistor("R1", 20, 10), _resistor("R2", 30, 10))
    found = _problem(text, GivenRoles(overhang=frozenset({"R1"}), power_entry=("J1", "R2", "R1")))
    assert [one.overhang for one in found.parts] == [False, True, False]
    assert _named(found, found.entry) == ["J1", "R2", "R1"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("x", [1.0, -10.0], ids=["over the edge", "outside"])
def test_a_part_over_the_edge_stands_and_is_of_no_kind(x: float) -> None:
    found = _problem(board(_resistor("R1", x, 10), _resistor("R2", 20, 10)))
    held, free = _part(found, "R1"), _part(found, "R2")
    assert (held.role, held.kind, held.pad_box, held.at) == (PartRole.STANDS, None, None, (x, 10))
    assert (free.role, free.kind) == (PartRole.FREE, 0)


@pytest.mark.os_agnostic
def test_a_part_that_moves_and_has_no_copper_keeps_no_room_to_the_edge() -> None:
    one = _part(_problem(board(part("X1", 10, 10), _resistor("R1", 20, 10))), "X1")
    assert (one.role, one.pad_box) == (PartRole.FREE, None)


# --- limits --------------------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_a_small_capacitor_keeps_its_way_to_the_pin_a_bulk_one_may_go_to_ten_mm() -> None:
    # the pin's right edge is at x 9; the supply pads' left edges are 1.5 mm left of the capacitors' middles
    found = _problem(
        board(
            ic("U1", 10, 10),
            cap("C1", 13, 10, "100n"),
            cap("C2", 16, 10, "47u"),
            cap("C3", 25, 10, "47u"),
        )
    )
    limits = {found.references[one.part]: (one.bulk, one.limit) for one in found.caps}
    assert limits == {"C1": (False, 2.5), "C2": (True, 10), "C3": (True, 14.5)}
    assert _named(found, {one.serves for one in found.caps}) == ["U1"]


@pytest.mark.os_agnostic
def test_a_capacitor_and_its_pin_are_told_by_boxes_and_the_round_of_their_corners() -> None:
    rounded = cap("C1", 13, 10, "100n").replace("smd rect", "smd roundrect", 1)
    (square,) = _problem(board(ic("U1", 10, 10), cap("C1", 13, 10, "100n"))).caps
    assert (square.pad, square.pin, square.round) == ((-1.5, -0.5, -0.5, 0.5), (-2, -0.5, -1, 0.5), 0)
    (one,) = _problem(board(ic("U1", 10, 10), rounded)).caps
    # corners of a quarter of the 1 mm side, drawn within 0.01 mm
    assert one.round == pytest.approx(0.25, abs=0.02)
    assert one.pad == pytest.approx((-1.5 + one.round, -0.5 + one.round, -0.5 - one.round, 0.5 - one.round), abs=1e-4)
    assert one.pin == square.pin


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("x", "room"), [(10, 1.51), (3.01, 1.51), (3.005, 1.505), (2.3, 0.8), (2, 0.5)])
def test_pads_keep_a_little_more_to_the_edge_than_the_lint_asks_or_what_they_have(x: float, room: float) -> None:
    edge = _part(_problem(board(_resistor("R1", x, 20))), "R1").pad_box
    assert edge is not None
    assert edge.room == room


@pytest.mark.os_agnostic
@pytest.mark.parametrize("side", [(48, 20), (20, 1.3), (20, 38.7)], ids=["right", "top", "bottom"])
def test_the_room_to_the_edge_is_that_of_the_nearest_side(side: tuple[float, float]) -> None:
    edge = _part(_problem(board(_resistor("R1", *side))), "R1").pad_box
    assert edge is not None
    assert edge.room == (0.5 if side[0] > 40 else 0.8)


@pytest.mark.os_agnostic
def test_what_heat_harms_keeps_ten_mm_from_what_is_hot_or_what_it_has() -> None:
    # courtyards are 4 mm wide, so parts 9 mm apart leave 5 mm
    text = board(
        _resistor("Q1", 10, 10),
        part("C1", 19, 10, *_pads(), fp_id=ELECTROLYTIC),
        part("C2", 40, 10, *_pads(), fp_id=ELECTROLYTIC),
        _resistor("R1", 10, 17),
        _resistor("R2", 14.5, 14),
    )
    given = GivenRoles(precision_analog=frozenset({"R1", "Q1"}), heat_sources=frozenset({"R2"}))
    found = _problem(text, given, RowRequest(hot=frozenset({"Q1"})))
    # Q1 is precise and hot, and hot wins; the roles' R2 is not asked
    limits = [(found.references[one.part], found.references[one.hot], one.limit) for one in found.heats]
    assert limits == [("C1", "Q1", 5), ("C2", "Q1", 10.01), ("R1", "Q1", 5)]


# --- blocks and rows -----------------------------------------------------------------------------


@pytest.mark.os_agnostic
def test_blocks_are_numbered_by_name_and_a_border_part_is_told_with_the_other_block() -> None:
    text = board(
        part("R1", 10, 10, *_pads("A", "B"), sheet="zulu"),
        part("R2", 20, 10, *_pads("B", "C"), sheet="alpha"),
        part("R3", 30, 10, *_pads("D", "E"), sheet="alpha"),
        _resistor("R4", 40, 10),
    )
    found = _problem(text, GivenRoles(blocks={"R1": "zulu", "R2": "alpha", "R3": "alpha", "R4": ""}))
    assert found.blocks == (1, 0, 0, None)
    # a net of its own makes a part a border part of its own block too
    assert set(found.borders) == {(0, 0), (0, 1), (1, 0), (1, 1), (2, 0)}


@pytest.mark.os_agnostic
def test_named_rows_are_told_by_number_and_all_other_parts_stay_free() -> None:
    text = board(*(_resistor(f"R{n}", 6 * n, 10) for n in range(1, 6)))
    found = _problem(text, request=replace(NOTHING, rows=(("R4", "R2"), ("R1",))))
    assert found.rows == ((3, 1), (0,))
    assert {one.role for one in found.parts} == {PartRole.FREE}


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("rows", "words"),
    [
        (((),), "a row names no part"),
        ((("R1", "R9"),), "R9: it is not on the board"),
        ((("R1", "R1"),), "R1: it is named twice"),
        ((("R1",), ("R2", "R1")), "R1: it is named twice"),
        ((("R1", "R3"),), "R3: it stays where it is (locked)"),
        ((("R1", "C1"),), "C1: it stands at the pin it decouples and joins no row"),
    ],
)
def test_a_row_that_cannot_be_is_refused(rows: tuple[tuple[str, ...], ...], words: str) -> None:
    text = board(
        _resistor("R1", 10, 30),
        _resistor("R2", 20, 30),
        _locked(_resistor("R3", 30, 30)),
        ic("U1", 10, 10),
        cap("C1", 15, 10, "100n"),
    )
    reason, said = _refused(text, replace(NOTHING, rows=rows))
    assert (reason, words in said) == (RowProblemReason.BAD_ROW, True), said


# --- boards that are refused ---------------------------------------------------------------------


def _edges(*corners: tuple[float, float]) -> str:
    return " ".join(
        f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "Edge.Cuts"))'
        for a, b in zip(corners, (*corners[1:], corners[0]), strict=True)
    )


@pytest.mark.os_agnostic
def test_a_board_without_a_closed_outline_is_refused() -> None:
    bare = board(_resistor("R1", 10, 10)).replace(OUTLINE, "")
    assert _refused(bare)[0] is RowProblemReason.NO_OUTLINE
    gap = board(_resistor("R1", 10, 10), '(gr_line (start 5 5) (end 9 5) (layer "Edge.Cuts"))')
    assert _refused(gap)[0] is RowProblemReason.NO_OUTLINE


@pytest.mark.os_agnostic
@pytest.mark.parametrize("cut", [False, True], ids=["a corner missing", "a slot cut out"])
def test_an_outline_with_more_than_two_percent_missing_is_refused(cut: bool) -> None:
    def shaped(side: float) -> str:
        """The 50 x 40 mm board, 2000 mm2, with 10 mm times ``side`` missing."""
        whole = _resistor("R1", 10, 10)
        if cut:
            return board(whole, f'(gr_rect (start 30 20) (end 40 {20 + side}) (layer "Edge.Cuts"))')
        corner = _edges((0, 0), (50, 0), (50, 40 - side), (40, 40 - side), (40, 40), (0, 40))
        return board(whole).replace(OUTLINE, corner)

    assert _problem(shaped(3.9)).board == (0, 0, 50, 40)
    reason, said = _refused(shaped(4.2))
    assert reason is RowProblemReason.NOT_A_RECTANGLE
    assert "2.1 %" in said


def _many(count: int, *, locked: int = 0) -> str:
    parts = [_resistor(f"R{n}", 5, 5) for n in range(count)]
    return board(*(_locked(one) if n < locked else one for n, one in enumerate(parts)))


@pytest.mark.os_agnostic
def test_more_parts_than_the_engine_takes_are_refused_with_number_and_limit() -> None:
    area = _keep_out((30, 20, 36, 24))
    full = _many(MOST_PARTS - 1, locked=MOST_PARTS - 1)
    assert len(_problem(full.rstrip()[:-1] + area + ")").parts) == MOST_PARTS
    reason, said = _refused(_many(MOST_PARTS, locked=MOST_PARTS).rstrip()[:-1] + area + ")")
    assert reason is RowProblemReason.TOO_MANY_PARTS
    assert "401" in said
    assert "400" in said


@pytest.mark.os_agnostic
def test_more_moving_parts_than_a_list_of_moves_holds_are_refused_with_number_and_limit() -> None:
    assert len(_problem(_many(MOST_MOVING + 1, locked=1)).parts) == MOST_MOVING + 1
    reason, said = _refused(_many(MOST_MOVING + 1))
    assert reason is RowProblemReason.TOO_MANY_MOVING
    assert "257" in said
    assert "256" in said


@pytest.mark.os_agnostic
def test_two_moving_parts_of_one_reference_are_refused_unless_fixed() -> None:
    text = board(_resistor("R1", 10, 10), _resistor("R1", 20, 10), _resistor("R2", 30, 10))
    reason, said = _refused(text)
    assert reason is RowProblemReason.SHARED_REFERENCE
    assert "R1" in said
    assert _problem(text, request=replace(NOTHING, fixed=frozenset({"R1"}))).references == ("R1", "R1", "R2")


# --- the THT fixture -----------------------------------------------------------------------------


def tht_problem() -> RowProblem:
    """The problem of the frozen THT board with U1's cooling copper laid, the roles read as the commands read them."""
    text = cooled_tht_board()
    view = read_board(text)
    netlist = parse_netlist((FROZEN_BOARD_DIR / "pwm_attiny_tht.net").read_text(encoding="utf-8"))
    given = GivenRoles(precision_analog=frozenset({"U4"}), overhang=frozenset({"RV1"}), power_entry=("J1", "F1", "D1"))
    roles = derive_roles(view, netlist=netlist, given=given)
    return row_problem(view, roles, RowRequest(hot=heat_parts(text, view, roles.heat_sources)))


@pytest.mark.os_agnostic
def test_the_frozen_board_gives_its_own_numbers() -> None:
    found = tht_problem()
    listed = dict(zip(found.references, found.parts, strict=True))
    assert (found.board, len(found.parts)) == ((0, 0, 72, 74), 49)
    standing = {ref for ref, one in listed.items() if one.role is PartRole.STANDS}
    assert standing == {"", "H1", "H2", "H3", "H4", "J1", "J2", "J3", "J4", "NT1", "RV1", "U1", "U2", "U3"}
    assert {ref for ref, one in listed.items() if one.role is PartRole.ALONE} == {"C2", "C4", "C7", "C8"}
    limits = [(found.references[one.part], found.references[one.serves], one.limit) for one in found.caps]
    assert limits == [
        ("C1", "U1", 10),
        ("C10", "U1", 10),
        ("C2", "U1", 4.6985),
        ("C3", "U1", 10),
        ("C4", "U1", 1.6155),
        ("C7", "U2", 1.985),
        ("C8", "U3", 15.1021),
        ("C9", "U1", 10),
    ]
    assert [(found.references[one.part], one.limit) for one in found.heats] == [("C1", 4.232), ("U4", 8.7)]
    assert [ref for ref, one in listed.items() if one.header] == ["J5", "JP1", "JP2"]
    assert {ref: one.pad_box.room for ref, one in listed.items() if one.pad_box and one.pad_box.room < 1.51} == {
        "J5": 1.285
    }
    assert [one.at for one in found.parts if one.keep_out] == [(26.07, 1.395), (35.42, 1.395)]
    assert [ref for ref, one in listed.items() if len(one.courtyard) > 1] == ["RV1"]
