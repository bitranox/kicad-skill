"""``board apply-review`` with calls that move a routed block: carried whole, or routed again once after the last call.

The two-block board (:mod:`routed_block_fixtures`) with a netlist that names the blocks, the stand-in router and a
proposal whose list was edited. A list is judged, stored, and only then written with ``accept``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ground_via, ident
from board_fixtures import needs_cli_and_footprints
from moves_bench import MovesBench, members, moves_bench
from proposal_fixtures import proposal_of
from role_fixtures import netlist_file, pad, part
from routed_block_fixtures import LEFT, crowded_r2_board, outlined_blocks_board, places, track

from kicad_skill.adapters.operations.block_route import FaultKind
from kicad_skill.adapters.operations.board_score import MoveScore
from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.adapters.operations.proposal import ChangeCall, Proposal, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES, REJUDGED_FOLDER
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.routing_inputs import BlockMoveInput, PartMoveInput
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.moves import BlockMove

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]


def _block(name: str, x: float, y: float) -> ChangeCall:
    return ChangeCall(moves=(BlockMoveInput(block=name, shift=(x, y)),))


def _part(reference: str, x: float, y: float) -> ChangeCall:
    return ChangeCall(moves=(PartMoveInput(reference=reference, shift=(x, y)),))


_R2 = _part("R2", 0, 2)
#: Tracks that join each net where R2 stands 2 mm further down.
_TRACKS = {"A": [(9, 10, 9, 12.5), (9, 12.5, 9, 16)], "B": [(36, 10, 36, 14)], "LINK": [(11, 10, 34, 10)]}
_SECOND = "(start 9 12.5) (end 9 16)"


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps(_TRACKS))
    made = moves_bench(tmp_path, monkeypatch)
    made.pcb.write_text(outlined_blocks_board(), encoding="utf-8")
    return made


def _proposal(bench: MovesBench, *calls: ChangeCall) -> Proposal:
    """A proposal whose list was edited to ``calls``."""
    netlist = netlist_file(bench.pcb.with_suffix(".net"), {**BLOCKS, "R9": ""})
    proposal = proposal_of(bench.pcb, (_part("R4", 0, 9),), netlist=netlist)
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes(calls))
    return proposal


def _apply(bench: MovesBench, proposal: Proposal, *, accept: bool = False) -> tuple[Outcome, ApplyReviewData]:
    outcome = apply_review(proposal.folder, settings=bench.settings, accept=accept)
    assert isinstance(outcome.data, ApplyReviewData), outcome.data
    return outcome, outcome.data


def _refused(bench: MovesBench, *calls: ChangeCall) -> tuple[Outcome, ApplyReviewData]:
    """The answer to the edited list ``calls``, which stores nothing and leaves the board as it was."""
    before, proposal = bench.written, _proposal(bench, *calls)
    outcome, data = _apply(bench, proposal)
    assert (outcome.answer, data.rejudged, data.deleted_ground, bench.written) == (Answer.NO, None, [], before)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert not any(block.written for block in data.blocks)
    return outcome, data


def test_a_block_one_call_carries_and_a_later_one_tears_is_routed_again_once(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({**_TRACKS, "A": [(9, 12, 9, 18)], "LINK": [(11, 12, 34, 10)]}))
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    data = _apply(bench, _proposal(bench, _block("left", 0, 2), _R2))[1]
    assert bench.cut_outs() == [["A"], ["A"]], "once for the whole list, once for the board without the moves"
    assert [(block.name, block.faults, block.written) for block in data.blocks] == [("left", [], False)]
    assert data.after is not None and data.cumulative == [data.after]


def test_a_list_that_routes_a_block_again_is_stored_and_accepted(bench: MovesBench) -> None:
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    before, proposal = bench.written, _proposal(bench, _R2)
    outcome, data = _apply(bench, proposal)
    assert (outcome.answer, data.step, data.not_written) == (Answer.NO, ApplyStep.REJUDGED, "")
    assert bench.written == before
    outcome, data = _apply(bench, proposal, accept=True)
    assert (outcome.answer, data.step, data.not_written) == (Answer.YES, ApplyStep.WRITTEN, "")
    new = members(bench.written, "left") - {ident("R1"), ident("R2")}
    assert len(new) == 2 and not new & set(LEFT)
    assert places(bench.written)[ident("b")] == places(before)[ident("b")]


def test_a_list_that_carries_a_block_is_stored_and_accepted(bench: MovesBench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"LINK": [(26, 10, 34, 10)]}))
    old, proposal = places(bench.written), _proposal(bench, _block("left", 5, 0), _block("left", 10, 0))
    outcome, data = _apply(bench, proposal)
    assert (data.step, data.blocks, bench.cut_outs()) == (ApplyStep.REJUDGED, [], []), data
    outcome, data = _apply(bench, proposal, accept=True)
    assert (outcome.answer, data.step) == (Answer.YES, ApplyStep.WRITTEN)
    now = places(bench.written)
    for name in LEFT:
        assert [(round(x, 3), round(y, 3)) for x, y in now[name]] == [(x + 15, y) for x, y in old[name]]


def _reaching_out(bench: MovesBench) -> None:
    """``right`` with a track from R4.1 at (36, 14) to (20, 14), and R9 in no block."""
    text, old = outlined_blocks_board(part("R9", 40, 33, pad("1", 0, 0, "GND"))), "(start 36 10) (end 36 14)"
    assert text.count(old) == 1
    bench.pcb.write_text(text.replace(old, "(start 36 14) (end 20 14)"), encoding="utf-8")


@pytest.mark.parametrize("others_after", [False, True])
def test_a_block_one_call_puts_onto_another_calls_block_is_refused_before_the_router_starts(
    bench: MovesBench, *, others_after: bool
) -> None:
    """Also when the last call moves something else, which has no clash of its own."""
    calls = [_block("right", 0, -1.5), _block("left", 12.5, 0)]
    if others_after:
        calls.append(_part("R9", 1, 0))
    _reaching_out(bench)
    _, data = _refused(bench, *calls)
    assert data.step is ApplyStep.NOT_BETTER
    assert isinstance(data.before, MoveScore) and isinstance(data.after, MoveScore), "the keys are shown"
    assert (data.cumulative, data.unmoved) == ([data.after], None)
    assert data.after.unconnected > data.before.unconnected, "LINK is off the board, and nothing routed it again"
    clash = "the track of net A at (21.5, 10) lies on the track of net B at (36, 12.5)"
    assert clash in data.copper_misfits
    assert (
        data.not_written.startswith("moved copper that does not fit: ") and data.copper_misfits[0] in data.not_written
    )
    assert data.not_written.endswith("the board with the moves applied and the moved parts' nets left unrouted")
    assert bench.runs() == []


def test_a_clash_a_middle_call_leaves_and_a_later_one_clears_is_none(bench: MovesBench) -> None:
    other = track("x", "OTHER", (5, 25), (12, 25), locked=True)
    bench.pcb.write_text(outlined_blocks_board(other), encoding="utf-8")
    assert bench.apply(BlockMove(block="left", shift=(0, 12)))[1].copper_misfits, "the premise"
    _, data = _apply(bench, _proposal(bench, _block("left", 0, 12), _block("left", 0, -10)))
    assert data.copper_misfits == [] and data.after is not None


def test_a_ground_via_at_a_place_a_call_only_passed_stays(bench: MovesBench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first call puts ``left`` on one via, the second takes it on to another; only the last place counts."""
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"LINK": [(11, 16, 34, 10)]}))
    passed, there = ground_via(9, 24, "passed"), ground_via(9, 18, "there")
    bench.pcb.write_text(outlined_blocks_board(passed, there), encoding="utf-8")
    proposal = _proposal(bench, _block("left", 0, 12), _block("left", 0, -6))
    _, data = _apply(bench, proposal)
    assert (data.step, data.deleted_ground) == (ApplyStep.REJUDGED, [ClearedNet(net="GND", tracks=0, vias=1)])
    assert _apply(bench, proposal, accept=True)[1].step is ApplyStep.WRITTEN
    vias = {ident("passed"), ident("there")} & {item.uuid for item in copper_items(bench.written)}
    assert vias == {ident("passed")}


