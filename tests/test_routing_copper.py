"""Which nets' copper (tracks, arcs, vias) differs between two versions of a board, read from the file alone."""

from __future__ import annotations

import pytest

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.routing.copper import changed_nets, net_copper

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
