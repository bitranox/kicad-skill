"""A move on a routed board is judged beside the unmoved board, routed again the same way.

The two-block board (:mod:`routed_block_fixtures`) holds no pour, so its grounds are open; any run that routes a part
again draws the pours and closes them, whether the part moved or not. A finished board has no open net to close, and a
detour the router would shorten all the same. The router is the stand-in, which draws the tracks a test gives it.
"""

from __future__ import annotations

import json
import re
from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ident
from board_fixtures import needs_cli_and_footprints
from moves_bench import MovesBench, is_cut_out, moves_bench
from proposal_fixtures import proposal_of
from role_fixtures import netlist_file
from routed_block_fixtures import crowded_r2_board, ground_pours, outlined_blocks_board, track

from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import applied_moves
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES, REJUDGED_FOLDER
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.routed_moves import MovesRun, route_anew
from kicad_skill.adapters.operations.routing_inputs import BlockMoveInput, Keep, PartMoveInput
from kicad_skill.domain.pcb.block_moves import unmoved_board
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Skipped

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

_R2 = PartMove("R2", shift=(0, 2))
#: Small moves: each pad stays on the end of the track the stand-in draws to it.
_NUDGED = BlockMove(block="left", shift=(0, 0.3))
_R2_NUDGED = PartMove("R2", shift=(0, 0.5))
_CARRIED = BlockMove(block="left", shift=(5, 0))
#: ``A`` runs past both places of R2, so the block is whole with it moved or not.
_TRACKS = {"A": [(9, 10, 9, 12.5), (9, 12.5, 9, 16)], "B": [(36, 10, 36, 16)], "LINK": [(11, 10, 34, 10)]}
#: ``LINK`` reaches R1 only where :data:`_CARRIED` puts it; ``A`` is whole in its block and gets no further track.
_REACHES_THE_NEW_PLACE = {"A": [], "LINK": [(16, 10, 34, 10)]}
#: How ``apply-moves`` ends a refusal that ``--keep always`` overrides; the two commands without that option do not.
_ALL_THE_SAME = "; keep always (--keep always) writes it all the same"
#: What a router call is given to route, and no call that only undoes.
_ROUTES = "--max-ripup"


def _draws(monkeypatch: pytest.MonkeyPatch, **tracks: Sequence[tuple[float, float, float, float]]) -> None:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({**_TRACKS, **tracks}))


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    _draws(monkeypatch)
    made = moves_bench(tmp_path, monkeypatch)
    made.pcb.write_text(outlined_blocks_board(), encoding="utf-8")
    return made


def _r2_at(text: str) -> tuple[float, float]:
    at = read_board(text).footprint("R2").position
    return (at.x, at.y)


def _numbers(key: tuple[float, ...]) -> str:
    return f"{key[0]} unconnected, {key[1]} errors, cost {key[-1]}"


@pytest.mark.parametrize("move", [_R2, BlockMove(block="left", shift=(0, 1))], ids=["torn", "carried"])
def test_a_move_that_only_closes_open_nets_is_refused(bench: MovesBench, move: PartMove | BlockMove) -> None:
    before = bench.written
    outcome, data = bench.apply(move, keep=Keep.BETTER)
    assert data.after is not None and data.after.key() < data.before.key(), "the premise: the open nets are closed"
    assert (outcome.answer, data.kept, data.write, bench.written) == (Answer.NO, False, None, before)
    assert data.unmoved is not None and data.unmoved.key() <= data.after.key()
    assert data.not_written == (
        f"not better than the board without the moves, routed again the same way: {_numbers(data.after.key())}; "
        f"without them {_numbers(data.unmoved.key())}; as it was {_numbers(data.before.key())}"
        f"{_ALL_THE_SAME}"
    )


