"""``board place-labels``: every reference label of a board placed beside its own part, written through the guard.

The boards are small hand-written ``.kicad_pcb`` texts: placing labels reads only the board, so no KiCad is needed.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.board_labels import LabelsData, place_board_labels
from kicad_skill.adapters.operations.place_auto import label_run
from kicad_skill.adapters.operations.results import RefusedData
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.silk import SilkLimits

if TYPE_CHECKING:
    from pathlib import Path


def _board(path: Path, edge: tuple[float, float], *parts: tuple[str, float, float]) -> Path:
    """A board of 4 x 2 mm parts, each label standing on its part's origin (where no label belongs)."""
    body = "".join(
        f'  (footprint "R" (layer "F.Cu") (at {x} {y}) (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))\n'
        '    (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")))\n'
        for ref, x, y in parts
    )
    path.write_text(
        f'(kicad_pcb (gr_rect (start 0 0) (end {edge[0]} {edge[1]}) (layer "Edge.Cuts"))\n{body})\n', encoding="utf-8"
    )
    return path


def _label_at(path: Path, ref: str) -> tuple[float, float]:
    (fp,) = [fp for fp in read_board(path.read_text(encoding="utf-8")).footprints if fp.reference == ref]
    label = fp.reference_text
    assert label is not None
    return (label.position.x, label.position.y)


def test_every_label_gets_a_spot_and_the_board_is_written(tmp_path: Path) -> None:
    board = _board(tmp_path / "p.kicad_pcb", (30, 20), ("R1", 8, 10), ("R2", 22, 10))
    outcome = place_board_labels(board)
    data = outcome.data
    assert isinstance(data, LabelsData)
    assert (outcome.answer.value, data.placed, data.total, data.unchanged) == ("yes", 2, 2, [])
    assert data.write is not None and data.not_written == ""
    assert _label_at(board, "R1") != (8.0, 10.0)
    assert _label_at(board, "R2") != (22.0, 10.0)


def test_a_board_whose_labels_already_stand_right_is_not_written_again(tmp_path: Path) -> None:
    board = _board(tmp_path / "p.kicad_pcb", (30, 20), ("R1", 8, 10))
    assert place_board_labels(board).answer.value == "yes"
    before = board.read_bytes()
    again = place_board_labels(board)
    assert isinstance(again.data, LabelsData)
    assert (again.answer.value, again.data.write, board.read_bytes()) == ("yes", None, before)
    assert again.data.not_written == "every label already stands at its spot"


def test_only_the_named_labels_move(tmp_path: Path) -> None:
    board = _board(tmp_path / "p.kicad_pcb", (30, 20), ("R1", 8, 10), ("R2", 22, 10))
    r2 = _label_at(board, "R2")
    outcome = place_board_labels(board, refs=["R1"])
    assert isinstance(outcome.data, LabelsData)
    assert (outcome.data.placed, outcome.data.total) == (1, 1)
    assert _label_at(board, "R2") == r2
    assert _label_at(board, "R1") != (8.0, 10.0)


def test_a_reference_the_board_does_not_have_is_refused_by_name(tmp_path: Path) -> None:
    board = _board(tmp_path / "p.kicad_pcb", (30, 20), ("R1", 8, 10))
    before = board.read_bytes()
    with pytest.raises(InputError, match="R9"):
        place_board_labels(board, refs=["R1", "R9"])
    assert board.read_bytes() == before


def test_a_label_with_no_spot_is_named_and_the_answer_is_no(tmp_path: Path) -> None:
    # The outline hugs the courtyard: the label has nowhere to go and keeps its place.
    board = _board(tmp_path / "p.kicad_pcb", (4.2, 2.2), ("R1", 2.1, 1.1))
    before = board.read_bytes()
    outcome = place_board_labels(board)
    assert isinstance(outcome.data, LabelsData)
    assert (outcome.answer.value, outcome.data.unchanged, outcome.data.write) == ("no", ["R1"], None)
    assert board.read_bytes() == before


def test_the_labels_that_found_a_spot_are_written_beside_one_that_found_none(tmp_path: Path) -> None:
    # R2 sits in the board's corner, boxed in by R3 above and R4 to its left; R1 has room.
    parts = (("R1", 8, 10), ("R2", 27.9, 18.9), ("R3", 27.9, 16.8), ("R4", 23.8, 18.9))
    board = _board(tmp_path / "p.kicad_pcb", (30, 20), *parts)
    outcome = place_board_labels(board)
    assert isinstance(outcome.data, LabelsData)
    assert (outcome.answer.value, outcome.data.unchanged) == ("no", ["R2"])
    assert outcome.data.write is not None
    assert _label_at(board, "R1") != (8.0, 10.0)


def test_a_board_open_in_kicad_is_not_written(tmp_path: Path) -> None:
    board = _board(tmp_path / "p.kicad_pcb", (30, 20), ("R1", 8, 10))
    (tmp_path / "~p.kicad_pcb.lck").write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    before = board.read_bytes()
    outcome = place_board_labels(board)
    assert outcome.answer.value == "no"
    assert isinstance(outcome.data, RefusedData)
    assert board.read_bytes() == before


def test_the_cli_takes_repeated_refs_and_prints_the_envelope(tmp_path: Path) -> None:
    board = _board(tmp_path / "p.kicad_pcb", (40, 20), ("R1", 8, 10), ("R2", 20, 10), ("R3", 32, 10))
    r3 = _label_at(board, "R3")
    result = CliRunner().invoke(
        cli, ["board", "place-labels", str(board), "--ref", "R1", "--ref", "R2", "--json-bare"], obj=build_testing
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert (data["placed"], data["total"], data["unchanged"]) == (2, 2, [])
    assert _label_at(board, "R3") == r3


def _drawn_over(board: Path, *items: str) -> Path:
    text = board.read_text(encoding="utf-8")
    board.write_text(text.rstrip().removesuffix(")") + "\n".join(items) + ")\n", encoding="utf-8")
    return board


def test_the_answer_names_apart_the_labels_left_across_a_text_or_line_and_the_silk_it_cannot_read(
    tmp_path: Path,
) -> None:
    # Neither label has room beside its part; only R1's lies on the line drawn over the board.
    parts = (("R1", 2.1, 1.1), ("R2", 6.2, 1.1))
    line = '(gr_line (start 1 1.1) (end 3 1.1) (stroke (width 0.15)) (layer "F.SilkS"))'
    code = '(barcode (at 6 1) (layer "B.SilkS") (size 1 1) (text "A"))'
    board = _drawn_over(_board(tmp_path / "p.kicad_pcb", (8.3, 2.2), *parts), line, code)
    data = place_board_labels(board).data
    assert isinstance(data, LabelsData)
    assert (data.unchanged, data.across, data.not_read) == (["R1", "R2"], ["R1"], ["1 x barcode on B.SilkS"])


def test_the_label_run_of_the_placer_and_the_moves_says_the_same(tmp_path: Path) -> None:
    line = '(gr_line (start 1 1.1) (end 3 1.1) (stroke (width 0.15)) (layer "F.SilkS"))'
    board = _drawn_over(_board(tmp_path / "p.kicad_pcb", (4.2, 2.2), ("R1", 2.1, 1.1)), line)
    labels = label_run(board.read_text(encoding="utf-8"), limits=SilkLimits()).labels
    assert labels is not None
    assert (labels.unchanged, labels.across, labels.not_read) == (["R1"], ["R1"], [])