def test_a_ground_track_at_a_place_a_call_only_passed_is_there_when_the_list_is_routed(bench: MovesBench) -> None:
    tracks = track("own", "GND", (25, 30), (25, 28)), track("passed", "GND", (25, 35), (22, 35))
    lone = part("R9", 25, 30, pad("1", 0, 0, "GND"), pad("2", 2, 0, "LINK"))
    bench.pcb.write_text(outlined_blocks_board(lone, *tracks), encoding="utf-8")
    _apply(bench, _proposal(bench, _part("R9", 0, 5), _part("R9", 5, 0)))
    assert [ident(name) in bench.given(0) for name in ("own", "passed")] == [False, True]


def test_a_part_that_does_not_fit_is_routed_and_then_refused(bench: MovesBench) -> None:
    _, data = _refused(bench, _part("R2", 0, -4))
    assert (data.step, data.misfits[:1], data.copper_misfits) == (ApplyStep.NOT_BETTER, ["R2"], [])
    assert data.after is not None or data.blocks, "the router ran"


def test_a_block_that_could_not_be_routed_again_ends_the_run(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = track("kept", "LINK", (11, 10), (11, 7), locked=True)
    bench.pcb.write_text(outlined_blocks_board(kept), encoding="utf-8")
    monkeypatch.setenv("FAKE_KRT_FAIL", "A")
    outcome, data = _refused(bench, _R2)
    ((fault,),) = [block.faults for block in data.blocks]
    assert fault.kind is FaultKind.ROUTER_FAILED
    assert data.not_written == f"block left could not be routed again: {fault.message}"
    assert (data.step, data.before, data.after) == (ApplyStep.BLOCK_NOT_WHOLE, None, None)
    assert len(bench.runs()) == 1, "nothing else is routed"
    assert [entry.what for entry in outcome.skipped] == ["net LINK"]


def test_a_block_routed_again_with_a_fault_is_not_stored_though_the_key_came_out_better(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``LINK`` is open on the old board, so the fault alone keeps the new one from being stored."""
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({**_TRACKS, "A": [(9, 10, 9, 11)]}))
    bench.pcb.write_text(_without_links(bench.written), encoding="utf-8")
    _, data = _refused(bench, _R2)
    assert isinstance(data.before, MoveScore) and isinstance(data.after, MoveScore)
    assert data.after.key() < data.before.key(), "the premise"
    assert data.step is ApplyStep.NOT_BETTER
    assert data.not_written.startswith("block left was routed again with a fault: ")
    assert "not connected inside the block: A" in data.not_written


def _without_links(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if ident("link") not in line) + "\n"


def test_a_track_of_the_new_block_the_last_run_drops_is_a_loss(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KRT_LOSE", _SECOND)
    _, data = _refused(bench, _R2)
    assert (data.step, [block.faults for block in data.blocks]) == (ApplyStep.BLOCK_NOT_WHOLE, [[]])
    assert data.not_written.startswith("a routed block would not stay whole: block left: ")
    assert "is gone" in data.not_written and data.after is not None


def test_ground_vias_that_give_way_are_counted_on_the_stored_board(bench: MovesBench) -> None:
    vias = (ground_via(9, 12, "g1"), ground_via(45, 35, "far"))
    bench.pcb.write_text(crowded_r2_board(*vias), encoding="utf-8")
    proposal = _proposal(bench, _R2)
    data = _apply(bench, proposal)[1]
    assert (data.step, data.deleted_ground) == (ApplyStep.REJUDGED, [ClearedNet(net="GND", tracks=0, vias=1)])
    _apply(bench, proposal, accept=True)
    held = {item.uuid for item in copper_items(bench.written)}
    assert held & {ident("g1"), ident("far")} == {ident("far")}
