"""``board apply-review`` on a board with a block group: no proposal, an old one included, tears a routed block.

The four-part board of ``proposal_fixtures`` with R2 in the block ``held``; :data:`R2_IN` moves R2, :data:`R4_IN` does
not. The proposals store what an earlier version would have kept: R2 moved, the tracks of its block left behind.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from kicad_fixtures import HAVE_KICAD_CLI
from krt_fixtures import fake_build
from proposal_fixtures import R2_IN, R4_IN, four_board, proposal_beside, proposal_of
from role_fixtures import netlist_file

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.proposal import (
    Proposal,
    RejudgedRecord,
    changes_digest,
    encode_changes,
    read_proposal,
    write_rejudged,
)
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES, PROPOSAL_REPORT, REJUDGED_FOLDER
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import shift_group

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.proposal import ChangeCall

_NO_ROUTER = KrtSettings(repository="")
#: The one track of ``held``, from R2's pad.
_TRACK = (
    f'\t(segment (start 40 10) (end 41 10) (width 0.25) (locked yes) (layer "F.Cu") (net "A") (uuid "{ident("t")}"))\n'
)


def _board(folder: Path, *copper: str, members: tuple[str, ...] = ("R2",)) -> Path:
    """The four-part board, R2 with an id and the block group ``held`` listing ``members``."""
    pcb = four_board(folder)
    text = pcb.read_text(encoding="utf-8").replace("(at 40 10)", f'(uuid "{ident("R2")}") (at 40 10)', 1)
    group = render_group(BoardGroup("block:held", ident("g"), tuple(ident(name) for name in members)))
    pcb.write_text(insert_items(text, [*copper, group]), encoding="utf-8")
    return pcb


def _routed_block(folder: Path) -> Path:
    """The board with :data:`_TRACK`, which ``held`` lists beside R2."""
    return _board(folder, _TRACK, members=("R2", "t"))


def _refused(pcb: Path, folder: Path, *, accept: bool = False) -> ApplyReviewData:
    """The answer to a stored board that is not written because of its blocks."""
    before = pcb.read_bytes()
    outcome = apply_review(folder, settings=_NO_ROUTER, accept=accept)
    data = outcome.data
    assert isinstance(data, ApplyReviewData), data
    assert (outcome.answer, data.step, data.write) == (Answer.NO, ApplyStep.BLOCK_NOT_WHOLE, None)
    assert (data.before, data.after, data.rejudged) == (None, None, None)
    assert [entry.what for entry in outcome.skipped] == ["block groups"], "what was not checked is told all the same"
    assert data.not_written.startswith("a routed block would not stay whole: ")
    assert pcb.read_bytes() == before and not pcb.with_name("p.kicad_pcb.bak").exists()
    return data


def _trim(proposal: Proposal, calls: Sequence[ChangeCall]) -> Proposal:
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes(calls))
    return read_proposal(proposal.folder)


def _r2_moved(pcb: Path) -> str:
    return shift_group(pcb.read_text(encoding="utf-8"), ("R2",), (-20.0, 0.0))


def test_a_proposal_an_earlier_version_judged_does_not_move_a_blocks_part(tmp_path: Path) -> None:
    pcb = _routed_block(tmp_path / "b")
    proposal = proposal_of(pcb, (R2_IN,), judged=_r2_moved(pcb))
    assert "did not move with the parts" in _refused(pcb, proposal.folder).not_written


def test_a_stored_board_nobody_can_read_is_not_written(tmp_path: Path) -> None:
    pcb = _routed_block(tmp_path / "b")
    proposal = proposal_of(pcb, (R2_IN,))
    cut = proposal.board.read_bytes().rstrip()[:-1]
    proposal.board.write_bytes(cut)
    report = proposal.folder / PROPOSAL_REPORT
    said = {**json.loads(report.read_text(encoding="utf-8")), "judged_sha256": hashlib.sha256(cut).hexdigest()}
    report.write_text(json.dumps(said), encoding="utf-8")
    assert "cannot be told: the board after: " in _refused(pcb, proposal.folder).not_written


def test_a_stored_rejudge_does_not_move_a_blocks_part_either(tmp_path: Path) -> None:
    pcb = _routed_block(tmp_path / "b")
    judged = _r2_moved(pcb)
    trimmed = _trim(proposal_of(pcb, (R2_IN, R4_IN)), (R2_IN,))
    record = RejudgedRecord(
        changes_sha256=changes_digest((R2_IN,)),
        inputs=trimmed.report.inputs,
        board_sha256=hashlib.sha256(judged.encode("utf-8")).hexdigest(),
        routed=True,
        before=trimmed.report.before,
        after=trimmed.report.after,
        cumulative=(trimmed.report.after,),
    )
    write_rejudged(trimmed, record, judged)
    assert "did not move with the parts" in _refused(pcb, trimmed.folder, accept=True).not_written


def test_a_proposal_that_leaves_the_block_alone_is_written_and_says_what_was_not_checked(tmp_path: Path) -> None:
    pcb = _board(tmp_path / "b")
    outcome = apply_review(proposal_beside(pcb, (R4_IN,)).folder, settings=_NO_ROUTER)
    assert (outcome.answer, [entry.what for entry in outcome.skipped]) == (Answer.YES, ["block groups"])


@pytest.mark.parametrize("trimmed", [False, True])
def test_a_broken_block_group_is_refused_trimmed_or_not(tmp_path: Path, *, trimmed: bool) -> None:
    pcb = _board(tmp_path / "b", members=("R2", "gone"))
    before = pcb.read_bytes()
    proposal = proposal_of(pcb, (R4_IN,))
    if trimmed:
        _trim(proposal, (R4_IN, R4_IN))
    with pytest.raises(InputError, match=r"broken block groups: .*names nothing"):
        apply_review(proposal.folder, settings=_NO_ROUTER)
    assert pcb.read_bytes() == before


@pytest.mark.parametrize("trimmed", [False, True])
def test_the_reviews_netlist_tells_which_parts_belong_in_the_block(tmp_path: Path, *, trimmed: bool) -> None:
    pcb = _board(tmp_path / "b")
    netlist = netlist_file(pcb.with_suffix(".net"), {"R1": "held", "R2": "held", "R3": "", "R4": ""})
    proposal = proposal_of(pcb, (R4_IN,), netlist=netlist)
    if trimmed:
        _trim(proposal, (R4_IN, R4_IN))
    with pytest.raises(InputError, match="R1 is in the block but not in its group"):
        apply_review(proposal.folder, settings=_NO_ROUTER)


def test_a_trimmed_list_whose_later_call_moves_a_part_of_an_unrouted_group_is_stored_and_accepted(
    tmp_path: Path,
) -> None:
    """The group holds no copper that could stay behind, and it stays."""
    pcb = _board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = _trim(proposal_of(pcb, (R4_IN,)), (R4_IN, R2_IN))
    data = apply_review(proposal.folder, settings=_NO_ROUTER).data
    assert isinstance(data, ApplyReviewData), data
    assert (data.step, data.not_written, pcb.read_bytes()) == (ApplyStep.REJUDGED, "", before)
    data = apply_review(proposal.folder, settings=_NO_ROUTER, accept=True).data
    assert isinstance(data, ApplyReviewData), data
    text = pcb.read_text(encoding="utf-8")
    assert (data.step, read_board(text).footprint("R2").position.x) == (ApplyStep.WRITTEN, 20)
    assert [group.members for group in board_groups(text)] == [(ident("R2"),)]


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_routed_rejudge_that_lost_block_copper_stores_nothing_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcb = _routed_block(tmp_path / "b")
    proposal = _trim(proposal_of(pcb, (R4_IN, R4_IN)), (R4_IN,))
    monkeypatch.setenv("FAKE_KRT_LOSE", ident("t"))
    outcome = apply_review(proposal.folder, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, ApplyReviewData), data
    assert (outcome.answer, data.step, data.rejudged) == (Answer.NO, ApplyStep.BLOCK_NOT_WHOLE, None)
    assert data.not_written.startswith("a routed block would not stay whole: block held: ")
    assert data.after is not None
    assert [entry.what for entry in outcome.skipped] == ["block groups"]
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_routed_rejudge_that_carried_a_block_does_not_count_it_as_lost(tmp_path: Path) -> None:
    pcb = _routed_block(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = _trim(proposal_of(pcb, (R4_IN,)), (R4_IN, R2_IN))
    data = apply_review(proposal.folder, settings=fake_build(tmp_path / "cache")).data
    assert isinstance(data, ApplyReviewData), data
    assert data.step in {ApplyStep.REJUDGED, ApplyStep.NOT_BETTER} and data.after is not None
    assert (data.not_written, data.copper_misfits, data.blocks) == ("", [], [])
    assert pcb.read_bytes() == before
