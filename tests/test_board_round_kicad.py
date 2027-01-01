"""``board round-bends`` against KiCad: arcs written when the DRC stays as good, nothing written when it does not.

Net S joins R2.2 (35.16, 22) to R4.1 (40, 40) on the ring board; the tests draw it with a square corner at (40, 22).
"""

from __future__ import annotations

import json
from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from board_fixtures import needs_cli_and_footprints, ring_board
from click.testing import CliRunner
from test_board_draw_kicad import NETS

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.board_round import RoundData, round_board_bends
from kicad_skill.adapters.operations.remove_blocks import remove_blocks
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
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


def test_a_jog_that_went_is_written_although_no_bend_got_an_arc(tmp_path: Path) -> None:
    # moved over, the long straight leaves 0.1275 mm of the first one: too short for an arc beside a 0.3 mm track
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    points = ((39.8, 22), (39.965, 22), (39.965, 30), (39.9275, 30), (39.9275, 40))
    line = [_segment(*a, *b) for a, b in pairwise(points)]
    board.write_text(insert_items(board.read_text(encoding="utf-8"), line), encoding="utf-8")
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData)
    assert (outcome.answer.value, outcome.data.arcs, outcome.data.not_written) == ("yes", 0, "")
    assert [(bend.x, bend.y) for bend in outcome.data.left] == [(39.9275, 22.0)]
    upright = {t.start.x for t in read_board(board.read_text(encoding="utf-8")).tracks if t.start.x == t.end.x}
    assert upright == {39.9275}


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
    assert outcome.data.not_written.startswith("the new tracks leave ")


#: A track outside the corner at (40, 22), too near its tracks and far enough from the arc.
OUTSIDE = _segment(40.3, 21.7, 40.31, 21.69, net="A")


def test_an_arc_that_breaks_a_rule_is_not_written_though_another_error_goes(tmp_path: Path) -> None:
    # an area inside the corner, clear of its tracks and under the arc, that only a custom rule closes to tracks
    allowed = " ".join(f"({kind} allowed)" for kind in ("tracks", "vias", "pads", "copperpour", "footprints"))
    area = (
        f'\t(zone (net "") (layer "F.Cu") (name "bend") (hatch edge 0.5) (keepout {allowed}) (fill)'
        " (polygon (pts (xy 39.5 22.3) (xy 39.7 22.3) (xy 39.7 22.5) (xy 39.5 22.5))))\n"
    )
    board = _routed(tmp_path / "p.kicad_pcb", OUTSIDE, area)
    board.with_suffix(".kicad_dru").write_text(
        """(version 1)\n(rule "bend" (constraint disallow track) (condition "A.intersectsArea('bend')"))\n""",
        encoding="utf-8",
    )
    before = board.read_bytes()
    outcome = round_board_bends(board)
    data = outcome.data
    assert isinstance(data, RoundData)
    assert data.after is not None and data.after.errors <= data.before.errors, "the premise"
    assert (outcome.answer.value, data.write, board.read_bytes()) == ("no", None, before)
    assert "(1 items_not_allowed errors, the board had 0)" in data.not_written


def test_an_error_of_an_old_type_between_other_items_is_written_and_named(tmp_path: Path) -> None:
    board = _routed(tmp_path / "p.kicad_pcb", OUTSIDE, _segment(39.4, 22.6, 39.39, 22.61, net="A"))
    board.with_suffix(".kicad_dru").write_text(
        """(version 1)\n(rule "wide" (constraint clearance (min 0.28mm)))\n""", encoding="utf-8"
    )
    outcome = round_board_bends(board)
    data = outcome.data
    assert isinstance(data, RoundData)
    assert data.after is not None
    assert (outcome.answer.value, data.not_written) == ("yes", "")
    assert data.before.errors_by_type["clearance"] >= data.after.errors_by_type["clearance"] > 0
    assert any("[S]" in one and one.endswith("(clearance)") for one in data.new_errors)


def test_a_corner_no_arc_fits_is_named_and_the_answer_is_no(tmp_path: Path) -> None:
    board = _routed(tmp_path / "p.kicad_pcb", _segment(39.8, 22.2, 39.79, 22.21, net="A", width=0.05))
    before = board.read_bytes()
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData)
    assert [(bend.net, bend.x, bend.y, bend.turn) for bend in outcome.data.left] == [("S", 40.0, 22.0, 90.0)]
    assert (outcome.answer.value, outcome.data.not_written) == ("no", "no bend could be rounded")
    assert board.read_bytes() == before


def _held(name: str, *points: float, locked: bool = True, net: str = "S") -> str:
    track = _segment(*points, net=net).rstrip()[:-1]
    return f'{track}{" (locked yes)" if locked else ""} (uuid "{name}"))\n'


def _with_block(path: Path, *copper: str, members: tuple[str, ...], net: str = "S") -> Path:
    """The ring board with ``copper`` and R2, which net S starts at, in the group of block ``mcu``."""
    board = ring_board(path, nets={key: net if name == "S" else name for key, name in NETS.items()})
    text = board.read_text(encoding="utf-8")
    part = next(fp.uuid for fp in read_board(text).footprints if fp.reference == "R2")
    group = render_group(BoardGroup("block:mcu", ident("group"), (part, *members)))
    board.write_text(insert_items(text, [*copper, group]), encoding="utf-8")
    return board


_OLD = (ident("in"), ident("down"))
_CORNER = (_held(_OLD[0], 35.16, 22, 40, 22), _held(_OLD[1], 40, 22, 40, 40))


