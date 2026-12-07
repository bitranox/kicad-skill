"""A moves file as the CLI reads it: a JSON list of moves, refused whole with a reason a caller can act on."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, part

from kicad_skill.adapters.operations.board_area import AreaData, report_board_area
from kicad_skill.adapters.operations.board_draw import routes_file
from kicad_skill.adapters.operations.board_moves import FitData, moves_file, moves_request, nearest_board_fit
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.routing_inputs import Keep

if TYPE_CHECKING:
    from pathlib import Path


def _file(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "moves.json"
    path.write_text(content, encoding="utf-8")
    return path


def test_a_moves_file_becomes_the_moves_it_lists_in_order(tmp_path: Path) -> None:
    listed = [{"reference": "U1", "rotate": 180}, {"reference": "R3", "shift": [0, -4], "caps_along": False}]
    args = moves_file(_file(tmp_path, json.dumps(listed)), roles=None, keep=Keep.ALWAYS)
    request = moves_request(args)
    assert [(m.reference, m.shift, m.rotate, m.caps_along) for m in request.moves] == [
        ("U1", (0.0, 0.0), 180.0, True),
        ("R3", (0.0, -4.0), 0.0, False),
    ]
    assert request.keep is Keep.ALWAYS


def test_a_file_that_is_not_json_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="is not JSON"):
        moves_file(_file(tmp_path, "[{reference: R1}]"), roles=None, keep=Keep.BETTER)


@pytest.mark.parametrize(
    ("listed", "problem"),
    [
        ([{"reference": "R1", "turn": 90}], r"moves\.0\.turn"),
        ([{"reference": "R1", "shift": [1]}], r"moves\.0\.shift"),
        ([{"reference": "R1", "rotate": 720}], r"moves\.0\.rotate"),
        ([], r"moves:"),
        ({"reference": "R1", "rotate": 90}, r"moves:"),
    ],
)
def test_a_malformed_move_is_refused_naming_its_field(tmp_path: Path, listed: object, problem: str) -> None:
    with pytest.raises(InputError, match=problem):
        moves_file(_file(tmp_path, json.dumps(listed)), roles=None, keep=Keep.BETTER)


def test_a_move_that_moves_nothing_is_refused_as_input(tmp_path: Path) -> None:
    args = moves_file(_file(tmp_path, json.dumps([{"reference": "R1"}])), roles=None, keep=Keep.BETTER)
    with pytest.raises(InputError, match="nothing to move"):
        moves_request(args)


def test_a_moves_file_must_be_json_by_name(tmp_path: Path) -> None:
    path = tmp_path / "moves.txt"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(InputError):
        moves_file(path, roles=None, keep=Keep.BETTER)


def _board(tmp_path: Path) -> Path:
    path = tmp_path / "b.kicad_pcb"
    path.write_text(board(part("U1", 20, 10), part("R1", 10, 30)), encoding="utf-8")
    return path


def test_the_nearest_fit_answer_goes_back_through_a_moves_file_unchanged(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    before = pcb.read_bytes()
    outcome = nearest_board_fit(pcb, "R1", (20, 10))
    assert isinstance(outcome.data, FitData)
    assert outcome.answer.value == "yes"
    assert outcome.data.move is not None
    listed = [outcome.data.move.model_dump(mode="json")]
    (move,) = moves_request(moves_file(_file(tmp_path, json.dumps(listed)), roles=None, keep=Keep.BETTER)).moves
    assert (move.reference, move.shift, move.rotate) == ("R1", outcome.data.move.shift, outcome.data.move.rotate)
    assert pcb.read_bytes() == before


def test_the_nearest_fit_of_a_part_not_on_the_board_is_refused_as_input(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="no footprint Q9"):
        nearest_board_fit(_board(tmp_path), "Q9", (5, 5))


def test_the_area_report_reads_the_board_without_writing_it(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    before = pcb.read_bytes()
    outcome = report_board_area(pcb, (20, 10), radius=4)
    assert isinstance(outcome.data, AreaData)
    assert (outcome.answer.value, [p.reference for p in outcome.data.parts]) == ("yes", ["U1"])
    assert pcb.read_bytes() == before


def test_an_area_off_the_board_answers_no(tmp_path: Path) -> None:
    outcome = report_board_area(_board(tmp_path), (200, 200), radius=4)
    assert isinstance(outcome.data, AreaData)
    assert (outcome.answer.value, outcome.data.board_mm2) == ("no", 0.0)


@pytest.mark.parametrize("radius", [0.0, -1.0, 50.5])
def test_an_area_radius_out_of_range_is_refused(tmp_path: Path, radius: float) -> None:
    with pytest.raises(InputError, match="radius"):
        report_board_area(_board(tmp_path), (20, 10), radius=radius)


def test_without_render_no_picture_is_drawn(tmp_path: Path) -> None:
    outcome = report_board_area(_board(tmp_path), (20, 10), radius=4)
    assert isinstance(outcome.data, AreaData)
    assert outcome.data.render is None


@pytest.mark.parametrize(
    ("name", "problem"), [("area.svg", "not a .png"), ("missing/area.png", "does not exist")], ids=["svg", "no-folder"]
)
def test_a_render_path_that_cannot_hold_the_picture_is_refused_before_anything_is_read(
    tmp_path: Path, name: str, problem: str
) -> None:
    with pytest.raises(InputError, match=problem):
        report_board_area(_board(tmp_path), (20, 10), render=tmp_path / name)


def test_a_routes_file_becomes_the_routes_it_lists(tmp_path: Path) -> None:
    listed = [{"net": "S", "width": 0.3, "legs": [{"layer": "F.Cu", "points": [[0, 0], [5, 0]]}], "replace": True}]
    path = tmp_path / "routes.json"
    path.write_text(json.dumps(listed), encoding="utf-8")
    (route,) = routes_file(path, roles=None, keep=Keep.BETTER).routes
    assert (route.net, route.width, route.legs[0].points, route.replace, route.radius) == (
        "S",
        0.3,
        ((0.0, 0.0), (5.0, 0.0)),
        True,
        None,
    )


@pytest.mark.parametrize(
    ("listed", "problem"),
    [
        (
            [{"net": "S", "width": 0.3, "legs": [{"layer": "F.Silkscreen", "points": [[0, 0], [5, 0]]}]}],
            "0.legs.0.layer",
        ),
        ([{"net": "S", "width": 0.3, "legs": [{"layer": "F.Cu", "points": [[0, 0]]}]}], "0.legs.0.points"),
        ([{"net": "S", "width": 0.0, "legs": [{"layer": "F.Cu", "points": [[0, 0], [5, 0]]}]}], "0.width"),
    ],
)
def test_a_malformed_route_is_refused_naming_its_field(tmp_path: Path, listed: object, problem: str) -> None:
    path = tmp_path / "routes.json"
    path.write_text(json.dumps(listed), encoding="utf-8")
    with pytest.raises(InputError, match=f"routes.{problem}"):
        routes_file(path, roles=None, keep=Keep.BETTER)
