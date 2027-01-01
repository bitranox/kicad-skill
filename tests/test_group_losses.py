"""Every command that writes a board leaves the user's own KiCad groups whole and names what each of them lost.

The commands are those of ``test_board_changed_during_run.py``, which runs each of them so that it writes. The router
is the stand-in, which puts one new track on each net.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from board_fixtures import needs_cli_and_footprints, ring_board
from krt_fixtures import fake_build
from ring_block_fixtures import held_ring, poured, ring_track
from test_board_changed_during_run import QUIET, WITH_KICAD
from test_board_draw_kicad import NETS
from test_ground_vias_kicad import JOINT
from test_pcb_ground_lattice import drawn
from test_pcb_ground_lattice_kicad import board_file
from test_pcb_screw_rings import screw

from kicad_skill.adapters.operations.board_draw import draw_board_routes
from kicad_skill.adapters.operations.board_moves import MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.board_texts import TextsInput, place_board_texts
from kicad_skill.adapters.operations.ground_vias import GroundViasInput, place_ground_vias
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.route_blocks import route_blocks
from kicad_skill.adapters.operations.routing_inputs import DrawInput, Keep, RouteBlocksInput
from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.block_route import BlockTools
    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [*needs_cli_and_footprints, pytest.mark.os_posix]  # the stand-in router needs a POSIX symlink

_IN, _DOWN, _ALONE, _VIA = ident("in"), ident("down"), ident("alone"), ident("a via")
_GROUND = ident("a ground via")
_REASON = "it no longer holds {} it held before, and new copper is not put into it{}"
_EMPTY = "; it is empty, and KiCad drops an empty group when it saves the board"


def _grouped(path: Path, *groups: BoardGroup) -> Path:
    """The ring board: ``S`` drawn from R2 to R4 with a square corner, a lone track and a via of ``A``, ``groups``."""
    board = ring_board(path, nets=NETS)
    corner = [((35.16, 22), (40, 22), _IN), ((40, 22), (40, 40), _DOWN)]
    copper = [
        f'\t(segment (start {a} {b}) (end {c} {d}) (width 0.3) (layer "F.Cu") (net "S") (uuid "{name}"))\n'
        for (a, b), (c, d), name in corner
    ]
    via = f'\t(via (at 12 45) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "S") (uuid "{_VIA}"))\n'
    text = board.read_text(encoding="utf-8")
    items = [*copper, ring_track(_ALONE, 47, locked=False), via, *map(render_group, groups)]
    board.write_text(insert_items(text, items), encoding="utf-8")
    return board


def _part(path: Path, reference: str = "R3") -> str:
    found = read_board(ring_board(path, nets=NETS).read_text(encoding="utf-8")).footprints
    return next(fp.uuid for fp in found if fp.reference == reference)


def _members(board: Path) -> dict[str, set[str]]:
    return {group.name: set(group.members) for group in board_groups(board.read_text(encoding="utf-8"))}


def _told(outcome: Outcome) -> dict[str, str]:
    told = [(one.what, one.reason) for one in outcome.skipped if one.what.startswith("group ")]
    assert len(dict(told)) == len(told), "each group is named once, though a staged copy lost its members too"
    return dict(told)


#: The commands of the table that take copper of ``S`` off the board.
_DELETES_S = {"route-undo", "steer-routes", "round-bends"}


@pytest.mark.parametrize("name", WITH_KICAD)
def test_no_command_leaves_a_dead_member_and_each_loss_is_named(tmp_path: Path, name: str) -> None:
    part = _part(tmp_path / "ids" / "p.kicad_pcb")
    group = BoardGroup("my S", ident("my"), (_IN, _DOWN, _VIA, ident("dead before"), part))
    board = _grouped(tmp_path / "b" / "p.kicad_pcb", group)
    if name == "ground-vias":
        poured(board)
    outcome = WITH_KICAD[name](board, fake_build(tmp_path / "cache"))
    assert outcome.data.model_dump().get("not_written", "") == "", outcome.data
    text = board.read_text(encoding="utf-8")
    ids = {item.uuid for item in copper_items(text)} | {part}
    kept = _members(board)["my S"]
    assert kept <= ids
    before = {_IN, _DOWN, _VIA}
    gone = before - ids
    assert bool(gone) is (name in _DELETES_S)
    if gone:
        if name == "round-bends":
            assert kept - before - {part}, "the new tracks took the place of the old ones"
            assert _told(outcome) == {}
        else:
            tracks, vias = len(gone - {_VIA}), len(gone & {_VIA})
            said = " and ".join(f"{n} {word}{'s' * (n > 1)}" for n, word in ((tracks, "track"), (vias, "via")) if n)
            assert _told(outcome) == {"group my S": _REASON.format(said, "")}
            assert kept == ids & {*before, part}, "no new copper is in it"
    else:
        assert _told(outcome) == {}
        assert kept == {*before, part}


@pytest.mark.parametrize("group", ["my S", "kicad_skill:ring H1"])
def test_an_undo_that_empties_a_group_says_so(tmp_path: Path, group: str) -> None:
    """The group another command draws its ring in is told too: only that command draws the ring anew."""
    board = _grouped(tmp_path / "p.kicad_pcb", BoardGroup(group, ident("my"), (_IN, _DOWN)))
    outcome = WITH_KICAD["route-undo"](board, fake_build(tmp_path / "cache"))
    assert outcome.answer is Answer.YES
    ((what, reason),) = _told(outcome).items()
    assert what == f"group {group}" and reason.startswith(_REASON.format("2 tracks", ""))
    assert ("the group is gone" in reason) is (group not in _members(board))


def test_a_drawing_that_replaces_a_net_names_the_group_and_one_that_adds_does_not(tmp_path: Path) -> None:
    part = _part(tmp_path / "ids" / "p.kicad_pcb")
    route = {"net": "A", "width": 0.3, "legs": [{"layer": "F.Cu", "points": [(10, 44), (15, 44)]}]}
    told: list[dict[str, str]] = []
    for replace in (True, False):
        group = BoardGroup("mine", ident("my"), (_ALONE, part))
        board = _grouped(tmp_path / str(replace) / "p.kicad_pcb", group)
        drawing = DrawInput.model_validate({"routes": [{**route, "replace": replace}], "keep": "always"})
        outcome = draw_board_routes(board, drawing)
        assert outcome.answer is Answer.YES
        told.append(_told(outcome))
        assert _members(board)["mine"] == ({part} if replace else {_ALONE, part})
    assert told == [{"group mine": _REASON.format("1 track", "")}, {}]


def test_moving_a_part_names_the_group_its_old_tracks_were_in(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb", members=(), nets={"D": "A"})
    text = board.read_text(encoding="utf-8")
    part = next(fp.uuid for fp in read_board(text).footprints if fp.reference == "R4")
    track = ring_track(_ALONE, 47, locked=False)
    unlocked = text.replace(" (locked yes)", "")
    mine = render_group(BoardGroup("mine", ident("my"), (_ALONE, part)))
    board.write_text(insert_items(unlocked, [track, mine]), encoding="utf-8")
    moves = MovesRequest(moves=(PartMove("R1", shift=(0.0, 2.0)),), order=OrderRequest(), keep=Keep.ALWAYS)
    outcome = apply_board_moves(board, moves, settings=fake_build(tmp_path / "cache"))
    assert outcome.answer is Answer.YES, outcome.data
    assert _told(outcome) == {"group mine": _REASON.format("1 track", "")}
    assert _members(board)["mine"] == {part}


def test_ground_vias_leave_the_users_group_a_ground_via_is_in_whole(tmp_path: Path) -> None:
    part = _part(tmp_path / "ids" / "p.kicad_pcb")
    board = poured(_grouped(tmp_path / "p.kicad_pcb", BoardGroup("mine", ident("my"), (_GROUND, part))))
    via = f'\t(via (at 50 12) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") (uuid "{_GROUND}"))\n'
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [via]), encoding="utf-8")
    outcome = WITH_KICAD["ground-vias"](board, fake_build(tmp_path / "cache"))
    assert outcome.answer is Answer.YES, outcome.data
    assert _told(outcome) == {}
    assert _members(board)["mine"] == {_GROUND, part}
    assert f'(uuid "{_GROUND}")' in board.read_text(encoding="utf-8")


@pytest.mark.parametrize("change", [{"spacing": 9.0}, {"rings": False}, {"remove": True}])
def test_the_rings_ground_vias_draws_anew_or_takes_away_are_no_loss_of_the_users(
    tmp_path: Path, change: dict[str, object]
) -> None:
    board = board_file(tmp_path, drawn(screw("H1", (44, 34)), JOINT))
    assert place_ground_vias(board, GroundViasInput(spacing=8.0)).answer is Answer.YES
    ring = _members(board)["kicad_skill:ring H1"]
    board.write_text(_other_ids(board.read_text(encoding="utf-8"), ring), encoding="utf-8")
    outcome = place_ground_vias(board, GroundViasInput.model_validate(change))
    assert outcome.answer is Answer.YES, outcome.data
    assert not _members(board).get("kicad_skill:ring H1", set()) & {_other(one) for one in ring}
    assert _told(outcome) == {}


@pytest.mark.parametrize("texts", [{"parts": [{"ref": "R1", "text": "OUT", "side": "back"}]}, {}])
def test_the_texts_place_texts_prints_anew_or_takes_away_are_no_loss_of_the_users(
    tmp_path: Path, texts: dict[str, object]
) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text(QUIET["place-texts"].text, encoding="utf-8")
    assert QUIET["place-texts"].run(board, False).answer is Answer.YES
    printed = _members(board)["kicad_skill:texts"]
    mine = render_group(BoardGroup("mine", ident("my"), (*printed,)))
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [mine]), encoding="utf-8")
    outcome = place_board_texts(board, TextsInput.model_validate(texts))
    assert outcome.answer is Answer.YES, outcome.data
    assert _members(board)["mine"] == set()
    assert _told(outcome) == {"group mine": _REASON.format(f"{len(printed)} other item", _EMPTY)}


def _other(name: str) -> str:
    return ident(f"other {name}")


def _other_ids(text: str, names: set[str]) -> str:
    """``text`` with other UUIDs for ``names``, as if an earlier version had drawn them."""
    for name in names:
        text = text.replace(name, _other(name))
    return text


def _no_tools() -> BlockTools:
    raise AssertionError("nothing is routed")


def test_a_removed_block_names_the_groups_that_listed_its_track_or_its_group(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    track = next(group.members[1] for group in board_groups(board.read_text(encoding="utf-8")))
    groups = (BoardGroup("track", ident("one"), (track,)), BoardGroup("outer", ident("two"), (ident("group"),)))
    text = insert_items(board.read_text(encoding="utf-8"), [render_group(group) for group in groups])
    board.write_text(text, encoding="utf-8")
    outcome = route_blocks(board, RouteBlocksInput(remove=("mcu",)), tools=_no_tools)
    assert outcome.answer is Answer.YES
    assert _told(outcome) == {
        "group track": _REASON.format("1 track", _EMPTY),
        "group outer": _REASON.format("1 group", _EMPTY),
    }
    assert _members(board) == {"track": set(), "outer": set()}


@pytest.mark.parametrize("name", [name for name in QUIET if name != "judge-moves"])
def test_a_command_that_deletes_nothing_names_no_group(tmp_path: Path, name: str) -> None:
    board = tmp_path / "b.kicad_pcb"
    group = render_group(BoardGroup("mine", ident("my"), ("dead before",)))
    board.write_text(insert_items(QUIET[name].text, [group]), encoding="utf-8")
    outcome = QUIET[name].run(board, False)
    assert outcome.answer is Answer.YES, outcome.data
    assert _told(outcome) == {}
    assert _members(board)["mine"] == set()
