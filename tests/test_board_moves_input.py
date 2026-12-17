"""A moves file as the CLI reads it: a JSON list of moves, refused whole with a reason a caller can act on."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from role_fixtures import board, netlist_file, part

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import MAX_JSON_DEPTH, MAX_JSON_VALUES, InputError
from kicad_skill.adapters.operations.board_area import AreaData, report_board_area
from kicad_skill.adapters.operations.board_draw import routes_file
from kicad_skill.adapters.operations.board_moves import (
    FitData,
    move_entry,
    moves_file,
    moves_request,
    nearest_board_fit,
)
from kicad_skill.adapters.operations.routing_inputs import MAX_MOVED_PARTS, Keep, RoleFilesInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.moves import BlockMove, PartMove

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
    assert request.moves == (PartMove("U1", rotate=180.0), PartMove("R3", shift=(0.0, -4.0), caps_along=False))
    assert request.keep is Keep.ALWAYS


def test_a_moves_file_moves_a_block_by_its_name_or_by_its_parts_among_part_moves_in_order(tmp_path: Path) -> None:
    listed = [
        {"block": "mcu", "rotate": 90},
        {"reference": "R9", "shift": [1, 0]},
        {"parts": ["U1", "R3"], "shift": [0, -4], "caps_along": False},
    ]
    args = moves_file(_file(tmp_path, json.dumps(listed)), roles=None, keep=Keep.BETTER)
    assert moves_request(args).moves == (
        BlockMove(block="mcu", rotate=90.0),
        PartMove("R9", shift=(1.0, 0.0)),
        BlockMove(parts=("U1", "R3"), shift=(0.0, -4.0), caps_along=False),
    )


def test_each_move_goes_back_to_the_entry_it_was_read_from(tmp_path: Path) -> None:
    """What a judged call reports it named (``move_entry``), written out again, is the file's own entry."""
    listed = [
        {"block": "mcu", "rotate": 90},
        {"parts": ["U1", "R3"], "shift": [0, -4]},
        {"reference": "R9", "rotate": 9},
    ]
    args = moves_file(_file(tmp_path, json.dumps(listed)), roles=None, keep=Keep.BETTER)
    again = [move_entry(move) for move in moves_request(args).moves]
    assert tuple(again) == args.moves
    written = [entry.model_dump(mode="json") for entry in again]
    assert [sorted(entry) for entry in written] == [
        ["block", "caps_along", "rotate", "shift"],
        ["caps_along", "parts", "rotate", "shift"],
        ["caps_along", "reference", "rotate", "shift"],
    ], "an entry is written with the one key that names its group"


#: Block entries a moves file refuses, and the words each refusal carries.
BAD_BLOCKS: dict[str, tuple[object, str]] = {
    "both-names": ([{"block": "mcu", "parts": ["U1", "R3"], "rotate": 90}], r"moves\.0\.block: .*one of the two"),
    "one-part": ([{"parts": ["U1"], "rotate": 90}], r"moves\.0\.block\.parts: Tuple should have at least 2"),
    "empty-name": ([{"block": "", "rotate": 90}], r"moves\.0\.block\.block: String should have at least 1"),
    "nothing-named": ([{"rotate": 90, "shift": [0, 1]}], r"moves\.0: a move names a part \(reference\), a block"),
    "not-an-object": (["R1"], r"moves\.0: a move names a part"),
    "unknown-key": ([{"block": "mcu", "turn": 90}], r"moves\.0\.block\.turn: Extra inputs"),
}


@pytest.mark.parametrize(("listed", "problem"), BAD_BLOCKS.values(), ids=BAD_BLOCKS.keys())
def test_a_malformed_block_entry_is_refused_naming_its_field(tmp_path: Path, listed: object, problem: str) -> None:
    with pytest.raises(InputError, match=problem):
        moves_file(_file(tmp_path, json.dumps(listed)), roles=None, keep=Keep.BETTER)


