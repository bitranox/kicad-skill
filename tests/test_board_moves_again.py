"""``board apply-moves`` of a part of a routed block: the block is routed again on its cut-out, then what leaves it.

The two-block board (:mod:`routed_block_fixtures`). The router is the stand-in, which draws the tracks a test gives it:
by default those that join each net where R2, and R4, stand 2 mm further down.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ground_via, grouped_part, ident
from board_fixtures import needs_cli_and_footprints
from moves_bench import MovesBench, is_cut_out, members, moves_bench
from role_fixtures import cap, ic, pad
from routed_block_fixtures import LEFT, crowded_r2_board, group, outlined_blocks_board, places, track

from kicad_skill.adapters.operations.block_route import FaultKind
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

_R2 = PartMove("R2", shift=(0, 2))
_R4 = PartMove("R4", shift=(0, 2))
_TRACKS = {
    "A": [(9, 10, 9, 12.5), (9, 12.5, 9, 16)],
    "B": [(36, 10, 36, 16)],
    "LINK": [(11, 10, 34, 10)],
}
#: The second track the router draws for ``A``.
_SECOND = "(start 9 12.5) (end 9 16)"


def _draws(monkeypatch: pytest.MonkeyPatch, **tracks: Sequence[tuple[float, float, float, float]]) -> None:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({**_TRACKS, **tracks}))


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    _draws(monkeypatch)
    made = moves_bench(tmp_path, monkeypatch)
    made.pcb.write_text(outlined_blocks_board(), encoding="utf-8")
    return made


def _on_the_board(bench: MovesBench) -> list[int]:
    return [at for at in range(len(bench.runs())) if not is_cut_out(bench.given(at))]


def _first_on_the_board(bench: MovesBench) -> str:
    """The board the first run after the cut-outs was given."""
    return bench.given(_on_the_board(bench)[0])


def _copper(text: str, block: str) -> set[str]:
    return {item.uuid for item in copper_items(text)} & members(text, block)


def _kinds(data: MovesData) -> dict[str, list[FaultKind]]:
    return {block.name: [fault.kind for fault in block.faults] for block in data.blocks}


@pytest.mark.parametrize("keep", list(Keep))
def test_a_moved_part_of_a_block_has_the_block_routed_again_and_then_what_leaves_it(
    bench: MovesBench, keep: Keep
) -> None:
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    before = bench.written
    outcome, data = bench.apply(_R2, keep=keep)
    compared = 0 if keep is Keep.ALWAYS else 1
    assert bench.cut_outs() == [["A"]] * (1 + compared), "the block's own net, and nothing of the other block"
    given, written = _first_on_the_board(bench), bench.written
    for text in (given, written):
        new = _copper(text, "left")
        assert len(new) == 2 and not new & set(LEFT)
        assert new <= {item.uuid for item in copper_items(text) if item.locked}
        assert members(text, "left") == {ident("R1"), ident("R2"), *new}
        assert members(text, "right") == {ident("R3"), ident("R4"), ident("b")}
        assert places(text)[ident("b")] == places(before)[ident("b")]
    for name in ("R3", "R4", "b", "group-right"):
        old, now = ([line for line in text.splitlines() if ident(name) in line] for text in (before, given))
        assert old and now == old, "byte for byte"
    assert any("LINK" in bench.runs()[at] for at in _on_the_board(bench)), "LINK is on R1, which did not move"
    assert (data.moved, _kinds(data), data.not_written) == (["R2"], {"left": []}, "")
    assert (outcome.answer, data.kept, [block.written for block in data.blocks]) == (Answer.YES, True, [True])


def test_the_cut_out_and_the_board_hold_no_loose_copper_of_the_blocks_nets(bench: MovesBench) -> None:
    loose = track("loose", "A", (9, 12), (7, 12))
    bench.pcb.write_text(outlined_blocks_board(loose), encoding="utf-8")
    assert bench.apply(_R2)[1].kept
    assert [ident("loose") in bench.given(at) for at in range(len(bench.runs()))] == [False] * len(bench.runs())


def test_locked_loose_copper_of_the_blocks_net_stays_and_the_block_has_a_fault(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's track lies apart from the block's, so the net is in two pieces inside the block."""
    kept = track("kept", "A", (9, 12.5), (9, 13), locked=True)
    _draws(monkeypatch, A=[(9, 10, 9, 11)])
    bench.pcb.write_text(outlined_blocks_board(kept), encoding="utf-8")
    before = bench.written
    outcome, data = bench.apply(_R2, keep=Keep.BETTER)
    assert FaultKind.OPEN_NET in _kinds(data)["left"]
    assert (outcome.answer, data.kept, bench.written) == (Answer.NO, False, before)
    assert data.not_written.startswith("block left was routed again with a fault: ") and (
        "not connected inside the block: A" in data.not_written
    )
    assert data.after is not None and [block.written for block in data.blocks] == [False]
    outcome, data = bench.apply(_R2)
    assert (outcome.answer, data.kept, data.not_written) == (Answer.YES, True, "")
    assert FaultKind.OPEN_NET in _kinds(data)["left"] and [block.written for block in data.blocks] == [True]
    assert ident("kept") in bench.written
    assert any(entry.what == "net A" for entry in outcome.skipped), outcome.skipped


