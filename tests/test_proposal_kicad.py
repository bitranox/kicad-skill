"""The proposal's renders drawn by kicad-cli: the whole board as given and as judged, each a PNG.

The board is board_fixtures' ring of four stock resistors, which kicad-cli draws with their pads and courtyards.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, ring_board

from kicad_skill.adapters.operations.board_judge import PlacementKeyData
from kicad_skill.adapters.operations.llm_runner import AgentRunData
from kicad_skill.adapters.operations.proposal import (
    RENDER_AFTER,
    RENDER_BEFORE,
    ChangeCall,
    InputFile,
    ProposalReport,
    ReviewedBoard,
    changes_digest,
    proposal_folder,
    write_proposal,
)
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput
from kicad_skill.domain.pcb.moves import PartMove, apply_moves
from kicad_skill.domain.pcb.placement_key import PlacementKey

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

PNG = b"\x89PNG\r\n\x1a\n"


def test_both_renders_are_pngs_of_the_whole_board_as_given_and_as_judged(tmp_path: Path) -> None:
    pcb = ring_board(tmp_path / "p.kicad_pcb")
    before = pcb.read_text(encoding="utf-8")
    judged = apply_moves(before, (PartMove("R4", shift=(-10.0, 0.0)),), caps={}).text
    calls = (ChangeCall(moves=(PartMoveInput(reference="R4", shift=(-10.0, 0.0)),)),)
    key = PlacementKeyData.of(PlacementKey(0, 0, 0, 0, 10.0))
    run = AgentRunData(
        finished=True, timed_out=False, returncode=0, cost_usd=0.1, turns=1, calls=[], denials=[], result="", log=""
    )
    report = ProposalReport(
        board=pcb.name,
        inputs=(InputFile(name=pcb.name, sha256="0" * 64),),
        routed=False,
        before=PlacementKeyData.of(PlacementKey(0, 0, 0, 0, 28.28)),
        after=key,
        cumulative=(key,),
        changes_sha256=changes_digest(calls),
        run=run,
        model="opus",
        created=datetime(2026, 12, 8, 11, 0, 0, tzinfo=timezone(timedelta(hours=1))),
    )
    folder = proposal_folder(pcb, report.created)
    write_proposal(folder, report=report, changes=calls, board=ReviewedBoard(path=pcb, before=before, judged=judged))
    drawn = [(folder / name).read_bytes() for name in (RENDER_BEFORE, RENDER_AFTER)]
    assert all(png.startswith(PNG) for png in drawn)
    assert drawn[0] != drawn[1], "R4 stands elsewhere on the judged board"
