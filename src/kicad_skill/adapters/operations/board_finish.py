"""Widen a routed board's supply tracks into the room around them, and write the result only when the ground holds.

The supply nets (pins typed as power, :mod:`kicad_skill.domain.pcb.roles`), the nets of the power entry chain between
them and an edge connector (fuse, diode, inductor: :mod:`kicad_skill.domain.pcb.entry_chain`) and any net a ``nets``
pattern names are widened one at a time, the widest-routed first (:mod:`kicad_skill.domain.pcb.widen_tracks`). Signal
and ground tracks keep their width: signals carry too little current to gain from copper, and the ground is the pour.
After each net KiCad refills the zones and checks the board beside its project and rules. The net's widening is kept
only when the board has no more unconnected items or errors than before, and every ground pour has no more pieces than
before and keeps its share of its area (95% unless asked otherwise); otherwise that net stays as routed, named with the
reason, and the next one is tried. The board is written once, with every net that was kept.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.routing import drc_summary, stage_board
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.domain.pcb.centre_tracks import CentredPiece, centre_tracks
from kicad_skill.domain.pcb.entry_chain import EntryChain, entry_chains
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps, track_gaps
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.widen_tracks import (
    DEFAULT_KEEP,
    PourState,
    WidthCaps,
    pour_loss,
    pour_state,
    widen_net,
    widening_order,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.widen_tracks import Widening

__all__ = ["CentredTrack", "FinishData", "GroundPour", "KeepPourError", "NetWidening", "finish_board_tracks"]

_COMMAND = "board finish-tracks"

#: Centring moves each piece once per pass and leaves a piece near a moved one for the next pass.
_CENTRE_PASSES = 3


class KeepPourError(ValueError):
    """A share of the ground pour to keep that is not between 0 and 1."""


class NetWidening(BaseModel, frozen=True):
    """One net's widening.

    Attributes:
        net: the net.
        cap: the widest a piece of it could become, mm.
        pieces: its track pieces.
        widened: how many of them had room to grow.
        widths_before: its distinct track widths as routed, mm.
        widths_after: its distinct track widths widened, mm.
        kept: the widening is in the written board.
        reason: why it is not; ``""`` when it is.
    """

    net: str
    cap: float
    pieces: int
    widened: int
    widths_before: list[float]
    widths_after: list[float]
    kept: bool
    reason: str


class CentredTrack(BaseModel, frozen=True):
    """A straight piece moved to the middle of its gap: its net, layer, ends as routed (mm) and the shift, mm."""

    net: str
    layer: str
    x0: float
    y0: float
    x1: float
    y1: float
    shift: float


class GroundPour(BaseModel, frozen=True):
    """A ground net's filled copper before and after, pieces and mm2."""

    net: str
    pieces_before: int
    pieces_after: int
    area_before: float
    area_after: float


class FinishData(BaseModel, frozen=True):
    """What ``board finish-tracks`` did.

    Attributes:
        board: the board file.
        keep_pour: the least share of each ground pour's area that had to stay.
        centred: the pieces centring moved, before any widening.
        centring_kept: the centring is in the written board.
        centring_reason: why it is not; ``""`` when it is or nothing moved.
        nets: every net tried, the widest-routed first.
        entry_nets: the power entry chain's nets tried as supply although no pin of them is typed as power, sorted.
        grounds: each poured ground net before and after the kept changes.
        before: KiCad's DRC of the board as it was, zones refilled.
        after: the same of the result; ``None`` when no net was kept.
        notes: what the supply nets were guessed or walked from, for the caller to check.
        not_written: why the board was not written; ``""`` when it was.
        write: the write's details; ``None`` when nothing was written.
        seconds: how long it took.
    """

    board: str
    keep_pour: float
    centred: list[CentredTrack]
    centring_kept: bool
    centring_reason: str
    nets: list[NetWidening]
    entry_nets: list[str]
    grounds: list[GroundPour]
    before: DrcSummary
    after: DrcSummary | None
    notes: list[str]
    not_written: str
    write: WriteData | None
    seconds: float


