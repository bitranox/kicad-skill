"""The nets a router run acts on, told from its arguments and the board; ``test_scope_nets_e2e.py`` asks the router."""

from __future__ import annotations

import pytest

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.routing.raw_names import exact_name
from kicad_skill.domain.routing.scope_nets import run_nets, without_nets

pytestmark = pytest.mark.os_agnostic


def _part(ref: str, *nets: str, extra: str = "") -> str:
    pads = " ".join(f'(pad "{at}" smd rect (net "{net}"))' for at, net in enumerate(nets, 1))
    return f'(footprint "x" {extra} (property "Reference" "{ref}") {pads})'


def _tracks(*nets: str) -> str:
    return " ".join(f'(segment (net "{net}"))' for net in nets)


def _board(*items: str) -> str:
    return f"(kicad_pcb {' '.join(items)})"


#: An unconnected net on two pads of one part, which the router joins, and one on a single pad, which it does not.
_SHIELD = "unconnected-(J1-SH-Pad1)"
BOARD = _board(
    _part("R1", "+5V", "A"), _part("R10", "B", "GND"), _part("J1", _SHIELD, _SHIELD, "unconnected-(J1-Pad3)")
)


@pytest.mark.parametrize(
    ("args", "nets"),
    [
        (("--nets", "*", "--undo"), {"+5V", "A", "B", "GND", _SHIELD}),
        (("--undo",), {"+5V", "A", "B", "GND", _SHIELD}),
        (("--nets", "unconnected-(J1-Pad3)"), {"unconnected-(J1-Pad3)"}),
        (("--nets", "unconnected-*"), {_SHIELD}),
        (("--nets", "NOPE", "A"), {"A"}),
        (("--nets", "NOPE"), set[str]()),
        (("--nets", "*", "!B", "B"), {"+5V", "A", "GND", _SHIELD}),
        (("--nets", "a"), set[str]()),
        (("--component", "r1"), {"A"}),
        (("--component", "R1*"), {"A", "B"}),
        (("--component", "R1", "--nets", "+5V", "B"), {"+5V"}),
        (("--component", "J1"), set[str]()),
        (("--component", "R2"), set[str]()),
    ],
)
def test_a_scope_stands_for_the_nets_the_router_would_pick(args: tuple[str, ...], nets: set[str]) -> None:
    assert run_nets(args, BOARD) == nets


def test_a_name_without_a_sheet_path_stands_for_the_nets_that_end_in_it() -> None:
    board = _board(_tracks("/x/AIN_V", "/y/AIN_V", "/x/AIN_V_REF", "AIN_I"))
    assert run_nets(("--nets", "AIN_V"), board) == {"/x/AIN_V", "/y/AIN_V"}
    assert run_nets(("--nets", "/x/AIN_V"), board) == {"/x/AIN_V"}


def test_a_name_with_brackets_that_names_a_net_is_no_pattern() -> None:
    assert run_nets(("--nets", "D[3]"), _board(_tracks("D[3]", "D3"))) == {"D[3]"}
    assert run_nets(("--nets", "D[3]"), _board(_tracks("D3"))) == {"D3"}


@pytest.mark.parametrize(
    "extra", ["(duplicate_pad_numbers_are_jumpers yes)", '(jumper_pad_groups ("1" "2"))', "(jumper_pad_groups)"]
)
def test_a_double_pad_the_part_joins_itself_is_no_net_to_route(extra: str) -> None:
    pads = " ".join(f'(pad "{number}" smd rect (net "{_SHIELD}"))' for number in ("12" if "groups" in extra else "11"))
    board = _board(f'(footprint "x" {extra} (property "Reference" "J1") {pads})')
    assert run_nets(("--nets", "*"), board) == ({_SHIELD} if extra == "(jumper_pad_groups)" else set())


def test_one_automatic_name_on_two_parts_is_no_net_to_route() -> None:
    board = _board(_part("J1", _SHIELD, _SHIELD), _part("J2", _SHIELD))
    assert run_nets(("--nets", "*"), board) == set()


def test_a_shown_name_stands_for_the_net_the_file_escapes() -> None:
    board = _board(_tracks("/a{slash}b", "/a/b", "b"))
    assert run_nets(("--nets", "/a/b"), board) == {"/a{slash}b", "/a/b"}


def test_a_kicad_9_board_names_its_nets_in_a_table() -> None:
    part = '(footprint "x" (property "Reference" "R1") (pad "1" (net 2 "B")))'
    board = _board('(net 0 "") (net 1 "A") (net 2 "B")', part)
    assert run_nets(("--component", "R1"), board) == {"B"}
    assert run_nets(("--nets", "*"), board) == {"A", "B"}


def test_a_text_that_is_no_board_is_refused() -> None:
    with pytest.raises(BoardFileError):
        run_nets(("--nets", "*"), "(kicad_pcb")


#: Names a pattern could take for others: a namesake on a sheet, a bracket, a leading dash, exclamation mark or star.
_ODD = ("A", "/x/A", "D3", "D[3]", "-5V", "!A", "A*", "/x/A{slash}B", "A{slash}B", "+", "]", "B", "-", "^")


@pytest.mark.parametrize("left_out", _ODD)
def test_leaving_a_net_out_takes_that_net_out_of_every_scope_and_no_other(left_out: str) -> None:
    board = _board(_part("R1", *_ODD), _tracks(*_ODD))
    others = set(_ODD) - {left_out}
    for args in (("--nets", "*", "--undo"), ("--track-width", "0.3"), ("--component", "R1", "--nets", "*")):
        assert run_nets(without_nets(args, board, [left_out]), board) == others, args
    assert run_nets(("--nets", exact_name(left_out)), board) == {left_out}


def test_parts_whose_net_is_left_out_get_their_other_nets_named_and_no_power_net() -> None:
    board = _board(_part("R1", "A", "/x/B", "+5V", "C"), _tracks("B"))
    args = ("--component", "R1", "--track-width", "0.5")
    given = without_nets(args, board, ["A"])
    assert sorted(given) == sorted(("--component", "R1", "--nets", "/x/B", "C", "!A", "--track-width", "0.5"))
    assert run_nets(given, board) == {"/x/B", "C"}


def test_a_run_keeps_its_own_names_beside_what_is_left_out() -> None:
    board = _board(_tracks("A", "B", "C"))
    assert without_nets(("--nets", "A", "NOPE", "B", "--undo"), board, ["B", "C"]) == (
        *("--nets", "A", "NOPE", "B", "!B"),
        "--undo",
    )


def test_a_run_that_acts_on_none_of_them_stays_and_one_that_acts_on_nothing_else_goes() -> None:
    board = _board(_tracks("A", "B"))
    args = ("--nets", "A", "NOPE", "--undo")
    assert without_nets(args, board, ["B"]) == args
    assert without_nets(args, board, ["A"]) == ()
