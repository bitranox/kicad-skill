"""The footprint move operation: the guard decides, the edit is written whole, the outcome says where the part went."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from test_footprint_move import BOARD
from test_pcb_ground_lattice import drawn, rect, zone
from test_pcb_ground_lattice import pad as part_pad
from test_pcb_screw_rings import screw, via

from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.routing_results import MoveData
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.geometry import BoardGeometryError
from kicad_skill.domain.placement import FootprintMove, Pivot, PlacementError
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path


def _board(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    board = folder / "b.kicad_pcb"
    board.write_text(BOARD, encoding="utf-8")
    return board


def test_a_turn_is_written_through_the_guard_and_reported(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    outcome = move_board_footprint(board, move=FootprintMove("R1", rotate=90))
    data = outcome.data
    assert outcome.answer is Answer.YES
    assert isinstance(data, MoveData)
    assert (data.after.x, data.after.y, data.after.angle, data.pivot, data.about) == (
        11,
        21,
        90,
        [11.0, 20.0],
        "centre",
    )
    assert data.write.verdict is Verdict.ALLOW_WITH_BACKUP
    assert "(at 11 21 90)" in board.read_text(encoding="utf-8")
    assert (board.parent / "b.kicad_pcb.bak").read_text(encoding="utf-8") == BOARD


def test_a_board_open_in_kicad_is_refused_and_left_alone(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    (board.parent / "~b.kicad_pcb.lck").write_text("{}", encoding="utf-8")
    outcome = move_board_footprint(board, move=FootprintMove("R1", to=(1, 2), about=Pivot.ORIGIN), force=True)
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict is Verdict.REFUSE_LOCKED
    assert board.read_text(encoding="utf-8") == BOARD


def test_a_part_that_cannot_be_moved_raises_and_writes_nothing(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    with pytest.raises(PlacementError, match="no footprint R7"):
        move_board_footprint(board, move=FootprintMove("R7", rotate=90))
    assert sorted(p.name for p in board.parent.iterdir()) == ["b.kicad_pcb"]


def test_an_error_while_working_out_what_is_left_leaves_the_board_alone(tmp_path: Path) -> None:
    """The move itself reads no zone; what it leaves behind is judged on the whole board."""
    board = _board(tmp_path / "p")
    text = drawn(part_pad(10, 10, 2, 2, net="SIG"), zone("GND", rect(30, 30, 40, 40))).replace("30.000000", "nan", 1)
    board.write_text(text, encoding="utf-8")
    with pytest.raises(BoardGeometryError):
        move_board_footprint(board, move=FootprintMove("P10_10", to=(20, 20)))
    assert board.read_text(encoding="utf-8") == text
    assert sorted(p.name for p in board.parent.iterdir()) == ["b.kicad_pcb"]


# --- what stays where the part was, and what lies where it is now


def _circle(at: tuple[float, float], uuid: str, mask: str = "F.Mask") -> str:
    """The bare copper of a ring, the opening ``ground-vias`` draws in the solder mask."""
    ends = f"(center {at[0]} {at[1]}) (end {at[0] + 3.2} {at[1]})"
    return f'(gr_circle {ends} (stroke (width 0) (type solid)) (fill yes) (layer "{mask}") (uuid "{uuid}"))'


#: H1 with its ring of one via, and loose ground vias and one of a signal where it can go.
RINGED = drawn(
    screw("H1", (44, 34)),
    via((44, 31), "GND", "ring"),
    _circle((44, 34), "front"),
    _circle((44, 34), "back", "B.Mask"),
    render_group(BoardGroup("kicad_skill:ring H1", "g", ("ring", "front", "back"))),
    via((20, 20), "GND", "under"),
    via((20, 21.9), "GND", "too near"),
    via((21, 20), "SIG", "signal"),
    via((30, 20), "GND", "far"),
)


def _left(folder: Path, text: str, move: FootprintMove) -> list[tuple[str, str]]:
    """What the answer to ``move`` on the board ``text`` says is left."""
    board = _board(folder / "p")
    board.write_text(text, encoding="utf-8")
    return [(one.what, one.reason) for one in move_board_footprint(board, move=move).skipped]


def test_a_moved_screw_hole_names_its_ring_and_the_vias_it_lies_on_now(tmp_path: Path) -> None:
    assert _left(tmp_path, RINGED, FootprintMove("H1", to=(20, 20))) == [
        (
            "group kicad_skill:ring H1",
            "left behind at the old place of H1, which has no ring where it stands now;"
            " board ground-vias lays it there",
        ),
        ("2 vias of net GND", "in or too near a pad or hole of H1 now; board ground-vias lays the loose ones anew"),
    ]


def test_a_screw_hole_turned_where_it_is_has_its_ring_still(tmp_path: Path) -> None:
    assert _left(tmp_path, RINGED, FootprintMove("H1", rotate=90, about=Pivot.ORIGIN)) == []


def test_a_screw_hole_moved_back_into_its_ring_has_it_again(tmp_path: Path) -> None:
    away = RINGED.replace("(at 44 34 0)", "(at 30 10 0)", 1)
    assert away != RINGED, "the premise"
    assert _left(tmp_path, away, FootprintMove("H1", to=(44, 34))) == []


def test_a_screw_hole_moved_a_little_out_of_its_ring_names_it(tmp_path: Path) -> None:
    (told,) = _left(tmp_path, RINGED, FootprintMove("H1", to=(44, 34.1)))
    assert told[0] == "group kicad_skill:ring H1"


def test_a_part_moved_onto_nothing_leaves_nothing_to_name(tmp_path: Path) -> None:
    text = drawn(part_pad(10, 10, 2, 2, net="GND"), screw("H2", (5, 5)), via((20, 20), "GND", "own"))
    assert _left(tmp_path, text, FootprintMove("P10_10", to=(20, 20))) == [], "a via in a pad of its own net"
    assert _left(tmp_path, text, FootprintMove("H2", to=(30, 30))) == [], "a hole without a ring"
