"""How wide each net's tracks stand on a board, so that a net routed again comes out no narrower.

A net's width is the one that at least half the length of its tracks has or exceeds. A short neck at a pad makes no net
narrow by it, and a short wide piece makes none wide. :func:`stood_widths` reads it off the board before a change;
:meth:`StoodWidths.raised` says which nets need that width named to the router, since the one they would get otherwise
is smaller; :func:`narrowed` compares two boards and says which nets lost width all the same.

Example:
    >>> from kicad_skill.domain.pcb.geometry import read_board
    >>> from kicad_skill.domain.pcb.net_clearances import NetClearances
    >>> track = '(segment (start 0 0) (end {} 0) (width {}) (layer "F.Cu") (net "VIN"))'
    >>> board = "(kicad_pcb " + track.format(9, 0.6) + track.format(2, 0.4) + ")"
    >>> stood = stood_widths(read_board(board), NetClearances())
    >>> stood.tracks, stood.raised(("VIN",), lambda net: 0.4), stood.raised(("VIN",), lambda net: 1.0)
    ({'VIN': 0.6}, {'VIN': 0.6}, {})
    >>> narrowed(read_board(board), read_board(board.replace("0.6", "0.4")))
    (NarrowedNet(net='VIN', stood=0.6, widths=(0.4,), length=11.0),)
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.net_clearances import NetClearances

__all__ = ["NarrowedNet", "StoodWidths", "drawn_narrower", "narrowed", "stood_widths"]

#: Two widths nearer than this are one, mm: KiCad's grid is 1 nm.
_SAME = 1e-6
#: How much narrow track a net may gain and still count as wide, mm, when no run is known to have drawn it narrower: the
#: necks at its pads.
_NECKS = 5.0
#: What rounding may add to a net's length when its tracks are only shifted or turned, mm.
_ROUNDING = 0.01


@dataclass(frozen=True)
class StoodWidths:
    """What the tracks of a board's nets measured; made without arguments, it asks nothing of any net.

    Attributes:
        tracks: each net's width (module text), mm; a net without a track is not in it.
        classes: the width the project's net class gives each of these nets, mm; one without is not in it.
    """

    tracks: Mapping[str, float] = field(default_factory=dict[str, float])
    classes: Mapping[str, float] = field(default_factory=dict[str, float])

    def raised(self, nets: Iterable[str], own: Callable[[str], float]) -> dict[str, float]:
        """Those of ``nets`` whose tracks were wider than ``own`` would make them, with that width."""
        return {net: self.tracks[net] for net in nets if self.tracks.get(net, 0.0) > own(net) + _SAME}


class NarrowedNet(NamedTuple):
    """A net whose tracks lost width.

    Attributes:
        net: the net, as KiCad shows it.
        stood: its width before, mm.
        widths: the widths of its tracks that are narrower now, mm, the smallest first.
        length: how long these are together, mm.
    """

    net: str
    stood: float
    widths: tuple[float, ...]
    length: float


def _lengths(board: BoardGeometry) -> dict[str, dict[float, float]]:
    """Per net, how long its tracks of each width are together, mm."""
    found: dict[str, dict[float, float]] = defaultdict(lambda: defaultdict(float))
    for track in board.tracks:
        if track.net:
            found[track.net][track.width] += sum(
                math.dist((a.x, a.y), (b.x, b.y)) for a, b in zip(track.points, track.points[1:], strict=False)
            )
    return found


def _width(lengths: Mapping[float, float]) -> float:
    """The width at least half of the length has or exceeds."""
    half, wide = sum(lengths.values()) / 2, 0.0
    for width in sorted(lengths, reverse=True):
        wide += lengths[width]
        if wide >= half:
            return width
    return 0.0


def stood_widths(board: BoardGeometry, classes: NetClearances) -> StoodWidths:
    """The width of every net with a track on ``board``, and what its net class in ``classes`` gives it."""
    tracks = {net: _width(lengths) for net, lengths in _lengths(board).items()}
    given = {net: classes.track_width(net) for net in tracks}
    return StoodWidths(tracks, {net: width for net, width in given.items() if width is not None})


def _thin(lengths: Mapping[float, float], stood: float) -> dict[float, float]:
    """Of ``lengths``, the ones of the widths below ``stood``."""
    return {width: length for width, length in lengths.items() if width < stood - _SAME}


def drawn_narrower(before: BoardGeometry, after: BoardGeometry, stood: Mapping[str, float]) -> frozenset[str]:
    """The nets of ``stood`` that have more track narrower than the width it gives them on ``after`` than on ``before``.

    Between the boards before and after a router run, these are the nets that run drew narrower.
    """
    had, has = _lengths(before), _lengths(after)

    def thin(lengths: Mapping[str, Mapping[float, float]], net: str) -> float:
        return sum(_thin(lengths.get(net, {}), stood[net]).values())

    return frozenset(net for net in stood if thin(has, net) - thin(had, net) > _ROUNDING)


def narrowed(before: BoardGeometry, after: BoardGeometry, *, drawn: Collection[str] = ()) -> tuple[NarrowedNet, ...]:
    """The nets that are narrower on ``after`` than on ``before``, sorted.

    A net with narrow track on ``after`` is one of them when

    - it is one of ``drawn``: the caller knows that a run drew it narrower on purpose (:func:`drawn_narrower`);
    - or nothing wide is left of it;
    - or it gained narrow track, and either its width is smaller now (module text) or the gain is more than the necks at
      its pads take.

    One that lost wide track and has some still is not among them, nor one without a track on either board.
    """
    had, has = _lengths(before), _lengths(after)
    found: list[NarrowedNet] = []
    for net in sorted(had.keys() & has.keys()):
        stood = _width(had[net])
        thin = _thin(has[net], stood)
        length = sum(thin.values())
        gained = length - sum(_thin(had[net], stood).values())
        known = net in drawn or len(thin) == len(has[net])
        if thin and (known or (gained > _ROUNDING and (_width(has[net]) < stood - _SAME or gained > _NECKS))):
            found.append(NarrowedNet(net, stood, tuple(sorted(thin)), round(length, 2)))
    return tuple(found)
