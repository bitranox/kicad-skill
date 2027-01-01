"""New straight tracks cut in two where another track of their net starts on them, so that KiCad sees the joint.

KiCad's DRC calls the end of a track loose (``track_dangling``) when no other copper of its net counts for it. A track
that has both ends of a short piece within its copper counts for one of them alone: the end that lies nearer to an end
of its own. A branch that leaves the middle of a straight with a short piece therefore reads as loose when the straight
ends on the side the piece runs to: it counts for the far end of the piece. A bend made round makes that likelier, for
it ends the straight earlier and may leave a stub of the branch's first piece. Nothing is wrong with the copper; what is
missing is an end of the straight at the joint. Cut there, the two halves have one each.

Only a straight that such a piece starts on is cut. Neither the copper nor any other track changes.
"""

from __future__ import annotations

import math
from collections import defaultdict
from itertools import pairwise
from typing import TYPE_CHECKING, Final

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Point, point_segment_distance
from kicad_skill.domain.pcb.replaced_copper import CopperSwap, replace_copper
from kicad_skill.domain.pcb.track_paths import node_of, straight_tracks, track_line

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from kicad_skill.domain.pcb.geometry import TrackView

__all__ = ["cut_at_joints"]

#: Off a straight by less than this, mm, an end lies on it: a file holds four decimals.
_WRITTEN: Final = 1.5e-4


def cut_at_joints(text: str, *, standing: str) -> str:
    """The board ``text`` with its straight tracks cut where a short piece of their net starts on them.

    Args:
        text: the board.
        standing: the board before the new tracks: what it has is left as it is.

    Raises:
        BoardFileError, BoardGeometryError: a text is not a whole board.
    """
    board = read_board(text)
    stays = frozenset(read_board(standing).tracks)
    beside: dict[tuple[str, str], list[TrackView]] = defaultdict(list)
    for view in board.tracks:
        beside[view.net, view.layer].append(view)
    swaps: list[CopperSwap] = []
    for track in straight_tracks(text, board):
        run = track.view
        if run in stays:
            continue
        others = (other for other in beside[run.net, run.layer] if other is not run)
        if cuts := _cuts(run, others):
            swaps += (
                CopperSwap(track_line(track, one, other), (track.index,))
                for one, other in pairwise((run.start, *cuts, run.end))
            )
    return replace_copper(text, swaps).text


def _cuts(run: TrackView, others: Iterable[TrackView]) -> tuple[Point, ...]:
    """Where ``run`` is to be cut, from its start on."""
    found = {node_of(at): at for other in others for at in _joint(run, other)}
    return tuple(sorted(found.values(), key=lambda at: _gap(run.start, at)))


def _joint(run: TrackView, piece: TrackView) -> Iterator[Point]:
    """The place on ``run``, off both its ends, where ``piece`` starts, if both ends of the piece lie in its copper."""
    ends = sorted((piece.start, piece.end), key=lambda end: _off(run, end))
    near, far = ends
    if _off(run, far) > (run.width + piece.width) / 2:
        return
    at = near if _off(run, near) <= _WRITTEN else _foot(run, near)
    if min(_gap(run.start, at), _gap(at, run.end)) > _WRITTEN:
        yield at


def _off(run: TrackView, at: Point) -> float:
    return point_segment_distance(at, run.start, run.end)


def _foot(run: TrackView, at: Point) -> Point:
    """The point of ``run`` nearest to ``at``."""
    x, y = run.end.x - run.start.x, run.end.y - run.start.y
    part = ((at.x - run.start.x) * x + (at.y - run.start.y) * y) / (x * x + y * y)
    part = min(1.0, max(0.0, part))
    return Point(run.start.x + part * x, run.start.y + part * y)


def _gap(a: Point, b: Point) -> float:
    return math.dist((a.x, a.y), (b.x, b.y))
