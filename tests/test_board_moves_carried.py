"""``board apply-moves`` takes a routed block along: its copper turned and shifted with its parts, whole, or nothing.

The two-block board (:mod:`routed_block_fixtures`). The router is the stand-in; the board each of its runs was given
lies in :meth:`moves_bench.MovesBench.given`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ground_via, ident
from board_fixtures import needs_cli_and_footprints
from moves_bench import MovesBench, members, moves_bench
from routed_block_fixtures import LEFT, LINK, group, places, routed_blocks_board, via

from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData
from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

_BY_NAME = BlockMove(block="left", shift=(5, 12))
_BY_PARTS = BlockMove(parts=("R2", "R1"), shift=(5, 12))
_TURNED = BlockMove(block="left", shift=(5, 12), rotate=90)


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    return moves_bench(tmp_path, monkeypatch)


def _lines(text: str, *names: str) -> list[str]:
    """The lines of ``text`` that hold one of the UUIDs of ``names``."""
    return [line for line in text.splitlines() if any(ident(name) in line for name in names)]


def _to_the_micron(points: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    return [(round(x, 3), round(y, 3)) for x, y in points]


@pytest.mark.parametrize("move", [_BY_NAME, _BY_PARTS], ids=["by name", "by its parts"])
def test_a_block_moved_whole_is_written_with_its_copper_locked_and_in_its_group(
    bench: MovesBench, move: BlockMove
) -> None:
    before = bench.written
    outcome, data = bench.apply(move)
    assert (outcome.answer, data.kept, data.not_written, data.copper_misfits) == (Answer.YES, True, "", [])
    assert set(data.moved) == {"R1", "R2"}
    for text in (bench.given(), bench.written):
        old, new = places(before), places(text)
        for name in LEFT:
            assert _to_the_micron(new[name]) == _to_the_micron((x + 5, y + 12) for x, y in old[name])
        assert set(LEFT) <= {item.uuid for item in copper_items(text) if item.locked}
        assert members(text, "left") == members(before, "left")
        assert (new[ident("b")], members(text, "right")) == (old[ident("b")], members(before, "right"))
    right = ("R3", "R4", "b", "group-right")
    assert _lines(bench.given(), *right) == _lines(before, *right), "byte for byte"
    assert outcome.skipped == ()
    assert LINK not in bench.given(), "the net between the blocks is routed anew"


def test_a_turned_block_takes_its_copper_round_with_it(bench: MovesBench) -> None:
    before = bench.written
    assert bench.apply(_TURNED)[1].kept
    old, new = places(before), places(bench.written)
    # a quarter turn counter-clockwise on screen about the middle (10, 12) of the two parts' courtyards, then the shift
    for name in LEFT:
        assert _to_the_micron(new[name]) == _to_the_micron((15 + (y - 12), 24 - (x - 10)) for x, y in old[name])
    pads = {
        pad.number: pad.centre for fp in read_board(bench.written).footprints if fp.reference == "R1" for pad in fp.pads
    }
    assert _to_the_micron(new[ident("a")])[0] == _to_the_micron([(pads["1"].x, pads["1"].y)])[0], (
        "the track still starts on R1's pad"
    )


def test_the_router_undoes_the_net_that_leaves_the_block_and_not_the_blocks_own(bench: MovesBench) -> None:
    bench.apply(_BY_NAME)
    undone = [run for run in bench.runs() if "--undo" in run]
    assert not [run for run in undone if "A" in run or "B" in run]
    assert any("LINK" in run for run in bench.runs())


@pytest.mark.parametrize("keep", list(Keep))
def test_block_copper_that_does_not_fit_answers_no_before_the_router_starts(bench: MovesBench, keep: Keep) -> None:
    bench.pcb.write_text(
        routed_blocks_board(via("v1", "LINK", 14, 22.5, locked=True), via("v2", "LINK", 13, 24, locked=True)),
        encoding="utf-8",
    )
    before = bench.written
    outcome, data = bench.apply(_BY_NAME, keep=keep)
    assert (outcome.answer, data.kept, data.after, data.misfits) == (Answer.NO, False, None, [])
    first, *more = data.copper_misfits
    assert more, "the premise: two of them"
    assert data.not_written == f"moved copper that does not fit: {first}; and {len(more)} more"
    assert (bench.runs(), bench.written) == ([], before)


def test_one_track_that_does_not_fit_is_told_without_a_count(bench: MovesBench) -> None:
    bench.pcb.write_text(routed_blocks_board(via("v2", "LINK", 14, 23.5, locked=True)), encoding="utf-8")
    data = bench.apply(_BY_NAME)[1]
    assert len(data.copper_misfits) == 1, "the premise: one of them"
    assert data.not_written == f"moved copper that does not fit: {data.copper_misfits[0]}"


def test_a_part_and_a_track_that_do_not_fit_are_both_told(bench: MovesBench) -> None:
    bench.pcb.write_text(routed_blocks_board(via("v1", "LINK", 14, 23, locked=True)), encoding="utf-8")
    data = bench.apply(BlockMove(block="left", shift=(5, 12)), BlockMove(parts=("R1", "R2"), shift=(20, -12)))[1]
    assert data.misfits and data.copper_misfits
    assert data.not_written == (
        f"moved parts that do not fit: {', '.join(data.misfits)}; "
        f"moved copper that does not fit: {data.copper_misfits[0]}"
        + (f"; and {len(data.copper_misfits) - 1} more" if len(data.copper_misfits) > 1 else "")
    )


def test_judge_moves_carries_the_block_as_apply_moves_does(bench: MovesBench) -> None:
    text = bench.written
    outcome = judge_board_moves(bench.pcb, bench.request(_BY_NAME), settings=bench.settings)
    assert isinstance(outcome.data, JudgeData) and outcome.data.moves is not None
    judged, judged_board = outcome.data.moves, bench.written
    bench.pcb.write_text(text, encoding="utf-8")
    applied_outcome, applied = bench.apply(_BY_NAME, keep=Keep.BETTER)
    same = {"seconds", "write", "not_written"}
    assert judged.model_dump(exclude=same) == applied.model_dump(exclude=same)
    assert applied.not_written == f"{judged.not_written}; keep always (--keep always) writes it all the same"
    assert (outcome.answer, outcome.skipped) == (applied_outcome.answer, applied_outcome.skipped)
    assert judged_board == bench.written


_A = "(start 14 22) (end 14 25) (width 0.25) (locked yes)"


@pytest.mark.parametrize("keep", list(Keep))
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (_A, "(start 9 10) (end 9 13) (width 0.25) (locked yes)"),
        (_A, _A.replace(" (locked yes)", "")),
        (f'{_A} (layer "F.Cu") (net "A")', f'{_A} (layer "F.Cu") (net "LINK")'),
    ],
    ids=["left behind", "unlocked", "on another net"],
)
def test_a_result_whose_block_copper_the_router_changed_is_not_written(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, keep: Keep, old: str, new: str
) -> None:
    monkeypatch.setenv("FAKE_KRT_SWAP", json.dumps([old, new]))
    before = bench.written
    outcome, data = bench.apply(_BY_NAME, keep=keep)
    assert old in bench.given(), "the premise: the router was given the track as the case names it"
    assert data.not_written.startswith("a routed block would not stay whole: block left: ")
    assert (outcome.answer, data.kept, data.write, bench.written) == (Answer.NO, False, None, before)


def test_ground_vias_that_give_way_are_counted_when_the_board_is_written_and_only_then(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    vias = (ground_via(14, 23, "g1"), ground_via(13, 24, "g2"), ground_via(45, 35, "far"))
    bench.pcb.write_text(routed_blocks_board(*vias), encoding="utf-8")
    before = bench.written
    monkeypatch.setenv("FAKE_KRT_LOSE", ident("a"))
    refused = bench.apply(_BY_NAME)[1]
    assert refused.after is not None
    assert (refused.kept, refused.deleted_ground, bench.written) == (False, [], before)
    monkeypatch.delenv("FAKE_KRT_LOSE")
    outcome, data = bench.apply(_BY_NAME)
    assert (outcome.answer, data.deleted_ground) == (Answer.YES, [ClearedNet(net="GND", tracks=0, vias=2)])
    held = {item.uuid for item in copper_items(bench.written)}
    assert held & {ident(name) for name in ("g1", "g2", "far")} == {ident("far")}


def test_a_ground_via_keeps_the_projects_clearance_from_a_moved_block(bench: MovesBench) -> None:
    """The via stands 0.48 mm beside the track where it comes to lie."""
    bench.pcb.write_text(routed_blocks_board(ground_via(14.9, 23.5, "near")), encoding="utf-8")
    classes = {"net_settings": {"classes": [{"name": "Default", "clearance": 0.6}]}}
    bench.pcb.with_suffix(".kicad_pro").write_text(json.dumps(classes), encoding="utf-8")
    assert bench.apply(_BY_NAME)[1].deleted_ground == [ClearedNet(net="GND", tracks=0, vias=1)]


@pytest.mark.parametrize(
    ("move", "where"),
    [(_BY_NAME, "left behind at the old place: "), (PartMove("R2", shift=(0, 2)), "left behind, in no group now: ")],
    ids=["carried", "routed again"],
)
def test_what_a_blocks_group_holds_besides_parts_and_copper_stays_and_is_named(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, move: BlockMove | PartMove, where: str
) -> None:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"A": [(9, 10, 9, 16)], "LINK": [(11, 10, 34, 10)]}))
    text = f'\t(gr_text "left" (at 5 5) (layer "F.SilkS") (uuid "{ident("text")}"))\n'
    line = f'\t(gr_line (start 5 6) (end 9 6) (layer "F.SilkS") (uuid "{ident("line")}"))\n'
    other = text.replace(ident("text"), ident("other"))
    plain = routed_blocks_board(text, line, other)
    groups = {
        group("left", *LEFT): group("left", *LEFT, ident("text"), ident("line")),
        group("right", ident("b")): group("right", ident("b"), ident("other")),
    }
    for old, new in groups.items():
        assert plain.count(old) == 1
        plain = plain.replace(old, new)
    bench.pcb.write_text(plain, encoding="utf-8")
    outcome, data = bench.apply(move, keep=Keep.ALWAYS)
    assert data.kept
    told = {entry.what: entry.reason for entry in outcome.skipped}
    assert told == {"group block:left": f"{where}2 of its members, no part, track or via (a text, a drawing, a zone)"}
    assert "(at 5 5 0)" in bench.written, "the text, as KiCad writes it"
    assert (ident("text") in members(bench.written, "left")) is (move is _BY_NAME)


def test_a_review_journal_of_an_earlier_version_reads_as_nothing_deleted_and_no_misfit(bench: MovesBench) -> None:
    dumped = bench.apply(_BY_NAME)[1].model_dump(exclude={"copper_misfits", "deleted_ground", "blocks"})
    read = MovesData.model_validate(dumped)
    assert (read.copper_misfits, read.deleted_ground, read.blocks) == ([], [], [])
