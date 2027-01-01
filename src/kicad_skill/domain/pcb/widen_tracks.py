"""Supply tracks widened into the room around them: more copper for the current, never less clearance.

Each track piece of one net may grow to the smallest of twice its routed width, the net's ceiling, and what the copper
around it leaves: every foreign pad, track, via, hole, keep-out and the board edge stays its clearance away from the
widened piece, its round ends included. A piece widens evenly about its centre line, so nothing else moves.

A run of pieces joined end to end, two at each joint with no pad or via of the net there, all routed in one width,
gets one width: the least its pieces allow. A step in width inside a run would be a neck that carries no more than its
narrow side, and round-bends cannot round a corner across it. A run with no room to spare keeps its width; none gets
narrower.

Copper pours are no obstacle: they yield when the zones are refilled, and what they lose is the caller's to judge
(KiCad refills, and the caller weighs the ground that is left against the copper gained). So one net is widened per
call, and the board is read afresh for the next: a net widened earlier is foreign copper to the next one.

Pure text in, text out.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fnmatch import fnmatchcase
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import TrackView, read_board
from kicad_skill.domain.pcb.keep_clear import KeepClear, OwnCopper, Shape, TrackGaps, own_copper
from kicad_skill.domain.pcb.polygon import Point, flatten_arc, segment_distance
from kicad_skill.domain.pcb.zones import net_fills
from kicad_skill.domain.routing.copper import board_span

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "DEFAULT_CAP",
    "DEFAULT_KEEP",
    "PourState",
    "ShrunkPour",
    "WidenedNet",
    "Widening",
    "WidthCapError",
    "WidthCaps",
    "order_by_width",
    "parse_cap",
    "pour_loss",
    "pour_state",
    "room_beside",
    "shapes_near",
    "shrunk_pours",
    "widen_net",
    "widening_order",
]

#: The widest a supply track is made unless a pattern says otherwise, mm.
DEFAULT_CAP = 3.0

#: The share of each ground pour's area that widening must leave.
DEFAULT_KEEP = 0.95

#: A track grows to at most this many times its routed width.
_GROWTH = 2.0

#: Widths are written on this grid, mm, rounded down so rounding never eats into the clearance. A grid this coarse
#: keeps a run of pieces from carrying a dozen widths a hair apart, and drops gains too small to matter.
_GRID = 0.05

#: An arc's centre line is measured on chords this close to the true curve, mm; the room is shrunk by as much.
_SAGITTA = 0.002

_DIGITS = 6

#: Two piece ends are one joint when they agree to this many decimals of a millimetre, as round-bends joins them.
_JOINT = 4
_PAIR = 2


class WidthCapError(ValueError):
    """A width ceiling that is not ``PATTERN=MM`` with a width above 0."""


def parse_cap(text: str) -> tuple[str, float]:
    """A net pattern and its ceiling, written ``PATTERN=MM`` (the last ``=`` splits, so a pattern may hold one).

    Raises:
        WidthCapError: the text is not ``PATTERN=MM`` with a width above 0.

    Example:
        >>> parse_cap("+5V=2.5")
        ('+5V', 2.5)
    """
    pattern, _, width = text.rpartition("=")
    try:
        mm = float(width)
    except ValueError:
        mm = 0.0
    if not pattern.strip() or not mm > 0:
        raise WidthCapError(f"a width ceiling is written PATTERN=MM with MM above 0, such as +5V=2.5; got {text!r}")
    return pattern, mm


@dataclass(frozen=True)
class WidthCaps:
    """The widest each net may become, mm: the first pattern matching the net's name, else ``default``.

    Example:
        >>> WidthCaps(patterns=(("+5V", 2.0),)).of("+5V"), WidthCaps().of("VIN")
        (2.0, 3.0)
    """

    default: float = DEFAULT_CAP
    patterns: tuple[tuple[str, float], ...] = ()

    def of(self, net: str) -> float:
        return next((cap for pattern, cap in self.patterns if fnmatchcase(net, pattern)), self.default)


@dataclass(frozen=True)
class WidenedNet:
    """What widening did to one net: its track pieces, how many grew, their distinct widths before and after, mm."""

    net: str
    pieces: int
    widened: int
    widths_before: tuple[float, ...]
    widths_after: tuple[float, ...]


@dataclass(frozen=True)
class Widening:
    """The board ``text`` with one net's tracks widened, and what happened to them."""

    text: str
    net: WidenedNet


