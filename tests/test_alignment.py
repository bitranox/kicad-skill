"""How calm a placement looks: lines, kinds, turns, gaps, on boards of a few parts, each 2 x 1 mm."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad

from kicad_skill.domain.pcb.alignment import alignment_figure
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.alignment import AlignmentFigure

_HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"


def _part(
    ref: str, x: float, y: float, *, turn: float = 0, fp_id: str = "Lib:X", nets: str = "AB", back: bool = False
) -> str:
    """A part of two pads, pad 1 at the left on the first of ``nets`` when it is not turned."""
    layer = "B.Cu" if back else "F.Cu"
    pads = " ".join((pad("1", -0.7, 0, nets[0], w=0.5, h=0.5), pad("2", 0.7, 0, nets[1], w=0.5, h=0.5)))
    return (
        f'(footprint "{fp_id}" (layer "{layer}") (at {x} {y} {turn}) (property "Reference" "{ref}" (at 0 -2))'
        f' (attr smd) (fp_rect (start -1 -0.5) (end 1 0.5) (layer "{layer[0]}.CrtYd")) {pads.replace("F.Cu", layer)})'
    )


def _figure(*parts: str, hot: tuple[str, ...] = ()) -> AlignmentFigure:
    geometry = read_board(board(*parts))
    return alignment_figure(geometry, derive_roles(geometry), hot)


def _row(*xs: float) -> list[str]:
    return [_part(f"R{n}", x, 10) for n, x in enumerate(xs, 1)]


# --- lines ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("off", "lines"), [(0.0, 1), (0.1, 1), (0.11, 2)])
def test_a_part_is_in_line_within_a_tenth_of_a_millimetre(off: float, lines: int) -> None:
    assert _figure(_part("R1", 10, 10), _part("R2", 14, 10 + off)).lines == lines


@pytest.mark.parametrize(("x", "rows"), [(17.0, (("R1", "R2"),)), (17.01, ())])
def test_neighbours_of_a_row_are_at_most_five_millimetres_apart(x: float, rows: tuple[tuple[str, str], ...]) -> None:
    figure = _figure(*_row(10, x))
    assert figure.rows == rows
    assert figure.alone == (() if rows else ("R1", "R2"))


def test_an_upright_line_is_one_and_names_its_parts_from_the_top() -> None:
    figure = _figure(_part("R1", 10, 20), _part("R2", 10, 16), _part("C1", 30, 5))
    assert (figure.rows, figure.alone, figure.total) == ((("R2", "R1"),), ("C1",), 2)


def test_the_line_that_holds_most_is_taken_first_and_level_before_upright() -> None:
    # R1 lies in a row of three and in a column of two; the parts of the square lie in one of each.
    figure = _figure(*_row(10, 14, 18), _part("U1", 10, 13))
    assert figure.rows == (("R1", "R2", "R3"),)
    assert figure.alone == ("U1",)
    square = _figure(_part("A1", 10, 10), _part("B1", 14, 10), _part("C1", 10, 14), _part("D1", 14, 14))
    assert square.rows == (("C1", "D1"), ("A1", "B1"))


# --- what stands out -----------------------------------------------------------------------------


def test_each_kind_costs_the_lines_it_takes_beyond_one() -> None:
    parted = _figure(_part("R1", 5, 5), _part("C1", 9, 5), _part("R2", 5, 20), _part("C2", 9, 20))
    assert (parted.lines, parted.more_lines, parted.total) == (2, 2, 4)
    together = _figure(_part("R1", 5, 5), _part("R2", 9, 5), _part("C1", 5, 20), _part("C2", 9, 20))
    assert (together.lines, together.more_lines, together.total) == (2, 0, 2)


def test_parts_turned_otherwise_than_most_of_their_kind_are_named() -> None:
    figure = _figure(*_row(5, 9), _part("R3", 12.5, 10, turn=90), _part("C1", 17, 10, turn=90))
    assert figure.turned == ("R3",)
    assert figure.total == figure.lines + 1


def test_a_half_turn_counts_only_where_it_can_be_seen() -> None:
    plain = _figure(*_row(5, 9), _part("R3", 13, 10, turn=180))
    diodes = _figure(_part("D1", 5, 10), _part("D2", 9, 10), _part("D3", 13, 10, turn=180))
    assert (plain.turned, diodes.turned) == ((), ("D3",))


def test_of_two_turns_as_common_the_smaller_is_the_usual_one() -> None:
    assert _figure(_part("R1", 5, 10, turn=90), _part("R2", 9, 10)).turned == ("R1",)


@pytest.mark.parametrize(("x", "uneven"), [(16.25, ()), (16.26, (("R1", "R2", "R3"),))])
def test_gaps_of_a_row_are_even_within_a_quarter_millimetre(x: float, uneven: tuple[tuple[str, ...], ...]) -> None:
    figure = _figure(*_row(10, 13, x))
    assert figure.uneven == uneven
    assert figure.total == 1 + len(uneven)


def test_gaps_are_compared_among_parts_of_one_kind_only() -> None:
    assert _figure(_part("R1", 10, 10), _part("C1", 13, 10), _part("R2", 18, 10)).uneven == ()


# --- told, not counted ---------------------------------------------------------------------------


def test_neighbours_with_a_net_on_opposite_sides_are_told_and_not_counted() -> None:
    against = _figure(_part("R1", 10, 10, nets="AB"), _part("R2", 14, 10, nets="CA"))
    alike = _figure(_part("R1", 10, 10, nets="AB"), _part("R2", 14, 10, nets="AC"))
    other = _figure(_part("R1", 10, 10, nets="AB"), _part("C1", 14, 10, nets="CA", fp_id="Lib:Y"))
    assert (against.opposed, alike.opposed, other.opposed) == ((("R1", "R2"),), (), ())
    assert against.total == alike.total == 1


def test_a_polar_part_that_looks_another_way_than_its_row_is_told_and_not_counted() -> None:
    # The LED is a kind of its own, but its letters are D as well; the capacitor's are not.
    row = [_part("D1", 10, 10), _part("D2", 14, 10), _part("D3", 18, 10, turn=180, fp_id="Lib:LED")]
    figure = _figure(*row, _part("C1", 22, 10, turn=180, fp_id="Lib:CP_Elec"))
    assert figure.looks_away == ("D3",)
    assert (figure.turned, figure.total) == ((), 1)


# --- who counts ----------------------------------------------------------------------------------


def test_parts_that_stand_for_what_they_are_do_not_count() -> None:
    row = _row(10, 14)
    hole = _part("H1", 30, 5, fp_id="MountingHole:MountingHole_3.2mm")
    assert _figure(*row, hole, _part("Q1", 30, 20), _part("C1", 40, 30, back=True), hot=("Q1",)) == _figure(*row)
    assert _figure(*row, _part("Q1", 30, 20)).alone == ("Q1",)


def test_a_locked_part_counts() -> None:
    locked = _part("R3", 30, 20).replace("(attr smd)", "(locked yes) (attr smd)")
    assert _figure(*_row(10, 14), locked).alone == ("R3",)


def test_a_bulk_capacitor_is_a_kind_of_its_own() -> None:
    geometry = read_board(board(_part("C1", 10, 10), _part("C2", 30, 20)))
    roles = derive_roles(geometry)
    assert alignment_figure(geometry, roles, ()).more_lines == 1
    ic = board(
        _part("C1", 10, 10, nets="VG").replace("(attr smd)", '(property "Value" "100n") (attr smd)'),
        _part("C2", 30, 20, nets="VG").replace("(attr smd)", '(property "Value" "47u") (attr smd)'),
        _part("U1", 20, 30, nets="VG").replace('(net "V")', '(net "V") (pintype "power_in")'),
    ).replace('"G"', '"GND"')
    served = read_board(ic)
    bulk = derive_roles(served)
    assert [(dec.capacitor, dec.bulk) for dec in bulk.decoupling] == [("C1", False), ("C2", True)]
    assert alignment_figure(served, bulk, ()).more_lines == 0


def test_parts_of_one_reference_are_told_apart() -> None:
    figure = _figure(_part("R1", 10, 10), _part("R1", 14, 10), _part("", 30, 20))
    assert figure.rows == (("R1 at (10, 10)", "R1 at (14, 10)"),)
    assert figure.alone == ("part without a name at (30, 20)",)


def test_a_board_with_no_part_that_counts_has_the_figure_nought() -> None:
    assert _figure().total == 0
    assert _figure(_part("H1", 5, 5, fp_id="MountingHole:MountingHole_3.2mm")).total == 0
    assert _figure(_part("R1", 5, 5)).total == 1


def test_the_order_in_the_file_changes_nothing() -> None:
    parts = [
        *(_part(f"R{n}", 5 + 4 * (n % 3), 5 + 4 * (n // 3), turn=90 * (n % 2)) for n in range(1, 9)),
        *(_part(f"D{n}", 25 + 3.3 * n, 5 + n % 2) for n in range(1, 5)),
        _part("J1", 20, 30, fp_id=_HEADER),
    ]
    geometry = read_board(board(*parts))
    turned = replace(geometry, footprints=geometry.footprints[::-1])
    roles = derive_roles(geometry, given=GivenRoles())
    assert alignment_figure(geometry, roles, ()) == alignment_figure(turned, roles, ())
    assert alignment_figure(geometry, roles, ()).total > 5


# --- over the edge -------------------------------------------------------------------------------


@pytest.mark.parametrize("lock", ["", "(locked yes) "], ids=["loose", "locked"])
def test_a_part_over_the_edge_counts_in_no_line_as_one_the_roles_name(lock: str) -> None:
    """No row can hold it, so it is no fault of the placement; a lock does not hide what it is."""
    over = _part("R9", 0.5, 30).replace('(layer "F.Cu") ', f'(layer "F.Cu") {lock}', 1)
    geometry = read_board(board(*_row(10, 14), over))
    named = derive_roles(geometry, given=GivenRoles(overhang=frozenset({"R9"})))
    figure = alignment_figure(geometry, derive_roles(geometry), ())
    assert (figure.rows, figure.alone, figure.total) == ((("R1", "R2"),), (), 1)
    assert figure == alignment_figure(geometry, named, ())