def test_a_move_better_than_the_unmoved_board_routed_the_same_way_is_written(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draws(monkeypatch, **_REACHES_THE_NEW_PLACE)
    outcome, data = bench.apply(_CARRIED, keep=Keep.BETTER)
    assert (outcome.answer, data.kept, data.not_written) == (Answer.YES, True, "")
    assert data.after is not None and data.unmoved is not None
    assert data.after.unconnected < data.unmoved.unconnected < data.before.unconnected
    assert _r2_at(bench.written) == (15, 14)


def test_the_unmoved_board_is_routed_with_the_same_calls_on_the_same_nets(bench: MovesBench) -> None:
    bench.apply(_R2, keep=Keep.BETTER)
    runs = bench.runs()
    half = len(runs) // 2
    assert half and runs[:half] == runs[half:]
    boards = [bench.given(at) for at in range(len(runs))]
    assert [_r2_at(text)[1] for text in boards] == [16] * half + [14] * half
    assert [is_cut_out(text) for text in boards[:half]] == [is_cut_out(text) for text in boards[half:]]
    assert is_cut_out(boards[half]), "the block is routed again first"
    for text in (boards[half], boards[half + 1]):
        assert not any(ident(name) in text for name in ("a", "a-arc", "a-via")), "its old copper is gone"


def test_a_move_worse_than_a_finished_board_takes_no_further_router_run(bench: MovesBench) -> None:
    assert bench.apply(_R2)[1].kept
    given = len(bench.runs())
    _, data = bench.apply(BlockMove(block="right", shift=(0, 1)), keep=Keep.BETTER)
    assert data.before.unconnected == 0, "the premise"
    calls = len(bench.runs()) - given
    assert (data.unmoved, data.after is not None) == (None, True)
    assert sum(_ROUTES in run for run in bench.runs()[given:]) == 1, bench.runs()[given:]
    assert calls == 2, "one undo, one route"


def test_a_gain_of_the_move_itself_on_a_finished_board_is_written(bench: MovesBench) -> None:
    """The DRC error beside R2 goes only with R2."""
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    _, data = bench.apply(_R2, keep=Keep.BETTER)
    assert (data.before.unconnected, data.kept) == (0, True)
    assert data.after is not None and data.unmoved is not None and data.after.key() < data.unmoved.key()


def _finished_with_a_detour(bench: MovesBench) -> str:
    """The board with every net joined, ``LINK`` drawn round three sides of a rectangle."""
    assert bench.apply(_R2)[1].kept
    straight = [at for at in re.split(r"(?=\n\t\()", bench.written) if '(net "LINK")' in at and "(segment" in at]
    assert len(straight) == 1
    detour = "\n".join(
        track(f"detour-{at}", "LINK", start, end)
        for at, (start, end) in enumerate(pairwise([(11, 10), (11, 6), (34, 6), (34, 10)]))
    )
    bench.pcb.write_text(bench.written.replace(straight[0], "\n" + detour), encoding="utf-8")
    return bench.written


@pytest.mark.parametrize("move", [_R2_NUDGED, _NUDGED], ids=["torn", "carried"])
def test_a_move_on_a_finished_board_that_only_has_it_routed_again_is_refused(
    bench: MovesBench, move: PartMove | BlockMove
) -> None:
    before = _finished_with_a_detour(bench)
    outcome, data = bench.apply(move, keep=Keep.BETTER)
    assert data.before.unconnected == 0, "the premise: a finished board"
    assert data.after is not None and data.after.key() < data.before.key(), "the premise: better than as it was"
    assert (outcome.answer, data.kept, bench.written) == (Answer.NO, False, before)
    assert data.unmoved is not None and data.unmoved.key() <= data.after.key()
    assert data.not_written.startswith("not better than the board without the moves, routed again the same way: ")


def test_an_edited_review_list_on_a_finished_board_is_judged_beside_the_unmoved_one(bench: MovesBench) -> None:
    before = _finished_with_a_detour(bench)
    applied = bench.apply(_NUDGED, keep=Keep.BETTER)[1]
    _, data, stored = _review(bench, ChangeCall(moves=(BlockMoveInput(block="left", shift=(0, 0.3)),)))
    assert (data.step, stored, bench.written) == (ApplyStep.NOT_BETTER, False, before)
    assert data.unmoved is not None
    assert (data.unmoved, data.not_written + _ALL_THE_SAME) == (applied.unmoved, applied.not_written)


def test_a_move_worse_than_a_finished_board_says_so(bench: MovesBench) -> None:
    assert bench.apply(_R2)[1].kept
    _, data = bench.apply(BlockMove(block="right", shift=(0, 1)), keep=Keep.BETTER)
    assert not data.kept and data.not_written.startswith("not better than the board as it was: ")


def _judged(calls: int, bench: MovesBench, outcome: str) -> None:
    assert sum(_ROUTES in run for run in bench.runs()) == calls, outcome


def test_a_move_worse_than_the_board_as_it_was_is_refused_without_the_unmoved_run(bench: MovesBench) -> None:
    """``LINK`` opens as the grounds close, and its track is as long as before: the key is the old one or a worse."""
    _, data = bench.apply(BlockMove(block="left", shift=(0, 12)), keep=Keep.BETTER)
    assert data.before.unconnected and data.after is not None and data.after.key() > data.before.key(), "the premise"
    assert (data.kept, data.unmoved) == (False, None)
    assert data.not_written.startswith("not better than the board as it was: ")
    _judged(1, bench, data.not_written)


def test_keep_always_routes_the_unmoved_board_not_at_all(bench: MovesBench) -> None:
    _, data = bench.apply(_CARRIED, keep=Keep.ALWAYS)
    assert data.before.unconnected and (data.kept, data.unmoved) == (True, None)
    _judged(1, bench, data.not_written)


def test_a_move_refused_for_its_place_routes_nothing(bench: MovesBench) -> None:
    _, data = bench.apply(PartMove("R2", shift=(0, -4)), keep=Keep.BETTER)
    assert data.misfits and data.before.unconnected, "the premise"
    assert (bench.runs(), data.unmoved) == ([], None)
    assert not data.not_written.endswith(_ALL_THE_SAME), "such a move is refused whatever --keep says"


@pytest.mark.parametrize("move", [_R2, _CARRIED], ids=["its-block", "its-nets"])
def test_an_unmoved_board_the_router_fails_on_refuses_the_move_and_says_so(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, move: PartMove | BlockMove
) -> None:
    _draws(monkeypatch, **({} if move is _R2 else _REACHES_THE_NEW_PLACE))
    monkeypatch.setenv("FAKE_KRT_FAIL_ON", "(at 10 14")
    before = bench.written
    outcome, data = bench.apply(move, keep=Keep.BETTER)
    assert data.after is not None and data.after.key() < data.before.key(), "the premise: the moved board was routed"
    assert (outcome.answer, data.kept, data.unmoved, bench.written) == (Answer.NO, False, None, before)
    assert data.not_written.startswith(
        "not judged: without the moves the board could not be routed again to compare with: "
    )
    assert "exited 3" in data.not_written
    outcome, data = bench.apply(move, keep=Keep.ALWAYS)
    assert (outcome.answer, data.kept) == (Answer.YES, True), "keep=always asks nothing of the unmoved board"


def test_a_router_that_cannot_start_for_the_unmoved_board_refuses_the_move_and_says_so(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    (python,) = bench.folder.glob("cache/*/venv/bin/python")
    monkeypatch.setenv("FAKE_KRT_BREAK", json.dumps([_ROUTES, str(python)]))
    _draws(monkeypatch, **_REACHES_THE_NEW_PLACE)
    outcome, data = bench.apply(_CARRIED, keep=Keep.BETTER)
    assert (outcome.answer, data.kept, data.unmoved) == (Answer.NO, False, None)
    assert data.after is not None and "could not be routed again to compare with: " in data.not_written


#: A kicad-cli that does as the real one until the router was given R2 where it stood: from then on it fails, or
#: writes a report nothing can read.
_KICAD_CLI = """#!/bin/sh
if grep -q "(at 10 14" {given}/*.kicad_pcb 2>/dev/null; then
  {does}
fi
exec {real} "$@"
"""
_FAILS = 'echo "no memory left" >&2; exit 3'
_WRITES_RUBBISH = """case "$*" in *"pcb drc"*)
    while [ $# -gt 0 ]; do [ "$1" = "-o" ] || [ "$1" = "--output" ] && echo rubbish > "$2"; shift; done; exit 0;;
  esac"""


@pytest.mark.parametrize(
    ("does", "says"), [(_FAILS, "no memory left"), (_WRITES_RUBBISH, "JSON")], ids=["fails", "no report"]
)
def test_a_check_of_the_unmoved_board_that_fails_refuses_the_move_and_keeps_its_report(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, does: str, says: str
) -> None:
    script = bench.folder / "kicad-cli"
    script.write_text(
        _KICAD_CLI.format(given=bench.folder / "given", does=does, real=find_kicad_cli()), encoding="utf-8"
    )
    script.chmod(0o755)
    monkeypatch.setenv("KICAD_CLI", str(script))
    _draws(monkeypatch, **_REACHES_THE_NEW_PLACE)
    before = bench.written
    outcome, data = bench.apply(_CARRIED, keep=Keep.BETTER)
    assert (outcome.answer, data.kept, data.unmoved, bench.written) == (Answer.NO, False, None, before)
    assert data.after is not None and data.after.key() < data.before.key(), "the moved board's scores are told"
    assert data.not_written.startswith("not judged: without the moves the board could not be routed again")
    assert says in data.not_written


def _told_by_the_unmoved_run(bench: MovesBench, move: BlockMove) -> tuple[Skipped, ...]:
    """What routing the board again without ``move`` leaves to tell."""
    text, order = bench.written, bench.request(move).order
    roles = order.roles(read_board(text))
    still = unmoved_board(text, applied_moves(text, [move], roles, project=None), roles.grounds)
    _, routed, _ = route_anew(MovesRun(bench.pcb, text, roles, order=order, settings=bench.settings), still)
    assert routed is not None
    return routed.skipped


def test_what_the_unmoved_run_left_is_not_told_as_the_commands_own(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both runs leave the locked track of ``LINK`` and tell so; the command says it once."""
    text = outlined_blocks_board(track("held", "LINK", (20, 30), (25, 30), locked=True))
    bench.pcb.write_text(text, encoding="utf-8")
    _draws(monkeypatch, **_REACHES_THE_NEW_PLACE)
    better = bench.apply(_CARRIED, keep=Keep.BETTER)
    bench.pcb.write_text(text, encoding="utf-8")
    assert [entry.what for entry in _told_by_the_unmoved_run(bench, _CARRIED)] == ["net LINK"], "the premise"
    assert better[1].unmoved is not None
    assert [entry.what for entry in better[0].skipped] == ["net LINK"]


def test_judge_moves_gives_the_same_verdict(bench: MovesBench) -> None:
    applied = bench.apply(_R2, keep=Keep.BETTER)[1]
    outcome = judge_board_moves(bench.pcb, bench.request(_R2), settings=bench.settings)
    assert isinstance(outcome.data, JudgeData) and outcome.data.moves is not None
    judged = outcome.data.moves
    assert (outcome.answer, judged.unmoved) == (Answer.NO, applied.unmoved)
    assert applied.not_written == judged.not_written + _ALL_THE_SAME


def _review(bench: MovesBench, *calls: ChangeCall) -> tuple[Outcome, ApplyReviewData, bool]:
    """The answer to a proposal whose list was edited to ``calls``, and whether it stored a board."""
    netlist = netlist_file(bench.pcb.with_suffix(".net"), {**BLOCKS, "R9": ""})
    first = ChangeCall(moves=(PartMoveInput(reference="R4", shift=(0, 9)),))
    proposal = proposal_of(bench.pcb, (first,), netlist=netlist)
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes(calls))
    outcome = apply_review(proposal.folder, settings=bench.settings)
    assert isinstance(outcome.data, ApplyReviewData), outcome.data
    return outcome, outcome.data, (proposal.folder / REJUDGED_FOLDER).exists()


_R2_CALLS = (
    ChangeCall(moves=(PartMoveInput(reference="R2", shift=(0, 1)),)),
    ChangeCall(moves=(PartMoveInput(reference="R2", shift=(0, 1)),)),
)


def test_an_edited_review_list_that_only_closes_open_nets_is_not_stored(bench: MovesBench) -> None:
    applied = bench.apply(_R2, keep=Keep.BETTER)[1]
    _, data, stored = _review(bench, *_R2_CALLS)
    assert (data.step, stored) == (ApplyStep.NOT_BETTER, False)
    assert (data.before, data.after, data.unmoved) == (applied.before, applied.after, applied.unmoved)
    assert applied.not_written == data.not_written + _ALL_THE_SAME


def test_an_edited_review_list_better_than_the_unmoved_board_is_stored(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draws(monkeypatch, **_REACHES_THE_NEW_PLACE)
    _, data, stored = _review(bench, ChangeCall(moves=(BlockMoveInput(block="left", shift=(5, 0)),)))
    assert (data.step, stored, data.not_written) == (ApplyStep.REJUDGED, True, "")
    assert data.unmoved is not None and data.after is not None and data.after.rank() < data.unmoved.key()


def test_an_edited_review_list_with_a_misfit_costs_no_unmoved_run(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The courtyards end 0.1 mm past the edge and the key comes out better: the misfit alone stops the run."""
    _draws(monkeypatch, LINK=[(11, 10, 47.1, 10)])
    _, data, stored = _review(bench, ChangeCall(moves=(BlockMoveInput(block="right", shift=(13.1, 0)),)))
    assert (data.misfits, data.not_written, stored) == (["R3", "R4"], "", False), "the premise"
    assert data.before is not None and data.after is not None and data.after.rank() < data.before.rank(), "the premise"
    assert data.unmoved is None
    boards = [read_board(bench.given(at)) for at in range(len(bench.runs()))]
    assert {board.footprint("R4").position.x for board in boards} == {48.1}


def test_a_result_as_good_as_the_board_was_is_refused_though_the_unmoved_board_would_end_worse(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``A`` stays open at its via. ``LINK`` is as long as before, and drawn where only the moved R1 meets it."""
    link = track("link", "LINK", (11, 10), (34, 10))
    text = outlined_blocks_board(*ground_pours())
    assert text.count(link) == 1
    text = text.replace(link, track("link", "LINK", (11.4, 10), (33.6, 10)))
    bench.pcb.write_text(text, encoding="utf-8")
    _draws(monkeypatch, A=[], LINK=[(12, 10, 34.2, 10)])
    _, reviewed, stored = _review(bench, ChangeCall(moves=(BlockMoveInput(block="left", shift=(1, 0)),)))
    outcome, data = bench.apply(BlockMove(block="left", shift=(1, 0)), keep=Keep.BETTER)
    assert data.after is not None and data.after.key() == data.before.key(), "the premise"
    assert data.before.unconnected, "the premise: an open net"
    assert (outcome.answer, data.kept) == (Answer.NO, False)
    assert data.not_written.startswith("not better than the board as it was: ")
    assert (reviewed.step, stored) == (ApplyStep.NOT_BETTER, False)
    assert data.unmoved is None and reviewed.unmoved is None, "it does not decide, so it is not routed"