@dataclass(frozen=True)
class PourState:
    """A net's poured copper after a fill: how many separate pieces it is, and their area, mm2."""

    pieces: int
    area: float


def pour_state(text: str, net: str) -> PourState:
    """The filled copper of ``net``'s zones in a board ``text`` KiCad has filled."""
    fills = net_fills(text, net)
    return PourState(len(fills), sum(piece.area for _, _, piece in fills))


def pour_loss(before: Mapping[str, PourState], after: Mapping[str, PourState], *, keep: float) -> str:
    """Why the pours ``after`` a widening are not good enough: ``""`` when each keeps its pieces and its share.

    A pour that falls into more pieces has lost a strip that held it together; one that keeps less than ``keep`` of
    its area has given too much to the tracks.

    Example:
        >>> pour_loss({"GND": PourState(1, 100.0)}, {"GND": PourState(1, 94.0)}, keep=0.95)
        "GND's pour keeps 94.0% of its area (94.00 of 100.00 mm2), 95% is the least allowed"
    """
    for net, was in sorted(before.items()):
        now = after.get(net, PourState(0, 0.0))
        if now.pieces > was.pieces:
            return f"{net}'s pour falls into {now.pieces} pieces, it had {was.pieces}"
        if now.area < keep * was.area:
            kept = f"{100 * now.area / was.area:.1f}% of its area ({now.area:.2f} of {was.area:.2f} mm2)"
            return f"{net}'s pour keeps {kept}, {100 * keep:g}% is the least allowed"
    return ""


@dataclass(frozen=True)
class ShrunkPour:
    """A net's poured copper that keeps less than it should: its area, mm2, ``before`` and ``after``."""

    net: str
    before: float
    after: float

    @property
    def percent(self) -> float:
        """How much of its area it keeps, rounded down, so that it never reads as the share it falls short of.

        Example:
            >>> ShrunkPour("GND", 1000.0, 949.9).percent
            94.9
        """
        return math.floor(round(1000 * self.after / self.before, 6)) / 10


def shrunk_pours(before: Mapping[str, float], after: Mapping[str, float], *, keep: float) -> tuple[ShrunkPour, ...]:
    """The nets whose pour keeps less than ``keep`` of its area, a gone one included, in the order of ``before``.

    Exactly ``keep`` is enough. The areas are taken as they are told, mm2, so a reader who compares them finds the same.

    Example:
        >>> shrunk_pours({"GND": 100.0, "GNDA": 100.0}, {"GND": 95.0, "GNDA": 94.9}, keep=0.95)
        (ShrunkPour(net='GNDA', before=100.0, after=94.9),)
    """
    return tuple(ShrunkPour(net, was, now) for net, was in before.items() if (now := after.get(net, 0.0)) < keep * was)


def widening_order(board: BoardGeometry, nets: Iterable[str]) -> list[str]:
    """``nets`` that have tracks on ``board``, in the order of :func:`order_by_width`."""
    return order_by_width(board.tracks, nets)


def order_by_width(tracks: Iterable[TrackView], nets: Iterable[str]) -> list[str]:
    """``nets`` that have ``tracks``, widest-routed first (a stand-in for current: a board holds no current figures).

    Ties go by name, so the order never depends on the order of the tracks.
    """
    widest: dict[str, float] = {}
    for one in tracks:
        widest[one.net] = max(widest.get(one.net, 0.0), one.width)
    return sorted((net for net in set(nets) if net in widest), key=lambda net: (-widest[net], net))


def widen_net(text: str, *, net: str, cap: float, gaps: TrackGaps | None = None) -> Widening:
    """Widen every run of ``net``'s tracks on the board ``text`` into the room around it, up to ``cap`` mm.

    Args:
        text: the board file's text.
        net: the net whose tracks grow.
        cap: the widest a piece may become, mm.
        gaps: the clearances the widened copper keeps; the defaults when not given.

    Returns:
        The new text (unchanged when no piece could grow) and what happened to the net's pieces.

    Raises:
        BoardFileError, BoardGeometryError: the text is not a whole board.
    """
    board = read_board(text)
    spans = [item for item in board_span(text).items if item.is_list and item.head in ("segment", "arc")]
    keep = KeepClear(board, gaps or TrackGaps())
    changes: list[tuple[Span, float]] = []
    before: list[float] = []
    after: list[float] = []
    pieces = [(span, one) for span, one in zip(spans, board.tracks, strict=True) if one.net == net]
    wanted = [_new_width(one, keep.foreign(net, one.layer), cap=cap) for _, one in pieces]
    for run in _runs(board, net, [one for _, one in pieces]):
        least = min(wanted[index] for index in run)
        for index in run:
            wanted[index] = least
    for (span, one), width in zip(pieces, wanted, strict=True):
        before.append(one.width)
        after.append(width)
        if width > one.width:
            changes.append((span, width))
    for span, width in sorted(changes, key=lambda change: change[0].start, reverse=True):
        text = _set_width(text, span, width)
    done = WidenedNet(net, len(pieces), len(changes), _distinct(before), _distinct(after))
    return Widening(text, done)