def test_the_arc_of_a_block_is_in_its_group_and_locked_and_goes_with_the_block(tmp_path: Path) -> None:
    board = _with_block(tmp_path / "p.kicad_pcb", *_CORNER, members=_OLD)
    before = board.read_text(encoding="utf-8")
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData)
    assert (outcome.answer.value, outcome.data.arcs, outcome.data.not_written) == ("yes", 1, "")
    after = board.read_text(encoding="utf-8")
    copper = {item.uuid: item.locked for item in copper_items(after)}
    assert (len(copper), all(copper.values()), copper.keys() & set(_OLD)) == (3, True, set())
    (was,), (group,) = board_groups(before), board_groups(after)
    assert (group.name, group.uuid) == (was.name, was.uuid)
    assert set(group.members) == {was.members[0], *copper}
    assert [entry.what for entry in outcome.skipped] == ["block groups"]
    remove_blocks(board, ["mcu"], command="test")
    assert copper_items(board.read_text(encoding="utf-8")) == ()


def test_where_a_block_ends_at_a_corner_kicad_keeps_both_owners_apart(tmp_path: Path) -> None:
    loose = _held(ident("down"), 40, 22, 40, 40, locked=False)
    board = _with_block(tmp_path / "p.kicad_pcb", _CORNER[0], loose, members=_OLD[:1])
    before = board.read_bytes()
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData)
    said = "the two tracks are not in the same group (block:mcu, no group)"
    assert [bend.reason for bend in outcome.data.left] == [said]
    assert (outcome.answer.value, board.read_bytes()) == ("no", before)
    assert [entry.what for entry in outcome.skipped] == ["block groups"]


def test_new_copper_of_a_net_with_a_slash_stays_on_the_net_of_its_pads(tmp_path: Path) -> None:
    # on no pad: KiCad puts copper that touches a pad on the pad's net, whatever name the file gives it
    raw = "PWR{slash}S"
    copper = (_held(_OLD[0], 20, 45, 25, 45, net=raw), _held(_OLD[1], 25, 45, 25, 40, net=raw))
    board = _with_block(tmp_path / "p.kicad_pcb", *copper, members=_OLD, net=raw)
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData) and outcome.data.after is not None
    assert (outcome.answer.value, outcome.data.arcs) == ("yes", 1)
    assert outcome.data.after.unconnected == outcome.data.before.unconnected
    assert {item.net for item in copper_items(board.read_text(encoding="utf-8"))} == {raw}


def test_a_broken_block_group_is_refused_before_anything_runs(tmp_path: Path) -> None:
    board = _with_block(tmp_path / "p.kicad_pcb", *_CORNER, members=(*_OLD, ident("nothing")))
    before = board.read_bytes()
    with pytest.raises(InputError, match="broken block groups"):
        round_board_bends(board)
    assert board.read_bytes() == before


def test_a_block_kicads_save_takes_copper_from_is_not_written_and_the_report_stays(tmp_path: Path) -> None:
    # KiCad gives an item whose id is no UUID a new one, and the group then lists it no longer
    odd = _held("not-a-uuid", 10, 45, 15, 45, net="A")
    board = _with_block(tmp_path / "p.kicad_pcb", *_CORNER, odd, members=(*_OLD, "not-a-uuid"))
    before = board.read_bytes()
    outcome = round_board_bends(board)
    data = outcome.data
    assert isinstance(data, RoundData) and data.after is not None
    assert data.not_written == (
        "a routed block would not stay whole: block mcu: the track or via not-a-uuid of net A is gone"
    )
    assert (outcome.answer.value, data.arcs, data.write, board.read_bytes()) == ("no", 1, None, before)
    assert [entry.what for entry in outcome.skipped] == ["block groups"]


def test_a_board_without_blocks_skips_nothing(tmp_path: Path) -> None:
    assert round_board_bends(_routed(tmp_path / "p.kicad_pcb")).skipped == ()


def test_the_stairs_of_the_routers_grid_keep_their_way_and_only_their_corners_become_arcs(tmp_path: Path) -> None:
    points = [(35.16, 22.0), (35.16, 31.0), (40.0, 31.0), (40.0, 40.0)]
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    stairs = [_segment(*a, *b) for a, b in pairwise(points)]
    board.write_text(insert_items(board.read_text(encoding="utf-8"), stairs), encoding="utf-8")
    outcome = round_board_bends(board)
    assert isinstance(outcome.data, RoundData)
    assert (outcome.answer.value, outcome.data.arcs) == ("yes", 2)
    straight = [t for t in read_board(board.read_text(encoding="utf-8")).tracks if not t.is_arc]
    assert [t for t in straight if t.start.x != t.end.x and t.start.y != t.end.y] == []


def test_the_command_has_no_option_to_pull_tracks_straight_or_not(tmp_path: Path) -> None:
    board = _routed(tmp_path / "p.kicad_pcb")
    before = board.read_bytes()
    result = CliRunner().invoke(cli, ["board", "round-bends", str(board), "--no-straighten"], obj=build_testing)
    assert "no such option" in result.output.lower()
    assert (result.exit_code, board.read_bytes()) == (2, before)


def test_the_command_rounds_and_tells_of_nothing_else(tmp_path: Path) -> None:
    board = _routed(tmp_path / "p.kicad_pcb")
    result = CliRunner().invoke(cli, ["board", "round-bends", str(board), "--json-bare"], obj=build_testing)
    data = json.loads(result.stdout)
    assert (result.exit_code, data["arcs"]) == (0, 1)
    assert [name for name in data if "straight" in name] == []
