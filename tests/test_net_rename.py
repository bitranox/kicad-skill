"""Renaming one net in a board file: only the net-name atoms change, every other byte stays as written."""

from __future__ import annotations

import pytest

from kicad_skill.domain.net_rename import NetRenameError, rename_net

BOARD = (
    "(kicad_pcb\n"
    "\t(version 20260206)\n"
    '\t(footprint "R"\n'
    '\t\t(property "Reference" "R1" (at 0 0 0))\n'
    '\t\t(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "RESET") (uuid "p1"))\n'
    '\t\t(pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net "GND") (uuid "p2"))\n'
    "\t)\n"
    '\t(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "RESET") (uuid "s1"))\n'
    '\t(via (at 5 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "RESET") (uuid "v1"))\n'
    '\t(zone (net "GND") (layer "F.Cu") (uuid "z1"))\n'
    '\t(gr_text "(net \\"RESET\\")" (at 1 1) (layer "F.SilkS"))\n'
    ")\n"
)


def test_every_pad_track_and_via_of_the_net_is_renamed_and_nothing_else_changes() -> None:
    renamed = rename_net(BOARD, "RESET", "~{RESET}")
    assert renamed.count == 3
    assert renamed.text == BOARD.replace('(net "RESET")', '(net "~{RESET}")')
    assert '(gr_text "(net \\"RESET\\")"' in renamed.text  # a string that only looks like a net is text


def test_a_name_is_matched_and_written_the_way_kicad_shows_it() -> None:
    board = BOARD.replace('(net "GND")', '(net "A{slash}B")')
    renamed = rename_net(board, "A/B", "C/D")
    assert renamed.count == 2
    assert '(net "C{slash}D")' in renamed.text
    assert "A{slash}B" not in renamed.text


def _kicad_9(board: str) -> str:
    """KiCad 9's form: a net table, pads naming number and name, tracks and vias the number only."""
    table = '\t(version 20241229)\n\t(net 0 "")\n\t(net 3 "RESET")\n\t(net 7 "3")\n'
    board = board.replace("\t(version 20260206)\n", table)
    board = board.replace(
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "RESET")',
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 3 "RESET")',
    )
    return board.replace('(net "RESET")', "(net 3)")


def test_a_kicad_9_net_table_entry_and_pads_are_renamed_and_tracks_keep_their_number() -> None:
    board = _kicad_9(BOARD)
    renamed = rename_net(board, "RESET", "NRST")
    assert renamed.count == 2
    assert renamed.text == board.replace('(net 3 "RESET")', '(net 3 "NRST")')


def test_a_net_named_like_a_number_is_not_confused_with_a_tracks_net_number() -> None:
    board = _kicad_9(BOARD)
    renamed = rename_net(board, "3", "THREE")
    assert renamed.count == 1  # only the table entry (net 7 "3"); the tracks' (net 3) are net RESET
    assert renamed.text == board.replace('(net 7 "3")', '(net 7 "THREE")')


def test_a_net_the_board_does_not_carry_is_refused() -> None:
    with pytest.raises(NetRenameError, match="no net RST"):
        rename_net(BOARD, "RST", "NRST")


def test_a_new_name_the_board_already_carries_is_refused_since_it_would_join_two_nets() -> None:
    with pytest.raises(NetRenameError, match="already carries a net GND"):
        rename_net(BOARD, "RESET", "GND")


@pytest.mark.parametrize("new", ["", "RESET"])
def test_an_empty_or_unchanged_name_is_refused(new: str) -> None:
    with pytest.raises(NetRenameError):
        rename_net(BOARD, "RESET", new)


def test_an_empty_old_name_is_refused_since_kicad_9s_net_0_means_no_net() -> None:
    with pytest.raises(NetRenameError, match="old net name is empty"):
        rename_net(_kicad_9(BOARD), "", "X")


def test_a_text_that_is_not_a_whole_board_is_refused() -> None:
    with pytest.raises(NetRenameError, match="does not parse whole"):
        rename_net(BOARD[:-3], "RESET", "NRST")
