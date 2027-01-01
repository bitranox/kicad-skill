"""A proposal folder made as ``board review-placement`` makes one, without an agent: for the apply tests.

The calls are judged by the review's own re-judge (:func:`judge_again`) on the board as it is on disk, every input is
hashed as the review hashes it, and the folder is written by :func:`write_proposal`; only the renders come from a
stand-in drawer and the stored board keeps its labels as judged.

The board is four parts on role_fixtures' 50 x 40 mm outline: R1 (10, 10) and R2 (40, 10) on net A, R3 (10, 30) and
R4 (40, 30) on net B, 60 mm of airwire. :data:`R2_IN` takes 20 mm off A and :data:`R4_IN` 25 mm off B, so each is
better alone and after the other; :data:`R4_OUT` adds 5 mm to B, so it is never better.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from role_fixtures import board, pad, part

from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_score import BoardKey, MoveScore, PlacementKeyData
from kicad_skill.adapters.operations.llm_runner import AgentRunData
from kicad_skill.adapters.operations.placement_review import judge_again, read_inputs
from kicad_skill.adapters.operations.proposal import (
    ChangeCall,
    Proposal,
    ProposalReport,
    ReviewedBoard,
    changes_digest,
    write_proposal,
)
from kicad_skill.adapters.operations.proposal_files import proposal_folder
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput, RoleFilesInput
from kicad_skill.domain.pcb.placement_key import PlacementKey

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NOW = datetime(2026, 12, 8, 11, 22, 33, tzinfo=timezone(timedelta(hours=1)))

FOUR = board(
    part("R1", 10, 10, pad("1", 0, 0, "A")),
    part("R2", 40, 10, pad("1", 0, 0, "A")),
    part("R3", 10, 30, pad("1", 0, 0, "B")),
    part("R4", 40, 30, pad("1", 0, 0, "B")),
)

R2_IN = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(-20.0, 0.0)),))
R4_IN = ChangeCall(moves=(PartMoveInput(reference="R4", shift=(-25.0, 0.0)),))
R4_OUT = ChangeCall(moves=(PartMoveInput(reference="R4", shift=(5.0, 0.0)),))
#: R2 back where it was: undoes :data:`R2_IN`.
R2_OUT = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(20.0, 0.0)),))

RUN = AgentRunData(
    finished=True,
    timed_out=False,
    returncode=0,
    cost_usd=0.5,
    turns=3,
    subtype="success",
    is_error=False,
    stopped_at_cap=False,
    max_usd=10.0,
    calls=[],
    calls_cut=0,
    denials=[],
    denials_cut=0,
    result="",
    log="",
)


def four_board(folder: Path, *, roles: str | None = None) -> Path:
    """The four-part board as ``folder/p.kicad_pcb``, with a project file and, when given, ``roles.toml``."""
    folder.mkdir(parents=True, exist_ok=True)
    pcb = folder / "p.kicad_pcb"
    pcb.write_text(FOUR, encoding="utf-8")
    pcb.with_suffix(".kicad_pro").write_text("{}\n", encoding="utf-8")
    if roles is not None:
        (folder / "roles.toml").write_text(roles, encoding="utf-8")
    return pcb


def render_stub(_board: Path, _box: tuple[float, float, float, float], out: Path, /, *, mark_centre: bool) -> Path:
    """A drawer for ``write_proposal`` that needs no kicad-cli: a few bytes for each picture."""
    out.write_bytes(b"PNG" if not mark_centre else b"")
    return out


def proposal_beside(
    pcb: Path,
    calls: Sequence[ChangeCall] = (R2_IN, R4_IN),
    *,
    roles: Path | None = None,
    netlist: Path | None = None,
    now: datetime = NOW,
) -> Proposal:
    """The proposal a review of ``pcb`` whose agent kept ``calls`` writes beside it; every call must be better."""
    files = RoleFilesInput(
        roles=None if roles is None else str(roles), netlist=None if netlist is None else str(netlist)
    )
    given = read_inputs(pcb, files)
    judged = judge_again(given, calls, settings=KrtSettings(cache_dir=str(pcb.parent / "no-router")))
    trail = judged.trail
    assert judged.calls == tuple(calls) and trail is not None, "the fixture's premise: every call is better"
    report = ProposalReport(
        board=pcb.name,
        inputs=given.inputs,
        routed=False,
        before=trail.before,
        after=trail.after,
        cumulative=trail.cumulative,
        roles=given.roles_name,
        netlist=given.netlist_name,
        judged_sha256=hashlib.sha256(judged.text.encode("utf-8")).hexdigest(),
        changes_sha256=changes_digest(calls),
        run=RUN,
        model="opus",
        created=now,
    )
    reviewed = ReviewedBoard(path=pcb, before=given.text, judged=judged.text)
    return write_proposal(proposal_folder(pcb, now), report=report, changes=calls, board=reviewed, render=render_stub)


def proposal_of(
    pcb: Path,
    calls: Sequence[ChangeCall],
    *,
    judged: str | None = None,
    netlist: Path | None = None,
    roles: Path | None = None,
) -> Proposal:
    """A proposal of ``pcb`` that stores the board ``judged`` (as given by default) whatever its judge would say now.

    What an earlier version kept, or a routed board's review without its router: the keys are made up.
    """
    files = RoleFilesInput(
        roles=None if roles is None else str(roles), netlist=None if netlist is None else str(netlist)
    )
    given = read_inputs(pcb, files)
    judged = given.text if judged is None else judged
    key: BoardKey = PlacementKeyData.of(PlacementKey(0, 0, 0, 0, 1.0))
    if given.routed:
        key = MoveScore(unconnected=1, drc_errors=0, ground_necked=[], cost=10.0)
    report = ProposalReport(
        board=pcb.name,
        inputs=given.inputs,
        routed=given.routed,
        before=key,
        after=key,
        cumulative=(key,) * len(calls),
        roles=given.roles_name,
        netlist=given.netlist_name,
        judged_sha256=hashlib.sha256(judged.encode("utf-8")).hexdigest(),
        changes_sha256=changes_digest(calls),
        run=RUN,
        model="opus",
        created=NOW,
    )
    reviewed = ReviewedBoard(path=pcb, before=given.text, judged=judged)
    return write_proposal(proposal_folder(pcb, NOW), report=report, changes=calls, board=reviewed, render=render_stub)
