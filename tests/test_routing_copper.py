"""Which nets' copper (tracks, arcs, vias) differs between two versions of a board, read from the file alone."""

from __future__ import annotations

import re

import pytest

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.routing.copper import changed_nets, net_copper, without_copper
from kicad_skill.domain.sexpr import unescape_string

BOARD = """(kicad_pcb
	(version 20260206)
	(segment (start 0 0) (end 10 0) (width 0.4) (layer "F.Cu") (net "A") (uuid "u1"))
	(segment (start 10 0) (end 10 5) (width 0.4) (layer "F.Cu") (net "A") (uuid "u2"))
	(arc (start 0 0) (mid 1 1) (end 2 0) (width 0.6) (layer "B.Cu") (net "B") (uuid "u3"))
	(via (at 10 5) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "A") (uuid "u4"))
	(segment (start 3 3) (end 3 7) (width 0.25) (layer "B.Cu") (net "C") (uuid "u5"))
)"""


def test_each_nets_tracks_vias_widths_and_length_are_read() -> None:
    copper = net_copper(BOARD)
    assert set(copper) == {"A", "B", "C"}
    a = copper["A"]
    assert (a.tracks, a.vias) == (2, 1)
    assert a.widths == (0.4,)
    assert a.length_mm == pytest.approx(15.0)
    assert copper["B"].tracks == 1
    assert copper["B"].length_mm == pytest.approx(3.14159, abs=1e-4)  # a half circle of radius 1


def test_new_uuids_and_reversed_segments_are_the_same_copper() -> None:
    redrawn = BOARD.replace('"u1"', '"x1"').replace("(start 0 0) (end 10 0)", "(start 10 0) (end 0 0)")
    assert changed_nets(net_copper(BOARD), net_copper(redrawn)) == ()


def test_a_wider_track_a_removed_via_and_a_new_net_are_changes() -> None:
    after = (
        BOARD.replace("(width 0.25)", "(width 0.5)")
        .replace('(via (at 10 5) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "A") (uuid "u4"))', "")
        .replace("\n)", '\n\t(segment (start 1 1) (end 2 2) (width 0.3) (layer "F.Cu") (net "D") (uuid "u6"))\n)')
    )
    assert changed_nets(net_copper(BOARD), net_copper(after)) == ("A", "C", "D")


def test_copper_deleted_from_a_net_is_a_change_of_that_net() -> None:
    after = BOARD.replace('(arc (start 0 0) (mid 1 1) (end 2 0) (width 0.6) (layer "B.Cu") (net "B") (uuid "u3"))', "")
    assert changed_nets(net_copper(BOARD), net_copper(after)) == ("B",)


def test_kicad_9_numbered_nets_are_named_from_the_net_table() -> None:
    board = '(kicad_pcb (net 0 "") (net 3 "GND") (segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net 3)))'
    assert list(net_copper(board)) == ["GND"]


def test_a_truncated_board_is_refused() -> None:
    with pytest.raises(BoardFileError, match="does not parse whole"):
        net_copper(BOARD[:-3])


def test_without_copper_takes_the_named_nets_tracks_and_arcs_and_keeps_their_vias() -> None:
    stripped = without_copper(BOARD, nets={"A", "B"})
    assert (stripped.tracks, stripped.vias) == (2 + 1, 0)
    copper = net_copper(stripped.text)
    assert set(copper) == {"A", "C"}
    assert (copper["A"].tracks, copper["A"].vias) == (0, 1)
    assert copper["C"] == net_copper(BOARD)["C"]


def test_without_copper_takes_a_via_only_by_its_uuid() -> None:
    stripped = without_copper(BOARD, nets=set(), vias={"u4", "u5"})
    assert (stripped.tracks, stripped.vias) == (0, 1)
    assert (
        net_copper(stripped.text)["A"]
        == net_copper(
            BOARD.replace('\t(via (at 10 5) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "A") (uuid "u4"))\n', "")
        )["A"]
    )
    assert "u5" in stripped.text  # a track's uuid names no via


def test_without_copper_reads_kicad_9_numbered_nets() -> None:
    old = BOARD.replace("(version 20260206)", '(version 20241229)\n\t(net 0 "")\n\t(net 1 "A")\n\t(net 2 "C")')
    old = old.replace('(net "A")', "(net 1)").replace('(net "C")', '(net 2 "C")')
    stripped = without_copper(old, nets={"A"})
    assert stripped.tracks == 2
    assert set(net_copper(stripped.text)) == {"A", "B", "C"}
    assert net_copper(stripped.text)["A"].tracks == 0


def test_without_copper_changes_nothing_else_and_refuses_what_is_no_board() -> None:
    assert without_copper(BOARD, nets={"Z"}).text == BOARD
    with pytest.raises(BoardFileError):
        without_copper("(kicad_sch)", nets={"A"})


def test_without_copper_takes_a_pad_off_its_net_by_the_pads_uuid() -> None:
    board = BOARD.replace(
        "\t(via ",
        '\t(footprint "R" (layer "F.Cu") (at 0 0) (uuid "f1")\n'
        '\t\t(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "A") (uuid "p1"))\n'
        '\t\t(pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net "A") (uuid "p2")))\n\t(via ',
        1,
    )
    stripped = without_copper(board, nets=set(), pads={"p1", "u4"})
    assert '(net "A") (uuid "p1")' not in stripped.text
    assert re.search(r'\(layers "F.Cu"\)\s+\(uuid "p1"\)', stripped.text)
    assert '(net "A") (uuid "p2")' in stripped.text
    assert stripped.text.count('(net "A")') == board.count('(net "A")') - 1  # a via's uuid names no pad


@pytest.mark.parametrize("written", ["PWR{slash}GND", "/a/PWR{slash}GND", "GND"])
def test_without_copper_knows_a_net_by_the_name_kicad_shows(written: str) -> None:
    board = f'(kicad_pcb (segment (net "{written}")) (arc (net "{written}")) (segment (net "B")))'
    stripped = without_copper(board, nets={unescape_string(written)})
    assert (stripped.tracks, stripped.text) == (2, '(kicad_pcb   (segment (net "B")))')