def _runs(board: BoardGeometry, net: str, pieces: Sequence[TrackView]) -> list[list[int]]:
    """The indices of ``pieces`` grouped into runs: joined end to end, two at a joint, no own pad or via, one width."""
    ends: dict[tuple[str, float, float], list[int]] = {}
    for index, one in enumerate(pieces):
        for point in (one.start, one.end):
            ends.setdefault((one.layer, round(point.x, _JOINT), round(point.y, _JOINT)), []).append(index)
    leader = list(range(len(pieces)))

    def find(index: int) -> int:
        while leader[index] != index:
            leader[index] = leader[leader[index]]
            index = leader[index]
        return index

    own: dict[str, list[OwnCopper]] = {}
    for (layer, x, y), at in ends.items():
        if len(at) != _PAIR or not math.isclose(pieces[at[0]].width, pieces[at[1]].width, abs_tol=1e-9):
            continue
        copper = own.setdefault(layer, own_copper(board, net, layer))
        if any(item.covers(Point(x, y)) for item in copper):
            continue
        leader[find(at[0])] = find(at[1])
    runs: dict[int, list[int]] = {}
    for index in range(len(pieces)):
        runs.setdefault(find(index), []).append(index)
    return list(runs.values())


def _distinct(widths: Iterable[float]) -> tuple[float, ...]:
    return tuple(sorted({round(width, _DIGITS) for width in widths}))


def _centre_line(one: TrackView) -> tuple[tuple[Point, ...], float]:
    """The piece's centre line as a polyline, and how far it may lie inside the true curve, mm."""
    if one.mid is None:
        return (one.start, one.end), 0.0
    return flatten_arc(one.start, one.mid, one.end, sagitta=_SAGITTA), _SAGITTA


def _new_width(one: TrackView, foreign: Sequence[Shape], *, cap: float) -> float:
    """The widest the piece may become: twice its width, the cap and the room, on the grid; never narrower."""
    line, slack = _centre_line(one)
    target = min(_GROWTH * one.width, cap)
    half = target / 2
    for shape in shapes_near(line, foreign, reach=half):
        half = min(half, room_beside(line, shape) - slack)
    width = math.floor(2 * half / _GRID + 1e-6) * _GRID
    return round(width, _DIGITS) if width > one.width else one.width


def shapes_near(line: Sequence[Point], foreign: Sequence[Shape], *, reach: float) -> Iterable[Shape]:
    """The shapes whose box comes within ``reach`` plus their own gap of the line's box: no other can limit it."""
    x0, x1 = min(p.x for p in line), max(p.x for p in line)
    y0, y1 = min(p.y for p in line), max(p.y for p in line)
    for shape in foreign:
        margin = reach + shape.gap
        box = shape.box
        if box.x0 - margin <= x1 and x0 <= box.x1 + margin and box.y0 - margin <= y1 and y0 <= box.y1 + margin:
            yield shape


def room_beside(line: Sequence[Point], shape: Shape) -> float:
    """The half width the centre line can carry before its copper comes within the shape's gap."""
    if shape.solid is not None and any(shape.solid.contains(p) for p in line):
        return 0.0
    nearest = min(segment_distance(a, b, p, q) for a, b in pairwise(line) for p, q in shape.lines)
    return nearest - shape.half - shape.slack - shape.gap


def _set_width(text: str, span: Span, width: float) -> str:
    """The text with the ``(width ...)`` of the track ``span`` set to ``width``."""
    child = next(item for item in span.items if item.is_list and item.head == "width")
    value = child.items[1]
    return text[: value.start] + f"{width:g}" + text[value.end :]
