"""A router run that fails on the board after the moves is told, and its result is written only when asked for.

The two-block board (:mod:`routed_block_fixtures`); the stand-in router fails each call that names ``LINK``, the net
between the blocks. No cut-out has it, so the block is routed again and the run after that one fails.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS
from board_fixtures import needs_cli_and_footprints
from moves_bench import MovesBench, moves_bench
from proposal_fixtures import proposal_of
from role_fixtures import netlist_file
from routed_block_fixtures import outlined_blocks_board

from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES, REJUDGED_FOLDER
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput
from kicad_skill.domain.pcb.moves import PartMove

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

_R2 = PartMove("R2", shift=(0, 2))
_FAILED = "the nets of the moved parts could not be routed again: route.py run "
_LAST_LINE = "exited 3: fake route.py: refusing as asked"


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"A": [(9, 10, 9, 12.5), (9, 12.5, 9, 16)]}))
    monkeypatch.setenv("FAKE_KRT_FAIL", "LINK")
    made = moves_bench(tmp_path, monkeypatch)
    made.pcb.write_text(outlined_blocks_board(), encoding="utf-8")
    return made


def _says_the_failed_run(text: str) -> bool:
    return text.startswith(_FAILED) and text.endswith(_LAST_LINE)


def test_apply_moves_does_not_write_what_a_failed_run_left(bench: MovesBench) -> None:
    before = bench.written
    outcome, data = bench.apply(_R2, keep=Keep.BETTER)
    why, _, way_out = data.not_written.partition("; keep always ")
    assert _says_the_failed_run(why) and way_out == "(--keep always) writes it all the same", data.not_written
    assert (outcome.answer, data.kept, data.write, bench.written) == (Answer.NO, False, None, before)
    assert [block.faults for block in data.blocks] == [[]], "the premise: the block itself was routed again"
    assert data.unmoved is None and len(bench.runs()) == 2, "the unmoved board is not routed"


def test_keep_always_writes_it_and_names_the_failed_run(bench: MovesBench) -> None:
    outcome, data = bench.apply(_R2, keep=Keep.ALWAYS)
    assert (outcome.answer, data.kept, data.not_written) == (Answer.YES, True, "")
    said = {entry.what: entry.reason for entry in outcome.skipped}
    assert _says_the_failed_run(said.get("routing of the moved parts", "")), said


def test_a_run_that_did_not_fail_is_not_named(bench: MovesBench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FAKE_KRT_FAIL")
    outcome, data = bench.apply(_R2, keep=Keep.ALWAYS)
    assert data.kept and "routing of the moved parts" not in [entry.what for entry in outcome.skipped]


def test_judge_moves_leaves_the_copy_and_says_why(bench: MovesBench) -> None:
    before = bench.written
    outcome = judge_board_moves(bench.pcb, bench.request(_R2, keep=Keep.BETTER), settings=bench.settings)
    assert isinstance(outcome.data, JudgeData) and outcome.data.moves is not None
    assert _says_the_failed_run(outcome.data.moves.not_written), outcome.data.moves.not_written
    assert (outcome.answer, bench.written) == (Answer.NO, before)


def test_apply_review_stores_nothing_and_says_why(bench: MovesBench) -> None:
    netlist = netlist_file(bench.pcb.with_suffix(".net"), BLOCKS)
    proposal = proposal_of(
        bench.pcb, (ChangeCall(moves=(PartMoveInput(reference="R4", shift=(0, 9)),)),), netlist=netlist
    )
    edited = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(0, 2)),))
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes((edited,)))
    outcome = apply_review(proposal.folder, settings=bench.settings)
    assert isinstance(outcome.data, ApplyReviewData)
    assert _says_the_failed_run(outcome.data.not_written), outcome.data.not_written
    assert (outcome.data.step, outcome.data.rejudged) == (ApplyStep.NOT_BETTER, None)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