@pytest.mark.parametrize("keep", list(Keep))
def test_a_track_of_the_new_block_the_router_drops_afterwards_is_a_loss(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, keep: Keep
) -> None:
    monkeypatch.setenv("FAKE_KRT_LOSE", _SECOND)
    before = bench.written
    outcome, data = bench.apply(_R2, keep=keep)
    assert _SECOND in _first_on_the_board(bench), "the premise: the block was routed with it"
    assert data.not_written.startswith("a routed block would not stay whole: block left: ")
    assert "is gone" in data.not_written
    assert (outcome.answer, data.kept, data.write, bench.written) == (Answer.NO, False, None, before)
    assert [block.written for block in data.blocks] == [False]


@pytest.mark.parametrize("keep", list(Keep))
def test_a_track_of_the_new_block_that_ends_up_on_another_net_is_a_loss(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, keep: Keep
) -> None:
    on_a = f'{_SECOND} (width 0.25) (locked yes) (layer "F.Cu") (net "A")'
    monkeypatch.setenv("FAKE_KRT_SWAP", json.dumps([on_a, on_a.replace('"A"', '"LINK"')]))
    before = bench.written
    data = bench.apply(_R2, keep=keep)[1]
    assert on_a in _first_on_the_board(bench), "the premise"
    assert data.not_written.startswith("a routed block would not stay whole: block left: ")
    assert (data.kept, bench.written) == (False, before)