def _chain_notes(chains: Sequence[EntryChain]) -> list[str]:
    """One line per path of the power entry chain, its nets from the connector inward."""
    return [
        f"{', '.join(c.nets)}: power entry chain from {c.connector} through {', '.join(c.parts)} to {c.supply}"
        for c in chains
    ]


@dataclass(frozen=True)
class _Judged:
    """A board text as KiCad filled and checked it."""

    drc: DrcSummary
    filled: str
    pours: dict[str, PourState]


@dataclass(frozen=True)
class _Kept:
    """The board as far as it has been kept: its text, and KiCad's fill and check of it."""

    judged: _Judged
    text: str


@dataclass(frozen=True)
class _Board:
    """What the run reads once: the board file, its clearances and the ground nets that have a pour."""

    pcb: Path
    gaps: TrackGaps
    grounds: frozenset[str]


def finish_board_tracks(
    board: str | Path,
    *,
    max_width: Sequence[tuple[str, float]] = (),
    nets: Sequence[str] = (),
    keep_pour: float = DEFAULT_KEEP,
    force: bool = False,
) -> Outcome:
    """Centre tracks in gaps no pour can fill, then widen the supply tracks, keeping each ground pour whole.

    Args:
        board: the routed ``.kicad_pcb``.
        max_width: ``(pattern, mm)`` ceilings, the first match winning; 3.0 mm for a net none matches.
        nets: patterns of more nets to widen, beside the supply nets the pin types name.
        keep_pour: the least share of each ground pour's area that must stay, 0 to 1.
        force: write over uncommitted changes (a ``.bak`` keeps them); never past a KiCad lock.

    The answer is ``yes`` when the board was written, or when it had nothing to centre or widen; ``no`` when every
    change was refused or the write was. Read ``nets`` and ``centring_reason`` with either answer.

    Raises:
        KeepPourError: ``keep_pour`` is not between 0 and 1.
        InputError: ``board`` is missing or no ``.kicad_pcb``.
        BoardFileError, BoardGeometryError: the file is not a whole board.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    if not 0.0 <= keep_pour <= 1.0:
        raise KeepPourError(f"the share of each ground pour to keep is between 0 and 1, got {keep_pour:g}")
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    text = read_text(pcb)
    geometry = read_board(text)
    roles = derive_roles(geometry)
    caps = WidthCaps(patterns=tuple(max_width))
    named = {t.net for t in geometry.tracks if any(fnmatchcase(t.net, pattern) for pattern in nets)}
    supply = {p.net for p in roles.supply_pins}
    chains = entry_chains(geometry, roles)
    entry = {net for chain in chains for net in chain.nets} - supply
    wanted = supply | entry | named
    project = pcb.with_suffix(".kicad_pro")
    run = _Board(pcb, track_gaps(read_text(project) if project.is_file() else None), roles.grounds)
    base = _judge(run, text)
    centred, centring_reason, kept = _centre_all(run, base, text, keep=keep_pour)
    tried, kept = _widen_each(run, base, kept, plan=(widening_order(geometry, wanted), caps, keep_pour))
    current = kept.judged
    data = FinishData(
        board=str(pcb),
        keep_pour=keep_pour,
        centred=centred,
        centring_kept=bool(centred) and not centring_reason,
        centring_reason=centring_reason,
        nets=tried,
        entry_nets=sorted(entry),
        grounds=_grounds(base, current),
        before=base.drc,
        after=current.drc if current is not base else None,
        notes=[*roles.notes, *_chain_notes(chains)],
        not_written="",
        write=None,
        seconds=0.0,
    )
    if current is base:
        return _answer(data, started, not_written=_nothing_kept(data))
    try:
        wrote = guarded_write(pcb, current.filled.encode("utf-8"), force=force)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    data = data.model_copy(update={"write": write_data(wrote.decision, wrote.summary)})
    return _answer(data, started, not_written="")


def _centre_all(run: _Board, base: _Judged, text: str, *, keep: float) -> tuple[list[CentredTrack], str, _Kept]:
    """Centre the board's pieces pass by pass and judge it all at once.

    Returns:
        The pieces moved, why they are not kept (``""`` when they are or none moved), and the board as kept.
    """
    moved: list[CentredPiece] = []
    centred = text
    for _ in range(_CENTRE_PASSES):
        done = centre_tracks(centred, gaps=run.gaps)
        if not done.moved:
            break
        moved.extend(done.moved)
        centred = done.text
    pieces = [_centred(piece) for piece in moved]
    if not moved:
        return pieces, "", _Kept(base, text)
    judged = _judge(run, centred)
    reason = _worse(base, judged, keep=keep)
    return pieces, reason, _Kept(base, text) if reason else _Kept(judged, centred)


def _centred(piece: CentredPiece) -> CentredTrack:
    start, end = piece.start, piece.end
    return CentredTrack(net=piece.net, layer=piece.layer, x0=start.x, y0=start.y, x1=end.x, y1=end.y, shift=piece.shift)


def _widen_each(
    run: _Board, base: _Judged, kept: _Kept, *, plan: tuple[list[str], WidthCaps, float]
) -> tuple[list[NetWidening], _Kept]:
    """Widen each net in turn on top of what is kept so far; the nets tried and the board as kept."""
    order, caps, keep = plan
    tried: list[NetWidening] = []
    for net in order:
        done = widen_net(kept.text, net=net, cap=caps.of(net), gaps=run.gaps)
        if not done.net.widened:
            tried.append(_net(done, caps.of(net), reason="no track of it can grow: no room, or at its ceiling already"))
            continue
        judged = _judge(run, done.text)
        reason = _worse(base, judged, keep=keep)
        tried.append(_net(done, caps.of(net), reason=reason))
        if not reason:
            kept = _Kept(judged, done.text)
    return tried, kept


def _judge(run: _Board, text: str) -> _Judged:
    """KiCad's fill and DRC of ``text`` beside the board's project, with the ground pours it filled."""
    with tempfile.TemporaryDirectory(prefix="kicad_skill_finish_") as tmp:
        staged = stage_board(run.pcb, Path(tmp), text)
        drc = drc_summary(refill_and_check(staged))
        filled = staged.read_text(encoding="utf-8")
    pours = {net: pour_state(filled, net) for net in run.grounds}
    return _Judged(drc, filled, {net: state for net, state in pours.items() if state.pieces})


def _worse(base: _Judged, now: _Judged, *, keep: float) -> str:
    """Why ``now`` is not as good as the board was: ``""`` when it is."""
    if now.drc.unconnected > base.drc.unconnected or now.drc.errors > base.drc.errors:
        return (
            f"it leaves {now.drc.unconnected} unconnected and {now.drc.errors} errors, "
            f"the board had {base.drc.unconnected} and {base.drc.errors}"
        )
    return pour_loss(base.pours, now.pours, keep=keep)


def _net(done: Widening, cap: float, *, reason: str) -> NetWidening:
    widened = done.net
    return NetWidening(
        net=widened.net,
        cap=cap,
        pieces=widened.pieces,
        widened=widened.widened,
        widths_before=list(widened.widths_before),
        widths_after=list(widened.widths_after),
        kept=not reason,
        reason=reason,
    )


def _grounds(base: _Judged, now: _Judged) -> list[GroundPour]:
    empty = PourState(0, 0.0)
    return [
        GroundPour(
            net=net,
            pieces_before=was.pieces,
            pieces_after=now.pours.get(net, empty).pieces,
            area_before=round(was.area, 3),
            area_after=round(now.pours.get(net, empty).area, 3),
        )
        for net, was in sorted(base.pours.items())
    ]


def _nothing_kept(data: FinishData) -> str:
    if data.centring_reason or any(net.widened for net in data.nets):
        return "no change kept the board as good; centring_reason and each net's reason say why"
    if not data.nets:
        return "no track to centre, and no supply net with tracks to widen"
    return "no track to centre, and no track can grow: no room, or at its ceiling already"


def _answer(data: FinishData, started: float, *, not_written: str) -> Outcome:
    refused = bool(data.centring_reason) or any(net.widened and not net.kept for net in data.nets)
    answer = Answer.NO if not_written and refused else Answer.YES
    update = {"not_written": not_written, "seconds": seconds_since(started)}
    return Outcome(command=_COMMAND, answer=answer, data=data.model_copy(update=update))
