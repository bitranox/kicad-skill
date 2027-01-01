"""The straight tracks of a board as paths: rows of tracks one new track may stand for.

A path is the straight tracks of one net name, layer, width and owner that meet end to end. It ends at a pad or via of
its net, at a branch, and where the width or the owner (a block group, another group, none) changes, so nothing drawn
in place of a path joins two of them.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.keep_clear import own_copper
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.replaced_copper import copper_owners, owner_name
from kicad_skill.domain.sexpr import quoted

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView
    from kicad_skill.domain.pcb.keep_clear import OwnCopper

__all__ = [
    "PAIR",
    "Node",
    "Owner",
    "Path",
    "Track",
    "node_of",
    "straight_tracks",
    "track_line",
    "track_paths",
    "why_apart",
]

#: Two track ends meeting make a corner; more make a branch.
PAIR = 2

_DIGITS = 4

Node = tuple[float, float]


@dataclass(frozen=True)
class Owner:
    """Whose a track is: the places of the board's groups that list it, and what a message calls them."""

    groups: frozenset[int]
    name: str


@dataclass(frozen=True)
class Track:
    """A straight track.

    Attributes:
        index: its place among the board's tracks, arcs and vias, as a :class:`CopperSwap` names it.
        view: where it runs, on the net KiCad shows.
        net: its net as the file writes it.
        owner: whose it is.
    """

    index: int
    view: TrackView
    net: str
    owner: Owner


def straight_tracks(text: str, board: BoardGeometry) -> list[Track]:
    """The straight tracks of ``board``, which was read from ``text``."""
    items, groups = copper_items(text), board_groups(text)
    owners = [Owner(owner, owner_name(owner, groups)) for owner in copper_owners(items, groups)]
    places = [place for place, item in enumerate(items) if item.kind != CopperKind.VIA]
    return [
        Track(place, view, items[place].net, owners[place])
        for place, view in zip(places, board.tracks, strict=True)
        if not view.is_arc
    ]


@dataclass(frozen=True)
class Path:
    """Straight tracks of one width and one owner in a row: ``points`` has one more entry than ``tracks``.

    ``holds`` are the places other copper of the net may join it: an arc never takes the straight there.
    ``open_ends`` are the net's points where two tracks of different widths or owners meet, and a path ends.
    """

    tracks: tuple[Track, ...]
    points: tuple[Point, ...]
    holds: tuple[Point, ...]
    open_ends: frozenset[Node]

    @property
    def first(self) -> TrackView:
        return self.tracks[0].view

    def item(self, start: Point, end: Point, mid: Point | None = None) -> str:
        """A track of this path's width, layer and net as the file writes it; an arc when it has a ``mid``."""
        return track_line(self.tracks[0], start, end, mid)


def track_line(like: Track, start: Point, end: Point, mid: Point | None = None) -> str:
    """A track of the width, the layer and the net of ``like`` as the file writes it; an arc when it has a ``mid``."""
    kind, between = ("segment", "") if mid is None else ("arc", f" (mid {_shown(mid)})")
    return (
        f"\t({kind} (start {_shown(start)}){between} (end {_shown(end)}) (width {like.view.width:g})"
        f" (layer {quoted(like.view.layer)}) (net {quoted(like.net)}))\n"
    )


def node_of(point: Point) -> Node:
    return (round(point.x, _DIGITS), round(point.y, _DIGITS))


def track_paths(board: BoardGeometry, tracks: Sequence[Track], *, tails: bool = False) -> Iterator[Path]:
    """The paths of ``tracks``, the straight tracks of ``board``.

    With ``tails`` a path runs on over a track that lies whole in the pad or via the path ends in, to that track's end.
    """
    groups: dict[tuple[str, str], list[Track]] = defaultdict(list)
    for track in tracks:
        if node_of(track.view.start) != node_of(track.view.end):
            groups[track.net, track.view.layer].append(track)
    for group in groups.values():
        yield from _net_paths(board, group, tails=tails)


def _net_paths(board: BoardGeometry, group: list[Track], *, tails: bool) -> Iterator[Path]:
    """The paths of ``group``, the tracks of one net on one layer."""
    net, layer = group[0].view.net, group[0].view.layer
    ends: dict[Node, int] = defaultdict(int)
    for view in board.tracks:
        if (view.net, view.layer) == (net, layer):
            ends[node_of(view.start)] += 1
            ends[node_of(view.end)] += 1
    meeting: dict[Node, list[Track]] = defaultdict(list)
    for track in group:
        meeting[node_of(track.view.start)].append(track)
        meeting[node_of(track.view.end)].append(track)
    own = own_copper(board, net, layer)
    open_pairs = {
        node: here
        for node, here in meeting.items()
        if len(here) == ends[node] == PAIR and not _covered(node, here if tails else (), own)
    }
    joints = {node for node, pair in open_pairs.items() if not why_apart(*pair)}
    holds = [shape.centre for shape in own]
    todo = {track.index: track for track in group}
    while todo:
        chain, points = _chain(next(iter(todo.values())), meeting, joints)
        for track in chain:
            todo.pop(track.index, None)
        inner = {node_of(point) for point in points}
        others = [Point(*node) for node in ends if node not in inner]
        yield Path(tuple(chain), tuple(points), (*holds, *others), frozenset(open_pairs.keys() - joints))


def _covered(node: Node, here: Sequence[Track], own: Sequence[OwnCopper]) -> bool:
    """Whether a pad or via of the net lies over ``node``, and none of the tracks ``here`` lies whole inside it."""
    over = [shape for shape in own if shape.covers(Point(*node))]
    tail = any(shape.covers(track.view.start) and shape.covers(track.view.end) for shape in over for track in here)
    return bool(over) and not tail


def why_apart(one: Track, other: Track) -> str:
    """Why no track can stand for both, which meet end to end; ``""`` when one can."""
    reasons: list[str] = []
    if one.view.width != other.view.width:
        reasons.append("the two tracks differ in width")
    if one.owner != other.owner:
        reasons.append(f"the two tracks are not in the same group ({one.owner.name}, {other.owner.name})")
    return "; ".join(reasons)


def _chain(track: Track, meeting: dict[Node, list[Track]], joints: set[Node]) -> tuple[list[Track], list[Point]]:
    """``track`` with everything joined to it end to end at the ``joints``, and the points along it."""
    chain, points = [track], [track.view.start, track.view.end]
    for _ in range(2):
        while (node := node_of(points[-1])) in joints:
            following = next(t for t in meeting[node] if t.index != chain[-1].index)
            if following in chain:
                break
            chain.append(following)
            points.append(following.view.end if node_of(following.view.start) == node else following.view.start)
        chain.reverse()
        points.reverse()
    return chain, points


def _shown(point: Point) -> str:
    return f"{round(point.x, _DIGITS) + 0.0:.10g} {round(point.y, _DIGITS) + 0.0:.10g}"