def test_ground_vias_the_new_block_copper_needs_gone_are_counted_with_those_a_carried_block_took(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``left`` is routed over g1; ``right`` comes to lie on g2; far stands clear."""
    vias = (ground_via(9, 12, "g1"), ground_via(36, 24, "g2"), ground_via(45, 35, "far"))
    bench.pcb.write_text(outlined_blocks_board(*vias), encoding="utf-8")
    moves = (_R2, BlockMove(block="right", shift=(0, 12)))
    refused = bench.apply(*moves, BlockMove(block="right", shift=(100, 0)))[1]
    assert (refused.kept, refused.deleted_ground) == (False, [])
    data = bench.apply(*moves)[1]
    assert (data.kept, data.deleted_ground) == (True, [ClearedNet(net="GND", tracks=0, vias=2)])
    held = {item.uuid for item in copper_items(bench.written)}
    assert held & {ident(name) for name in ("g1", "g2", "far")} == {ident("far")}


@pytest.mark.parametrize("keep", list(Keep))
def test_a_block_the_router_fails_on_is_not_written_and_nothing_else_is_routed(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, keep: Keep
) -> None:
    kept = track("kept", "LINK", (11, 10), (11, 7), locked=True)
    bench.pcb.write_text(outlined_blocks_board(kept), encoding="utf-8")
    monkeypatch.setenv("FAKE_KRT_FAIL", "A")
    before = bench.written
    outcome, data = bench.apply(_R2, keep=keep)
    assert [block.name for block in data.blocks] == ["left"]
    ((fault,),) = [block.faults for block in data.blocks]
    assert fault.kind is FaultKind.ROUTER_FAILED
    assert data.not_written == f"block left could not be routed again: {fault.message}"
    assert (outcome.answer, data.kept, data.after, data.write) == (Answer.NO, False, None, None)
    assert [block.written for block in data.blocks] == [False]
    assert len(bench.runs()) == 1 and is_cut_out(bench.given())
    assert bench.written == before
    assert [entry.what for entry in outcome.skipped] == ["net LINK"], "what stays is told all the same"


def test_a_board_the_guard_refuses_after_the_run_has_no_block_written(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    vias = ground_via(9, 12, "g1")
    bench.pcb.write_text(outlined_blocks_board(vias), encoding="utf-8")
    before = bench.written
    monkeypatch.setenv("FAKE_KRT_TOUCH", str(bench.folder / "~b.kicad_pcb.lck"))
    outcome, data = bench.apply(_R2)
    assert data.write is not None and not data.write.written
    assert (outcome.answer, data.kept, data.deleted_ground, bench.written) == (Answer.NO, False, [], before)
    assert [(block.name, block.written) for block in data.blocks] == [("left", False)]


def test_a_list_that_tears_two_blocks_routes_both(bench: MovesBench) -> None:
    data = bench.apply(_R4, _R2)[1]
    assert bench.cut_outs() == [["A"], ["B"]]
    assert (data.kept, _kinds(data)) == (True, {"left": [], "right": []})
    assert ident("b") not in bench.written


def test_a_list_that_carries_one_block_and_tears_the_other_does_each(bench: MovesBench) -> None:
    old = places(bench.written)[ident("b")]
    data = bench.apply(_R2, BlockMove(block="right", shift=(0, 12)))[1]
    assert bench.cut_outs() == [["A"]]
    assert (data.kept, _kinds(data)) == (True, {"left": []})
    new = places(bench.written)[ident("b")]
    assert [(round(x, 3), round(y, 3)) for x, y in new] == [(x, y + 12) for x, y in old]
    assert _copper(bench.written, "right") == {ident("b")}


def _with_id(item: str, name: str) -> str:
    return item.replace('(layer "F.Cu")', f'(layer "F.Cu") (uuid "{ident(name)}")', 1)


@pytest.mark.parametrize("along", [True, False])
def test_a_capacitor_of_a_block_taken_along_by_a_part_outside_has_its_block_routed_again(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, *, along: bool
) -> None:
    """U1 is in no block; its capacitor C1 is in ``cap`` with R7."""
    parts = tuple(map(ident, ("C1", "R7", "supply")))
    text = outlined_blocks_board(
        _with_id(ic("U1", 20, 28), "U1"),
        _with_id(cap("C1", 14.5, 28, "100n"), "C1"),
        grouped_part("R7", 14.5, 32, pad("1", -1, 0, "+5V"), pad("2", 1, 0, "X")),
        track("supply", "+5V", (13.5, 28), (13.5, 32), locked=True),
        render_group(BoardGroup("block:cap", ident("group-cap"), parts)),
    )
    bench.pcb.write_text(text, encoding="utf-8")
    _draws(monkeypatch, **{"+5V": [(13.5, 26, 13.5, 32)]})
    order = OrderRequest(given=GivenRoles(blocks={**BLOCKS, "C1": "cap", "R7": "cap"}))
    request = MovesRequest(moves=(PartMove("U1", shift=(0, -2), caps_along=along),), order=order, keep=Keep.ALWAYS)
    data = apply_board_moves(bench.pcb, request, settings=bench.settings).data
    assert isinstance(data, MovesData) and data.kept, data
    assert data.moved == (["U1", "C1"] if along else ["U1"])
    assert bench.cut_outs() == ([["+5V"]] if along else [])
    assert _kinds(data) == ({"cap": []} if along else {})
    assert (ident("supply") in members(bench.written, "cap")) == (not along)
    at = {part.reference: (part.position.x, part.position.y) for part in read_board(bench.written).footprints}
    assert at["C1"] == ((14.5, 26) if along else (14.5, 28))


def test_a_misfit_is_refused_before_the_cut_out_is_routed(bench: MovesBench) -> None:
    before = bench.written
    outcome, data = bench.apply(PartMove("R2", shift=(0, -4)))
    assert data.misfits, "the premise: R2 stands on R1"
    assert (outcome.answer, data.after, data.blocks) == (Answer.NO, None, [])
    assert (bench.runs(), bench.written) == ([], before)


def test_judge_moves_does_the_same_on_a_routed_copy(bench: MovesBench) -> None:
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    text = bench.written
    outcome = judge_board_moves(bench.pcb, bench.request(_R2), settings=bench.settings)
    assert isinstance(outcome.data, JudgeData) and outcome.data.moves is not None
    judged, judged_board = outcome.data.moves, bench.written
    bench.pcb.write_text(text, encoding="utf-8")
    applied_outcome, applied = bench.apply(_R2, keep=Keep.BETTER)
    assert (judged.kept, applied.kept) == (True, True)
    assert bench.cut_outs() == [["A"]] * 4, "each command: with the move, then without it to compare with"
    same = {"seconds", "write", "blocks"}
    assert judged.model_dump(exclude=same) == applied.model_dump(exclude=same)
    ours, theirs = ([b.model_dump(exclude={"seconds"}) for b in data.blocks] for data in (judged, applied))
    assert ours == theirs
    assert (outcome.answer, outcome.skipped) == (applied_outcome.answer, applied_outcome.skipped)
    assert sorted(places(judged_board).values()) == sorted(places(bench.written).values())


def test_a_judged_copy_whose_new_block_lost_a_track_stays_as_it_was(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KRT_LOSE", _SECOND)
    before = bench.written
    outcome = judge_board_moves(bench.pcb, bench.request(_R2), settings=bench.settings)
    assert isinstance(outcome.data, JudgeData) and outcome.data.moves is not None
    assert outcome.data.moves.not_written.startswith("a routed block would not stay whole: block left: ")
    assert (outcome.answer, bench.written) == (Answer.NO, before)


def test_a_part_of_a_block_without_copper_moves_as_one_in_no_block_and_its_group_stays(bench: MovesBench) -> None:
    """The user took the copper of ``left`` away by hand and left the group."""
    lines = outlined_blocks_board().splitlines(keepends=True)
    bare = "".join(line for line in lines if not any(f'(uuid "{one}")' in line for one in LEFT))
    bare = bare.replace(group("left", *LEFT), group("left"))
    bench.pcb.write_text(bare, encoding="utf-8")
    assert members(bare, "left") == {ident("R1"), ident("R2")}, "the premise"
    data = bench.apply(_R2)[1]
    assert (data.kept, data.not_written, data.blocks, bench.cut_outs()) == (True, "", [], [])
    assert members(bench.written, "left") == {ident("R1"), ident("R2")}


def test_a_board_with_no_torn_block_reports_none(bench: MovesBench) -> None:
    data = bench.apply(BlockMove(block="left", shift=(5, 12)))[1]
    assert (data.kept, data.blocks, bench.cut_outs()) == (True, [], [])


def test_the_moved_part_stands_where_the_move_puts_it(bench: MovesBench) -> None:
    bench.apply(_R2)
    at = {part.reference: (part.position.x, part.position.y) for part in read_board(bench.written).footprints}
    assert (at["R1"], at["R2"]) == ((10, 10), (10, 16))
