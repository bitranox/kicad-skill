"""``board round-bends`` against KiCad: arcs written when the DRC stays as good, nothing written when it does not.

Net S joins R2.2 (35.16, 22) to R4.1 (40, 40) on the ring board; the tests draw it with a square corner at (40, 22).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, ring_board
from test_board_draw_kicad import NETS

from kicad_skill.adapters.operations.board_round import RoundData, round_board_bends
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints


def _segment(x0: float, y0: float, x1: float, y1: float, *, net: str = "S", width: float = 0.3) -> str:
    return f'\t(segment (start {x0} {y0}) (end {x1} {y1}) (width {width}) (layer "F.Cu") (net "{net}"))\n'


def _routed(path: Path, *more: str) -> Path:
    board = ring_board(path, nets=NETS)
    corner = (_segment(35.16, 22, 40, 22), _segment(40, 22, 40, 40))
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [*corner, *more]), encoding="utf-8")
    return board


def test_a_square_corner_is_written_as_an_arc_and_the_board_stays_connected(tmp_path: Path) -> None:
    board = _routed(tmp_path / "p.kicad_pcb")
    outcome = round_board_bends(board)
    data = outcome.data
    assert isinstance(data, RoundData)
    assert (outcome.answer.value, data.arcs, data.left, data.not_written) == ("yes", 1, [], "")
    assert data.after is not None and data.write is not None
    assert (data.after.unconnected, data.after.errors) == (data.before.unconnected, data.before.errors)
    (arc,) = [t for t in read_board(board.read_text(encoding="utf-8")).tracks if t.is_arc]
    assert (arc.net, arc.width) == ("S", 0.3)


def test_a_board_with_no_bend_left_answers_yes_and_is_not_written_again(tmp_path: Path) -> None:
    board = _routed(tmp_path / "p.kicad_pcb")
    assert round_board_bends(board).answer.value == "yes"
    before = board.read_bytes()
    again = round_board_bends(board)
    assert isinstance(again.data, RoundData)
    assert (again.answer.value, again.data.not_written) == ("yes", "the board has no angular bend")
    assert (again.data.write, board.read_bytes()) == (None, before)


def test_arcs_that_break_a_custom_rule_of_the_board_are_not_written(tmp_path: Path) -> None:
    # 0.3 mm from the square corner's tracks, nearer to the arc: the rule's 0.28 mm is in no net class, so only
    # KiCad's check of the result sees it
    board = _routed(tmp_path / "p.kicad_pcb", _segment(39.4, 22.6, 39.39, 22.61, net="A"))
    board.with_suffix(".kicad_dru").write_text(
        '(version 1)\n(rule "wide"\n  (constraint clearance (min 0.28mm)))\n', encoding="utf-8"
    )
    before = board.read_bytes()
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData)
    assert outcome.data.after is not None
    assert outcome.data.after.errors > outcome.data.before.errors
    assert (outcome.answer.value, outcome.data.write, board.read_bytes()) == ("no", None, before)
    assert outcome.data.not_written.startswith("the arcs leave ")


def test_a_corner_no_arc_fits_is_named_and_the_answer_is_no(tmp_path: Path) -> None:
    board = _routed(tmp_path / "p.kicad_pcb", _segment(39.8, 22.2, 39.79, 22.21, net="A", width=0.05))
    before = board.read_bytes()
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData)
    assert [(bend.net, bend.x, bend.y, bend.turn) for bend in outcome.data.left] == [("S", 40.0, 22.0, 90.0)]
    assert (outcome.answer.value, outcome.data.not_written) == ("no", "no bend could be rounded")
    assert board.read_bytes() == before
