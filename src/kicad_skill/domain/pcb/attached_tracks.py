"""The tracks of chosen nets that run from a part's pads, deleted before the part is turned and its nets re-routed.

KiCadRoutingTools undoes a whole net (``--nets ... --undo``), which suits a part's signal nets: their copper is
routed again anyway. A ground net is different: most of it is pour, and its vias include stitch and cooling vias
that serve other parts. So for a ground net only the chains of tracks that start at one of the part's pads are
taken: from each track whose end lies on such a pad, on to every track of the same net and layer that shares an
end with it, stopping at a via (it stays, and keeps whatever else it joins) and at any other part's pad.

Example:
    >>> without_attached_tracks("(kicad_pcb)", "J5", ("GND",))
    '(kicad_pcb)'
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import COPPER_LAYERS
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView
    from kicad_skill.domain.pcb.pads import PadView
    from kicad_skill.domain.pcb.polygon import Point

__all__ = ["attached_tracks", "without_attached_tracks"]

#: How close two track ends must be to count as one point, mm.
_SAME = 1e-3
_TRACKS = frozenset({"segment", "arc"})


def _on_pad(point: Point, pad: PadView, track: TrackView) -> bool:
    drilled = any(layer in ("*.Cu", "F&B.Cu") for layer in pad.layers)
    if not drilled and track.layer not in pad.layers:
        return False
    return pad.outline.box.contains(point, margin=track.width / 2) and track.layer in COPPER_LAYERS


def _same(a: Point, b: Point) -> bool:
    return abs(a.x - b.x) <= _SAME and abs(a.y - b.y) <= _SAME


def attached_tracks(board: BoardGeometry, reference: str, nets: Collection[str]) -> frozenset[int]:
    """The indices into ``board.tracks`` of the chains of ``nets`` that start at ``reference``'s pads."""
    own = [pad for fp in board.footprints if fp.reference == reference for pad in fp.pads if pad.net in nets]
    others = [pad for fp in board.footprints if fp.reference != reference for pad in fp.pads if pad.net in nets]
    vias = [v.position for v in board.vias]
    tracks = list(board.tracks)
    chosen = {
        i
        for i, t in enumerate(tracks)
        if t.net in nets and any(_on_pad(end, pad, t) for end in (t.start, t.end) for pad in own if pad.net == t.net)
    }
    frontier = list(chosen)
    while frontier:
        current = tracks[frontier.pop()]
        for end in (current.start, current.end):
            if any(_same(end, at) for at in vias) or any(_on_pad(end, pad, current) for pad in others):
                continue
            for j, other in enumerate(tracks):
                if j in chosen or other.net != current.net or other.layer != current.layer:
                    continue
                if _same(end, other.start) or _same(end, other.end):
                    chosen.add(j)
                    frontier.append(j)
    return frozenset(chosen)


def without_attached_tracks(text: str, reference: str, nets: Collection[str]) -> str:
    """The board text without the chains of ``nets`` that start at ``reference``'s pads (see the module text)."""
    doomed = attached_tracks(read_board(text), reference, nets)
    if not doomed:
        return text
    items = [item for item in spans(text).items if item.head in _TRACKS]
    for item in sorted((items[i] for i in doomed), key=lambda i: i.start, reverse=True):
        end = item.end
        while end < len(text) and text[end] in " \t":
            end += 1
        if end < len(text) and text[end] == "\n":
            end += 1
        start = item.start
        while start > 0 and text[start - 1] in " \t":
            start -= 1
        text = text[:start] + text[end:]
    return text
