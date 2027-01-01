"""``board place-texts``: the request, the answer and the written board; the CLI and the MCP tool; and the note the
commands that move parts or rename nets give about texts printed before."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from mcp_helpers import ToolCall, mcp_session
from proposal_fixtures import four_board, proposal_beside
from role_fixtures import board, via
from text_fixtures import pin, row, silk_block, tht, with_printed_texts

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.block_guard import blocks_not_whole
from kicad_skill.adapters.operations.board_labels import LabelsData, place_board_labels
from kicad_skill.adapters.operations.board_texts import TextsData, TextsInput, place_board_texts, texts_file
from kicad_skill.adapters.operations.net_rename import rename_board_net
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.results import RefusedData
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.routing_results import MoveData, NetRenameData
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.text_print import holds_texts
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove

if TYPE_CHECKING:
    from pathlib import Path

REQUEST: dict[str, Any] = {
    "pins": [{"pad": "J1.1", "text": "+12-24V", "side": "both"}, {"pad": "J1.2", "text": "GND", "side": "back"}],
    "parts": [{"ref": "J1", "text": "SUPPLY", "side": "any"}],
    "table": {"side": "back", "groups": [{"name": "JP1", "rows": [["1-2", "POT"], ["3-4", "0-10V"]]}]},
    "hide": ["R1"],
}


def _pcb(folder: Path, *more: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    pcb = folder / "p.kicad_pcb"
    parts = (tht("J1", 25, 10, row(2, 7.5), (15, 9)), tht("R1", 10, 30, row(1, 0), (4, 2)))
    pcb.write_text(board(*parts, *more), encoding="utf-8")
    return pcb


def _input(**request: object) -> TextsInput:
    return TextsInput.model_validate(request)


def _data(pcb: Path, args: TextsInput) -> tuple[str, TextsData]:
    outcome = place_board_texts(pcb, args)
    assert isinstance(outcome.data, TextsData), outcome.data
    return outcome.answer.value, outcome.data


def test_the_answer_names_every_text_its_place_and_the_net_of_every_pin(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    answer, data = _data(pcb, _input(**REQUEST))
    assert (answer, data.not_placed, data.not_written, data.board) == ("yes", [], "", str(pcb))
    assert [(p.pad, p.net, p.text, p.at, [s.value for s in p.sides]) for p in data.pins] == [
        ("J1.1", "N1", "+12-24V", (21.25, 10), ["front", "back"]),
        ("J1.2", "N2", "GND", (28.75, 10), ["back"]),
    ]
    assert [(t.kind.value, t.of, t.text, t.side.value) for t in data.texts] == [
        ("pin", "J1.1", "+12-24V", "front"),
        ("pin", "J1.1", "+12-24V", "back"),
        ("pin", "J1.2", "GND", "back"),
        ("part", "J1", "SUPPLY", "front"),
    ]
    assert data.table is not None
    assert (data.table.side.value, data.hidden, data.height, data.pen) == ("back", ["R1"], 1.0, 0.15)
    assert data.write is not None and data.write.verdict == "allow_with_backup"
    written = pcb.read_text(encoding="utf-8")
    assert holds_texts(written)
    first = data.texts[0]
    assert f'(gr_text "+12-24V"\n\t\t(at {first.at[0]:g} {first.at[1]:g} {first.angle:g})' in written
    label = read_board(written).footprint("R1").reference_text
    assert label is not None and label.hidden


def test_a_second_run_finds_the_same_places_and_writes_nothing(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    _, first = _data(pcb, _input(**REQUEST))
    before = pcb.read_bytes()
    answer, second = _data(pcb, _input(**REQUEST))
    assert (answer, second.texts, second.table) == ("yes", first.texts, first.table)
    assert (second.write, second.not_written) == (None, "every text already stands at its place")
    assert pcb.read_bytes() == before


def test_a_text_without_room_is_named_the_rest_written_and_the_answer_is_no(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, silk_block(0, 0, 50, 40, "B"))
    answer, data = _data(pcb, _input(**REQUEST))
    assert answer == "no"
    assert [(n.kind.value, n.of, n.side.value, n.other_side_has_room) for n in data.not_placed] == [
        ("pin", "J1.1", "back", True),
        ("pin", "J1.2", "back", True),
        ("table", "table", "back", True),
    ]
    assert all("back" in one.reason for one in data.not_placed)
    assert [t.side.value for t in data.texts] == ["front", "front"]
    assert [[s.value for s in p.sides] for p in data.pins] == [["front"], []]
    assert data.write is not None and holds_texts(pcb.read_text(encoding="utf-8"))


def test_nothing_with_room_leaves_the_board_as_it_was(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, silk_block(0, 0, 50, 40, "B"))
    before = pcb.read_bytes()
    answer, data = _data(pcb, _input(pins=[{"pad": "J1.2", "text": "GND", "side": "back"}]))
    assert (answer, data.write, data.not_written) == ("no", None, "no text found room")
    assert pcb.read_bytes() == before


def test_an_empty_request_takes_the_texts_off_again(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    before = pcb.read_text(encoding="utf-8")
    _data(pcb, _input(pins=REQUEST["pins"]))
    answer, data = _data(pcb, _input())
    assert (answer, data.write is not None) == ("yes", True)
    assert pcb.read_text(encoding="utf-8") == before


def _removed(pcb: Path, first: TextsInput, second: TextsInput) -> list[str]:
    _data(pcb, first)
    return _data(pcb, second)[1].removed


def test_every_text_a_later_request_does_not_name_is_told(tmp_path: Path) -> None:
    everything = ["+12-24V", "+12-24V", "GND", "SUPPLY", "JP1", "1-2", "POT", "3-4", "0-10V"]
    assert sorted(_removed(_pcb(tmp_path), _input(**REQUEST), _input())) == sorted(everything)


def test_a_request_that_names_every_text_again_removes_none(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    assert _removed(pcb, _input(**REQUEST), _input(**REQUEST)) == []


def _pin(side: str, text: str = "GND") -> TextsInput:
    return _input(pins=[{"pad": "J1.2", "text": text, "side": side}])


def test_a_name_that_leaves_one_of_two_sides_is_told_once(tmp_path: Path) -> None:
    assert _removed(_pcb(tmp_path), _pin("both"), _pin("front")) == ["GND"]


def test_a_text_that_only_finds_no_room_any_more_is_not_told_as_one_the_request_dropped(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    _data(pcb, _pin("back"))
    held = pcb.read_text(encoding="utf-8")
    pcb.write_text(insert_items(held, [silk_block(0, 0, 50, 40, "B")]), encoding="utf-8")
    answer, data = _data(pcb, _pin("back"))
    assert (answer, [one.text for one in data.not_placed], data.removed) == ("no", ["GND"], [])


def test_a_removed_text_is_shown_on_one_line_and_not_whole(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    _data(pcb, _pin("front", "OLD"))
    odd = pcb.read_text(encoding="utf-8").replace('"OLD"', '"A\\n' + "x" * 60 + '"')
    pcb.write_text(odd, encoding="utf-8")
    assert _data(pcb, _input())[1].removed == ["A\\n" + "x" * 26 + "..."]


def test_a_text_of_the_board_itself_is_not_told_as_removed(tmp_path: Path) -> None:
    assert _removed(_pcb(tmp_path, _own("REV A")), _pin("front"), _input()) == ["GND"]


def test_the_plain_answer_counts_the_removed_texts(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    _data(pcb, _pin("both"))
    args = ["board", "place-texts", str(pcb), "--texts", str(_file(tmp_path, {}))]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert (result.exit_code, "2 text(s) of an earlier run: taken off" in result.stdout) == (0, True)


def test_a_label_on_the_other_side_of_a_text_stays(tmp_path: Path) -> None:
    label = tht("R1", 10, 30, row(1, 0), (4, 1)).replace("(at 0 0 0) (layer", "(at 0 -1.8 0) (layer")
    walls = [silk_block(*b, "B") for b in ((0, 0, 50, 27), (0, 29.4, 50, 40), (0, 0, 7.6, 40), (12.4, 0, 50, 40))]
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(board(label, *walls), encoding="utf-8")
    _, data = _data(pcb, _input(parts=[{"ref": "R1", "text": "IN", "side": "back"}]))
    assert (len(data.texts), data.moved_labels) == (1, [])


def test_the_labels_give_way_to_the_texts_when_they_are_placed_next(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    _data(pcb, _input(parts=[{"ref": "R1", "text": "FILTER", "side": "front"}]))
    printed = pcb.read_text(encoding="utf-8")
    outcome = place_board_labels(pcb)
    assert isinstance(outcome.data, LabelsData)
    assert (outcome.answer.value, outcome.data.across) == ("yes", [])
    assert [line for line in pcb.read_text(encoding="utf-8").splitlines() if "gr_text" in line] == [
        line for line in printed.splitlines() if "gr_text" in line
    ]


def test_every_fault_of_the_request_is_in_one_message_and_nothing_is_written(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    before = pcb.read_bytes()
    pins = [{"pad": "J1.9", "text": "A", "side": "front"}, {"pad": "J1.1", "text": " ", "side": "front"}]
    with pytest.raises(InputError) as refused:
        place_board_texts(pcb, _input(pins=pins, parts=[{"ref": "U7", "text": "X", "side": "any"}], hide=["Q1"]))
    message = str(refused.value)
    assert all(part in message for part in ("J1 has no pad 9", "J1.1: the text is empty", "no part U7", "no part Q1"))
    assert pcb.read_bytes() == before


def test_a_refusal_lists_ten_faults_and_counts_the_rest(tmp_path: Path) -> None:
    with pytest.raises(InputError) as refused:
        place_board_texts(_pcb(tmp_path), _input(hide=[f"X{n}" for n in range(14)]))
    assert "no part X9" in str(refused.value)
    assert "X10" not in str(refused.value)
    assert str(refused.value).endswith("and 4 more")


def test_a_pad_of_several_with_one_number_is_picked_by_position(tmp_path: Path) -> None:
    twin = tht("RV1", 25, 25, [pin("1", -5, 0, "A"), pin("1", 5, 0, "B")], (14, 4))
    pcb = _pcb(tmp_path, twin)
    with pytest.raises(InputError, match=r"RV1\.1: 2 pads .*\(20, 25\) and \(30, 25\)"):
        place_board_texts(pcb, _input(pins=[{"pad": "RV1.1", "text": "CW", "side": "front"}]))
    _, data = _data(pcb, _input(pins=[{"pad": "RV1.1", "text": "CW", "side": "front", "at": [29, 25]}]))
    assert [(p.net, p.at) for p in data.pins] == [("B", (30, 25))]


def test_two_pads_with_one_number_and_one_text_each_say_where_theirs_is(tmp_path: Path) -> None:
    twin = tht("RV1", 25, 25, [pin("1", -5, 0, "A"), pin("1", 5, 0, "B")], (14, 4))
    cw = {"pad": "RV1.1", "text": "CW"}
    pins = [{**cw, "side": "front", "at": [20, 25]}, {**cw, "side": "back", "at": [30, 25]}]
    _, data = _data(_pcb(tmp_path, twin), _input(pins=pins))
    assert [(p.net, [s.value for s in p.sides]) for p in data.pins] == [("A", ["front"]), ("B", ["back"])]


def test_a_board_open_in_kicad_is_not_written(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    (tmp_path / "~p.kicad_pcb.lck").write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    before = pcb.read_bytes()
    outcome = place_board_texts(pcb, _input(**REQUEST), force=True)
    assert outcome.answer.value == "no"
    assert isinstance(outcome.data, RefusedData)
    assert pcb.read_bytes() == before


def test_a_name_that_does_not_print_is_refused_on_one_line_with_its_escape(tmp_path: Path) -> None:
    wanted = {"parts": [{"ref": "X\n\x1b9", "text": "IN", "side": "front"}]}
    with pytest.raises(InputError) as refused:
        place_board_texts(_pcb(tmp_path), _input(**wanted))
    assert r"no part X\n\x1b9" in str(refused.value)


def test_a_routed_block_stays_as_it_is_under_the_texts(tmp_path: Path) -> None:
    track = '\t(segment (start 5 5) (end 9 5) (width 0.3) (locked yes) (layer "F.Cu") (net "N1") (uuid "held"))'
    block = '\t(group "block:mcu" (uuid "block") (members "part-R1" "held"))'
    pcb = _pcb(tmp_path, track, block)
    before = pcb.read_text(encoding="utf-8")
    _, data = _data(pcb, _input(**REQUEST))
    assert data.write is not None
    after = pcb.read_text(encoding="utf-8")
    assert blocks_not_whole(before, after) == ""
    assert track in after and block in after


def test_what_else_was_in_the_group_is_named(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    _data(pcb, _input(pins=REQUEST["pins"]))
    text = pcb.read_text(encoding="utf-8")
    pcb.write_text(text.replace("(members ", '(members "part-R1" ', 1), encoding="utf-8")
    _, data = _data(pcb, _input(pins=REQUEST["pins"]))
    assert data.left_group == ["R1"]


def test_a_text_over_a_covered_via_and_silk_that_cannot_be_read_are_told(tmp_path: Path) -> None:
    code = '\t(barcode (at 6 1) (layer "B.SilkS") (size 1 1) (text "A"))'
    vias = [via(x / 2, y / 2, "N1") for x in range(4, 96, 3) for y in range(4, 76, 3)]
    _, data = _data(_pcb(tmp_path, code, *vias), _input(pins=REQUEST["pins"][:1]))
    assert data.not_read == ["1 x barcode on B.SilkS"]
    assert all(t.over_via for t in data.texts)


# -- the request file --------------------------------------------------------------------------------------------


def _file(tmp_path: Path, held: object) -> Path:
    path = tmp_path / "texts.json"
    path.write_text(json.dumps(held), encoding="utf-8")
    return path


def test_the_file_holds_what_the_tool_takes(tmp_path: Path) -> None:
    assert texts_file(_file(tmp_path, REQUEST)) == TextsInput.model_validate(REQUEST)


_PIN = {"pad": "J1.1", "text": "A", "side": "front"}
_ROW = ["1", "2"]


def _rows(*counts: int) -> dict[str, object]:
    return {"side": "back", "groups": [{"name": "G", "rows": [_ROW] * count} for count in counts]}


@pytest.mark.parametrize(
    ("held", "says"),
    [
        ({"pin": []}, "pin: Extra inputs"),
        ({"pins": [{**_PIN, "angle": 90}]}, "pins.0.angle: Extra inputs"),
        ({"pins": [{**_PIN, "side": "top"}]}, "pins.0.side: "),
        ({"pins": [{"pad": "J1.1", "text": "A"}]}, "pins.0.side: Field required"),
        ({"pins": [{**_PIN, "text": "A" * 65}]}, "pins.0.text: .*64"),
        ({"pins": [{**_PIN, "at": [1, 1e400]}]}, "pins.0.at.1: "),
        ({"pins": [_PIN] * 501}, "pins: .*500"),
        ({"pins": [_PIN] * 300, "parts": [{"ref": "J1", "text": "A", "side": "any"}] * 201}, "501 texts, at most 500"),
        ({"hide": ["R1"] * 501}, "hide: .*500"),
        ({"table": {**_rows(1), "side": "both"}}, "table: .*front, back or any"),
        ({"table": _rows(101)}, "rows: .*100"),
        ({"table": _rows(60, 41)}, "101 rows, at most 100"),
        ({"table": {"side": "back", "groups": [{"name": "G", "rows": [["1"] * 9]}]}}, "rows.0: .*8"),
        ({"table": {"side": "back", "groups": []}}, "table.groups: "),
        ([], "valid dictionary"),
    ],
)
def test_a_request_outside_the_limits_is_refused_by_name(tmp_path: Path, held: object, says: str) -> None:
    with pytest.raises(InputError, match=rf"texts\.json: .*{says}"):
        texts_file(_file(tmp_path, held))


def test_the_limits_themselves_are_taken(tmp_path: Path) -> None:
    held = {"pins": [{**_PIN, "text": "A" * 64}] * 500, "hide": ["R1"] * 500, "table": _rows(60, 40)}
    assert len(texts_file(_file(tmp_path, held)).pins) == 500


def test_a_file_over_a_megabyte_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "texts.json"
    path.write_bytes(b" " * 1_000_001)
    with pytest.raises(InputError, match="larger than 1000000 bytes"):
        texts_file(path)


# -- the CLI and the MCP tool ------------------------------------------------------------------------------------


def test_the_cli_and_the_mcp_tool_give_the_same_data(tmp_path: Path) -> None:
    first, second = _pcb(tmp_path / "a"), _pcb(tmp_path / "b")
    args = ["board", "place-texts", str(first), "--texts", str(_file(tmp_path, REQUEST)), "--json"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 0, result.output
    call = ToolCall("board_place_texts", {"board": str(second), "texts": REQUEST})
    _, (reply,) = mcp_session([call], errlog=tmp_path / "server.log")
    assert not reply.is_error, reply.text
    told = reply.envelope
    said = json.loads(result.stdout)
    for envelope in (said, told):
        assert (envelope["ok"], envelope["command"], envelope["answer"]) == (True, "board place-texts", "yes")
        assert len(envelope["data"]["texts"]) == 4
        for own in ("board", "seconds", "write"):
            del envelope["data"][own]
    assert said == told
    assert first.read_bytes() == second.read_bytes()


def test_the_cli_exits_1_when_something_found_no_room(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, silk_block(0, 0, 50, 40, "B"))
    args = ["board", "place-texts", str(pcb), "--texts", str(_file(tmp_path, REQUEST)), "--json-bare"]
    assert CliRunner().invoke(cli, args, obj=build_testing).exit_code == 1


# -- the commands that can make a printed text false -------------------------------------------------------------

_SAYS = "board place-texts"


def _with_group(pcb: Path) -> Path:
    pcb.write_text(with_printed_texts(pcb.read_text(encoding="utf-8")), encoding="utf-8")
    return pcb


@pytest.mark.parametrize("printed", [True, False])
def test_a_moved_part_says_that_the_printed_texts_need_another_run(tmp_path: Path, printed: bool) -> None:
    pcb = _with_group(_pcb(tmp_path)) if printed else _pcb(tmp_path)
    data = move_board_footprint(pcb, move=FootprintMove("R1", rotate=90)).data
    assert isinstance(data, MoveData)
    assert (_SAYS in data.texts_note, bool(data.texts_note)) == (printed, printed)


def _own(says: str, *, layer: str = "F.SilkS") -> str:
    """A text the user put on the board, in no group."""
    return f'\t(gr_text "{says}" (at 40 5 0) (layer "{layer}") (effects (font (size 1 1) (thickness 0.15))))'


def _note_after_a_move(pcb: Path) -> str:
    data = move_board_footprint(pcb, move=FootprintMove("R1", rotate=90)).data
    assert isinstance(data, MoveData)
    return data.texts_note


def test_a_moved_part_says_to_look_at_the_texts_of_the_board_itself(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, _own("PWR ON"), _own("ADJUST", layer="B.SilkS"))
    note = _note_after_a_move(pcb)
    assert note == (
        'the board has 2 printed text(s) of its own ("PWR ON", "ADJUST"): they stayed where they are, and one that'
        " names a part's function may stand at the wrong part now: look at them"
    )
    after = pcb.read_text(encoding="utf-8")
    assert _own("PWR ON") in after
    assert _own("ADJUST", layer="B.SilkS") in after


def test_texts_of_the_run_and_of_the_board_itself_are_told_apart(tmp_path: Path) -> None:
    printed = _note_after_a_move(_with_group(_pcb(tmp_path / "a")))
    own = _note_after_a_move(_pcb(tmp_path / "b", _own("PWR ON")))
    assert "of its own" not in printed
    assert _SAYS not in own
    assert _note_after_a_move(_with_group(_pcb(tmp_path / "c", _own("PWR ON")))) == f"{printed}; {own}"


def test_of_many_own_texts_the_first_three_are_quoted_once_each(tmp_path: Path) -> None:
    says = ("GND", "GND", "A\\nB", "x" * 60, "LAST")
    note = _note_after_a_move(_pcb(tmp_path, *(_own(one) for one in says)))
    assert '5 printed text(s) of its own ("GND", "A\\nB", "' + "x" * 29 + '...", ...)' in note


def test_only_silkscreen_texts_that_say_something_are_told(tmp_path: Path) -> None:
    assert _note_after_a_move(_pcb(tmp_path, _own("REV A", layer="F.Fab"), _own(""))) == ""


def test_a_renamed_net_says_nothing_about_the_texts_of_the_board_itself(tmp_path: Path) -> None:
    data = rename_board_net(_pcb(tmp_path, _own("PWR ON")), old="N2", new="GND").data
    assert isinstance(data, NetRenameData)
    assert data.texts_note == ""


@pytest.mark.parametrize("printed", [True, False])
def test_a_renamed_net_says_that_the_printed_texts_need_another_run(tmp_path: Path, printed: bool) -> None:
    pcb = _with_group(_pcb(tmp_path)) if printed else _pcb(tmp_path)
    data = rename_board_net(pcb, old="N2", new="GND").data
    assert isinstance(data, NetRenameData)
    assert (_SAYS in data.texts_note, bool(data.texts_note)) == (printed, printed)


@pytest.mark.parametrize("printed", [True, False])
def test_an_applied_review_says_that_the_printed_texts_need_another_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, printed: bool
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))  # no claude to start, whatever this command comes to do
    pcb = four_board(tmp_path / "b")
    if printed:
        _with_group(pcb)
    # untrimmed: the stored board is written as it is, so no router and no agent runs
    no_router = KrtSettings(patches=str(tmp_path / "no-patches"), cache_dir=str(tmp_path / "empty"))
    data = apply_review(proposal_beside(pcb).folder, settings=no_router).data
    assert isinstance(data, ApplyReviewData)
    assert data.step is ApplyStep.WRITTEN
    assert (_SAYS in data.texts_note, bool(data.texts_note)) == (printed, printed)


def test_a_review_that_wrote_nothing_says_nothing_about_the_texts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    pcb = _with_group(four_board(tmp_path / "b"))
    folder = proposal_beside(pcb).folder
    pcb.write_text(pcb.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    data = apply_review(folder, settings=KrtSettings()).data
    assert isinstance(data, ApplyReviewData)
    assert (data.step, data.texts_note) == (ApplyStep.INPUTS_CHANGED, "")


@pytest.mark.parametrize("printed", [True, False])
def test_the_plain_answer_of_a_moved_part_says_so_too(tmp_path: Path, printed: bool) -> None:
    pcb = _with_group(_pcb(tmp_path)) if printed else _pcb(tmp_path)
    result = CliRunner().invoke(cli, ["board", "move", str(pcb), "R1", "--rotate", "90"], obj=build_testing)
    assert (result.exit_code, "printed texts: the board holds texts printed by" in result.stdout) == (0, printed)