def test_a_list_naming_more_parts_than_a_call_may_move_is_refused_counting_a_named_block_as_one(
    tmp_path: Path,
) -> None:
    """A named block counts one whatever it holds, a list its parts: the cap bounds what the file spells out."""
    parts = [f"R{i}" for i in range(MAX_MOVED_PARTS - 1)]
    at_cap = [{"parts": parts, "shift": [1, 0]}, {"block": "mcu", "shift": [1, 0]}]
    assert _refusal(tmp_path, at_cap) is None
    over = [*at_cap, {"reference": "Q1", "shift": [1, 0]}]
    assert f"the moves name {MAX_MOVED_PARTS + 1} parts in all; at most" in (_refusal(tmp_path, over) or "")


def _refusal(tmp_path: Path, listed: object) -> str | None:
    """Why the moves file holding ``listed`` is refused; ``None`` when it is read."""
    try:
        moves_file(_file(tmp_path, json.dumps(listed)), roles=None, keep=Keep.BETTER)
    except InputError as error:
        return str(error)
    return None


def test_a_block_entry_that_moves_nothing_is_refused_as_input(tmp_path: Path) -> None:
    args = moves_file(_file(tmp_path, json.dumps([{"block": "mcu"}])), roles=None, keep=Keep.BETTER)
    with pytest.raises(InputError, match="block mcu turns and shifts nothing"):
        moves_request(args)


def test_a_file_that_is_not_json_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="is not JSON"):
        moves_file(_file(tmp_path, "[{reference: R1}]"), roles=None, keep=Keep.BETTER)


def test_a_file_nested_as_deep_as_the_value_budget_allows_is_refused_as_input(tmp_path: Path) -> None:
    depth = MAX_JSON_VALUES - 1
    with pytest.raises(InputError, match=f"nests deeper than {MAX_JSON_DEPTH} levels"):
        moves_file(_file(tmp_path, "[" * depth + "]" * depth), roles=None, keep=Keep.BETTER)


def test_a_file_of_more_values_than_any_request_holds_is_refused_before_it_is_parsed(tmp_path: Path) -> None:
    listed = "[" + "{}," * (MAX_JSON_VALUES + 1) + " not JSON"
    with pytest.raises(InputError, match=f"holds more than {MAX_JSON_VALUES} JSON values"):
        moves_file(_file(tmp_path, listed), roles=None, keep=Keep.BETTER)


@pytest.mark.parametrize(
    ("listed", "problem"),
    [
        ([{"reference": "R1", "turn": 90}], r"moves\.0\.part\.turn"),
        ([{"reference": "R1", "shift": [1]}], r"moves\.0\.part\.shift"),
        ([{"reference": "R1", "rotate": 720}], r"moves\.0\.part\.rotate"),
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
    assert move == PartMove("R1", shift=outcome.data.move.shift, rotate=outcome.data.move.rotate)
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


def test_the_area_names_each_parts_block_from_the_netlist(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    net = netlist_file(tmp_path / "b.net", {"U1": "power", "R1": "input"})
    outcome = report_board_area(pcb, (20, 10), radius=4, files=RoleFilesInput(netlist=str(net)))
    assert isinstance(outcome.data, AreaData)
    assert [(part.reference, part.block) for part in outcome.data.parts] == [("U1", "power")]


@pytest.mark.parametrize("command", [["area", "--x", "20", "--y", "10"], ["problems"]], ids=["area", "problems"])
def test_the_board_read_commands_take_a_netlist_and_refuse_a_missing_one(tmp_path: Path, command: list[str]) -> None:
    pcb = _board(tmp_path)
    args = ["board", command[0], str(pcb), *command[1:], "--netlist", str(tmp_path / "gone.net"), "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2, result.output
    reply = json.loads(result.stdout)
    assert (reply["type"], "netlist" in reply["message"]) == ("InputError", True)


def test_the_area_command_reads_the_blocks_from_the_netlist_given(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    net = netlist_file(tmp_path / "b.net", {"U1": "power"})
    args = ["board", "area", str(pcb), "--x", "20", "--y", "10", "--radius", "4", "--netlist", str(net), "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 0, result.output
    assert [part["block"] for part in json.loads(result.stdout)["parts"]] == ["power"]
