"""Widen a routed board's supply tracks into the room around them, and write the result only when the ground holds.

The supply nets (pins typed as power, :mod:`kicad_skill.domain.pcb.roles`), the nets of the power entry chain between
them and an edge connector (fuse, diode, inductor: :mod:`kicad_skill.domain.pcb.entry_chain`) and any net a ``nets``
pattern names are widened one at a time, the widest-routed first (:mod:`kicad_skill.domain.pcb.widen_tracks`). Signal
and ground tracks keep their width: signals carry too little current to gain from copper, and the ground is the pour.
After each net KiCad refills the zones and checks the board beside its project and rules. The net's widening is kept
only when the board has no more unconnected items and no more errors of any type than before, and every ground pour has
no more pieces than before and keeps its share of its area (95% unless asked otherwise); otherwise that net stays as
routed, named with the reason, and the next one is tried. The board is written once, with every net that was kept.

A track changes in place, so it keeps its UUID, its group and its lock. A board whose block groups are broken is refused
before anything runs, and a result on which a routed block lost copper, a lock or a part is not written
(:mod:`~kicad_skill.adapters.operations.block_guard`).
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
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.board_errors import CheckedBoard, drc_loss, other_errors
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.routing import drc_summary, stage_to_compare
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

    from kicad_skill.adapters.operations.results import Skipped
    from kicad_skill.domain.pcb.widen_tracks import Widening

__all__ = ["CentredTrack", "FinishData", "GroundPour", "KeepPourError", "NetWidening", "finish_board_tracks"]

_COMMAND = "board finish-tracks"

#: Centring moves each piece once per pass and leaves a piece near a moved one for the next pass.
_CENTRE_PASSES = 3

#: Why a change that was as good is not on the board.
_NOT_ON_BOARD = "it was as good, but the board was not written; not_written says why"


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
        grounds: each poured ground net before and after, on the board made, written or not.
        before: KiCad's DRC of the board as it was, zones refilled.
        after: the same of the board made, written or not; ``None`` when no change was as good.
        new_errors: its errors that the board had not between the same items, each with its items. They are of types it
            had as many of before; a track moved or widened is another item.
        notes: what the supply nets were guessed or walked from, for the caller to check.
        not_written: why the board was not written; ``""`` when it was.
        write: the write, or the one the guard refused after the run; ``None`` when none was tried.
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
    new_errors: list[str]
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
    checked: CheckedBoard
    pours: dict[str, PourState]

    @property
    def filled(self) -> str:
        return self.checked.text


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
        force: write over uncommitted changes (a ``.bak`` keeps them); never past a KiCad lock or a
            change made during the run.

    The answer is ``yes`` when the board was written, or when it had nothing to centre or widen; ``no`` when every
    change was refused, the write was, or a routed block would not stay whole. Read ``nets`` and ``centring_reason``
    with either answer.

    Raises:
        KeepPourError: ``keep_pour`` is not between 0 and 1.
        InputError: ``board`` is missing or no ``.kicad_pcb``, or a block group of it is broken.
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
    read = BoardAsRead(pcb)
    text = read.text
    skipped = require_intact_groups(text, None)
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
        new_errors=other_errors(base.checked, current.checked),
        notes=[*roles.notes, *_chain_notes(chains)],
        not_written="",
        write=None,
        seconds=0.0,
    )
    if current is base:
        return _answer(_unless_refused(data), data, started, skipped, not_written=_nothing_kept(data))
    if why := blocks_not_whole(text, current.filled):
        return _answer(Answer.NO, _none_kept(data), started, skipped, not_written=why)
    wrote = write_board(read, current.filled.encode("utf-8"), force=force)
    data = data.model_copy(update={"write": wrote.data})
    if not wrote.written:
        return _answer(Answer.NO, _none_kept(data), started, skipped, not_written=wrote.not_written)
    return _answer(Answer.YES, data, started, (*skipped, *wrote.skipped), not_written="")


def _none_kept(data: FinishData) -> FinishData:
    """``data`` of a board that is not written after all: what was kept on the way is on no board."""
    nets = [net.model_copy(update={"kept": False, "reason": _NOT_ON_BOARD}) if net.kept else net for net in data.nets]
    update: dict[str, object] = {"nets": nets}
    if data.centring_kept:
        update |= {"centring_kept": False, "centring_reason": _NOT_ON_BOARD}
    return data.model_copy(update=update)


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
        staged = stage_to_compare(run.pcb, Path(tmp), text)
        report = refill_and_check(staged)
        filled = staged.read_text(encoding="utf-8")
    pours = {net: pour_state(filled, net) for net in run.grounds}
    return _Judged(
        drc_summary(report), CheckedBoard(filled, report), {net: state for net, state in pours.items() if state.pieces}
    )


def _worse(base: _Judged, now: _Judged, *, keep: float) -> str:
    """Why ``now`` is not as good as the board was: ``""`` when it is."""
    if loss := drc_loss(base.drc, now.drc):
        return f"it leaves {loss}"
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


def _unless_refused(data: FinishData) -> Answer:
    """The answer when nothing was kept: ``no`` when a change was refused, ``yes`` when there was none to make."""
    refused = bool(data.centring_reason) or any(net.widened and not net.kept for net in data.nets)
    return Answer.NO if refused else Answer.YES


def _answer(
    answer: Answer, data: FinishData, started: float, skipped: tuple[Skipped, ...], *, not_written: str
) -> Outcome:
    update = {"not_written": not_written, "seconds": seconds_since(started)}
    return Outcome(command=_COMMAND, answer=answer, data=data.model_copy(update=update), skipped=skipped)
