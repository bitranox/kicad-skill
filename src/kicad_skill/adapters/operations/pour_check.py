"""The pour check the CLI and the MCP server share (rule 6): is each ground's copper one piece without its tracks?

KiCad judges, on a copy of the board in a temporary folder (with its ``.kicad_pro`` and ``.kicad_dru``, whose
rules the fill keeps). KiCad first saves that copy once: the DRC report names items by UUID, and KiCad gives an
item with none (or with one that is no UUID) a new one in memory, so only its own saved file names them all.
Then the ground nets' tracks are taken out, and so is the net of every pad that lies outside all pours of its
net (a part reached by a track on purpose, reported as ``outside_pour``): left on the net, its own island would
read as a split, and since the DRC reports one link per island, a link from it can be the only trace of a real
split between two pours. KiCad refills the zones and runs its DRC, and the vias it then reports dangling are
taken out too and the DRC run again, until none dangles: a via that only joined tracks is no part of the pour.
What the DRC still reports unconnected on a ground net is pieces of its pours that only tracks held together.
The board itself is read only.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_cli.checks import drc, refill_and_check
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.inputs import existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, Skipped
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.pour_check import (
    CopperKind,
    PourGap,
    copper_items,
    dangling_vias,
    outside_pads,
    pad_uuids,
    pour_gaps,
)
from kicad_skill.domain.pcb.roles import is_ground_net
from kicad_skill.domain.routing.copper import without_copper

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["PourCheckData", "PourEndData", "PourGapData", "PourNetData", "check_pours", "ground_pour_nets"]

_COMMAND = "board pour-check"


class PourEndData(BaseModel, frozen=True):
    """One end of an unconnected pair.

    Attributes:
        kind: zone, pad, via, track, or other.
        name: a zone's name or a pad's ``REF.PAD``; empty otherwise.
        x: where the DRC drew the line from, mm.
        y: where the DRC drew the line from, mm.
    """

    kind: str
    name: str
    x: float
    y: float


class PourGapData(BaseModel, frozen=True):
    """Two pieces of one ground's copper that only tracks joined.

    Attributes:
        net: the ground net.
        ends: the item the DRC names on each side.
    """

    net: str
    ends: list[PourEndData]


class PourNetData(BaseModel, frozen=True):
    """One checked ground.

    Attributes:
        net: the ground net.
        splits: links between pieces of its pours that only tracks joined.
        outside_pour: its pads outside every pour of the net (``REF.PAD``), reached by tracks; never a split.
    """

    net: str
    splits: int
    outside_pour: list[str]


class PourCheckData(BaseModel, frozen=True):
    """The pour check of a board.

    Attributes:
        board: the ``.kicad_pcb``.
        nets: each checked ground.
        splits: every link the DRC reports between pour pieces only tracks joined; the answer is yes when there is
            none. The DRC reports one link per extra island, so two links mean three pieces.
        tracks_removed: the ground tracks and arcs taken off the copy.
        dangling_vias_removed: the ground vias taken off because only tracks had joined them.
        drc_runs: how many DRC runs the check took, the first fill and save of the copy included.
    """

    board: str
    nets: list[PourNetData]
    splits: list[PourGapData]
    tracks_removed: int
    dangling_vias_removed: int
    drc_runs: int


def ground_pour_nets(board: BoardGeometry) -> tuple[str, ...]:
    """The ground nets (:func:`~kicad_skill.domain.pcb.roles.is_ground_net`) with a pour on the board, sorted."""
    return tuple(sorted({z.net for z in board.zones if not z.keepout and z.net and is_ground_net(z.net)}))


def _stage(board: Path, folder: Path) -> str:
    """Copy ``board`` and its rules into ``folder``, let KiCad fill and save the copy, and return its text."""
    for sibling in (board.with_suffix(".kicad_pro"), board.with_suffix(".kicad_dru")):
        if sibling.is_file():
            shutil.copy2(sibling, folder / sibling.name)
    staged = folder / board.name
    shutil.copy2(board, staged)
    refill_and_check(staged)
    return read_text(staged)


def _gap_data(gap: PourGap) -> PourGapData:
    ends = [PourEndData(kind=e.kind.value, name=e.name, x=e.x, y=e.y) for e in gap.ends]
    return PourGapData(net=gap.net, ends=ends)


def _stripped_drc(
    text: str, staged: Path, nets: Sequence[str], pads: frozenset[str]
) -> tuple[DrcReport, int, int, int]:
    """The DRC of ``text`` without the tracks of ``nets``, with ``pads`` off their net, and without every via of
    theirs that dangles then."""
    items = copper_items(text)
    vias: frozenset[str] = frozenset()
    via_count = sum(1 for item in items.values() if item.kind is CopperKind.VIA and item.net in nets)
    runs = 1  # the fill and save of the copy
    while True:
        stripped = without_copper(text, nets=nets, vias=vias, pads=pads)
        staged.write_text(stripped.text, encoding="utf-8")
        report = drc(staged, schematic_parity=False, refill_zones=True)
        runs += 1
        dangling = dangling_vias(report.violations, items, nets) - vias
        # each further run takes at least one more via off, so the runs are bounded by the vias there are
        if not dangling or runs > via_count + 1:
            return report, stripped.tracks, stripped.vias, runs
        vias |= dangling


def check_pours(board: str | Path, *, nets: Sequence[str] = ()) -> Outcome:
    """Whether each ground net of ``board`` is one piece of copper without its tracks; the board is not written.

    Args:
        board: the ``.kicad_pcb``.
        nets: the nets to check; by default every ground net with a pour on the board.

    Returns:
        The outcome: yes when no ground's pour pieces depend on tracks to join.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``.
        BoardFileError: the board does not parse.
        KicadCliError: kicad-cli is missing or could not check the copy.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    checked = tuple(nets) or ground_pour_nets(read_board(read_text(pcb)))
    if not checked:
        empty = PourCheckData(board=str(pcb), nets=[], splits=[], tracks_removed=0, dangling_vias_removed=0, drc_runs=0)
        skipped = (Skipped(what="pour check", reason="the board has no ground net with a pour"),)
        return Outcome(command=_COMMAND, answer=Answer.YES, data=empty, skipped=skipped)
    with tempfile.TemporaryDirectory(prefix="kicad_skill_pour_") as tmp:
        text = _stage(pcb, Path(tmp))
        geometry, items = read_board(text), copper_items(text)
        outside = {net: outside_pads(geometry, net) for net in checked}
        pads = frozenset(uuid for net in checked for uuid in pad_uuids(items, net, outside[net]))
        report, tracks, vias, runs = _stripped_drc(text, Path(tmp) / pcb.name, checked, pads)
    gaps = pour_gaps(report.unconnected_items, items, checked)
    per_net = [
        PourNetData(net=net, splits=sum(1 for g in gaps if g.net == net), outside_pour=sorted(outside[net]))
        for net in checked
    ]
    data = PourCheckData(
        board=str(pcb),
        nets=per_net,
        splits=[_gap_data(g) for g in gaps],
        tracks_removed=tracks,
        dangling_vias_removed=vias,
        drc_runs=runs,
    )
    return Outcome(command=_COMMAND, answer=Answer.NO if data.splits else Answer.YES, data=data)
