"""The tracks of chosen nets that run from a part's pads, deleted before the part is turned and its nets re-routed.

KiCadRoutingTools undoes a whole net (``--nets ... --undo``), which suits a part's signal nets: their copper is
routed again anyway. A ground net is different: most of it is pour, and its vias include stitch and cooling vias
that serve other parts. So for a ground net only the chains of tracks that start at one of the part's pads are
taken: from each track whose end lies on such a pad, on to every track of the same net and layer that shares an
end with it, stopping at a via (it stays, and keeps whatever else it joins) and at any other part's pad.

A track that is locked or that a routed block's group holds stays too, and a chain ends where it meets one, as at a via.
Taking a block's track would leave its group with a member that names nothing.

Example:
    >>> without_attached_tracks("(kicad_pcb)", ["J5"], ("GND",))
    WithoutChains(text='(kicad_pcb)', locked=())
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.block_copper import block_group_members, without_items
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import COPPER_LAYERS

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView
    from kicad_skill.domain.pcb.pads import PadView
    from kicad_skill.domain.pcb.polygon import Point

__all__ = ["WithoutChains", "attached_tracks", "without_attached_tracks"]

#: How close two track ends must be to count as one point, mm.
_SAME = 1e-3


def _on_pad(point: Point, pad: PadView, track: TrackView) -> bool:
    drilled = any(layer in ("*.Cu", "F&B.Cu") for layer in pad.layers)
    if not drilled and track.layer not in pad.layers:
        return False
    return pad.outline.box.contains(point, margin=track.width / 2) and track.layer in COPPER_LAYERS


def _same(a: Point, b: Point) -> bool:
    return abs(a.x - b.x) <= _SAME and abs(a.y - b.y) <= _SAME


def _joined(end: Point, track: TrackView, other: TrackView) -> bool:
    """Whether ``other`` goes on from the ``end`` of ``track``: same net, same layer, an end at the same point."""
    return (other.net, other.layer) == (track.net, track.layer) and (_same(end, other.start) or _same(end, other.end))


def attached_tracks(
    board: BoardGeometry, reference: str, nets: Collection[str], *, kept: Collection[int] = ()
) -> frozenset[int]:
    """The indices into ``board.tracks`` of the chains of ``nets`` that start at ``reference``'s pads.

    ``kept`` are the indices of tracks that stay: none of them is in a chain, and a chain ends where one of them ends.
    """
    own = [pad for fp in board.footprints if fp.reference == reference for pad in fp.pads if pad.net in nets]
    others = [pad for fp in board.footprints if fp.reference != reference for pad in fp.pads if pad.net in nets]
    vias = [v.position for v in board.vias]
    tracks = list(board.tracks)
    chosen = {
        i
        for i, t in enumerate(tracks)
        if i not in kept
        and t.net in nets
        and any(_on_pad(end, pad, t) for end in (t.start, t.end) for pad in own if pad.net == t.net)
    }
    staying = [tracks[i] for i in kept]
    frontier = list(chosen)
    while frontier:
        current = tracks[frontier.pop()]
        for end in (current.start, current.end):
            if any(_same(end, at) for at in vias) or any(_on_pad(end, pad, current) for pad in others):
                continue
            if any(_joined(end, current, stays) for stays in staying):
                continue
            for j, other in enumerate(tracks):
                if j not in chosen and _joined(end, current, other):
                    chosen.add(j)
                    frontier.append(j)
    return frozenset(chosen)


@dataclass(frozen=True)
class WithoutChains:
    """A board without the chains at some parts' pads, and the nets of which a locked track in no block group stays."""

    text: str
    locked: tuple[str, ...]


def without_attached_tracks(text: str, references: Collection[str], nets: Collection[str]) -> WithoutChains:
    """The board text without the chains of ``nets`` that start at the pads of ``references`` (see the module text)."""
    held = block_group_members(text)
    # the board's tracks and its copper items are both in file order, so leaving the vias out gives the same indices
    items = copper_items(text)
    tracks = [(place, item) for place, item in enumerate(items) if item.kind is not CopperKind.VIA]
    kept = frozenset(i for i, (_, item) in enumerate(tracks) if item.locked or item.uuid in held)
    board = read_board(text)
    chained = {i for reference in references for i in attached_tracks(board, reference, nets)}
    doomed = {i for reference in references for i in attached_tracks(board, reference, nets, kept=kept)}
    return WithoutChains(
        text=without_items(text, {tracks[i][0] for i in doomed}) if doomed else text,
        locked=tuple(sorted({board.tracks[i].net for i in chained & kept if tracks[i][1].uuid not in held})),
    )
