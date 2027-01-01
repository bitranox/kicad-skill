"""What the next drawing of a board is asked for beside its nets: ways between ground pads, and room at pads.

A drawing is made into a board, KiCad fills its pours, and what then is wrong at the grounds is asked for in the next
drawing (:meth:`DrawingAsks.after`): pads of a ground the pours do not join get ways between their groups, and a pad
with too few relief spokes gets room for them (:func:`relief_room`).

A pad the pour does not reach at all, tracks passing too near on every side, has no spoke that KiCad could call missing:
it reads as unconnected. A way to it does not put that right where the ground is poured on one side only, for a pour is
judged without its tracks. Such a pad gets no way but the room its pour needs to pass between it and a track
(:func:`pour_room`).

**What was asked for once stays asked for.** The next board has the way, so its pads are joined there, and a drawing
without it would part them again. Two pads count as joined only when every board so far joined them. A drawing asked for
the same as the one before would be the same, so a run ends there.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import child, floats
from kicad_skill.domain.pcb.keep_clear import on_layer
from kicad_skill.domain.pcb.net_islands import BoardPad
from kicad_skill.domain.routing.copper import board_span

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.sexpr import Span

__all__ = ["LEAST_ROOM", "DrawingAsks", "pour_room", "relief_room"]

#: The room a starved pad gets where its pour's spokes are narrower, mm: measured on one pad.
LEAST_ROOM = 0.35


@dataclass(frozen=True)
class DrawingAsks:
    """Ways and room one drawing is asked for.

    Attributes:
        links: the grounds that get ways, each with the group of every pad of it.
        room: the pads other nets stay further off, and by how much, mm.
    """

    links: Mapping[str, Mapping[BoardPad, int]] = field(default_factory=dict[str, "Mapping[BoardPad, int]"])
    room: Mapping[BoardPad, float] = field(default_factory=dict[BoardPad, float])

    def after(
        self,
        joined: Mapping[str, Mapping[BoardPad, int]],
        room: Mapping[BoardPad, float],
        *,
        only_room: Collection[BoardPad] = (),
    ) -> DrawingAsks:
        """What to ask for after a board on which the pads of each ground are ``joined`` so and those of ``room`` lack
        spokes or its pour.

        A ground whose pads are apart by pads of ``only_room`` alone gets no way: one would not join them to the pour.
        """
        nets = {*joined, *self.links}
        parted = {net: _parted(self.links.get(net), joined.get(net, {})) for net in sorted(nets)}
        links = {
            net: groups
            for net, groups in parted.items()
            if len({group for pad, group in groups.items() if pad not in only_room}) > 1
        }
        most = {pad: max(self.room.get(pad, 0.0), room.get(pad, 0.0)) for pad in {**self.room, **room}}
        return DrawingAsks(links, most)


def _parted(was: Mapping[BoardPad, int] | None, now: Mapping[BoardPad, int]) -> dict[BoardPad, int]:
    """The pads in one group where both readings have them in one, numbered by the first pad of each."""
    if was is None:
        was = dict.fromkeys(now, 0)
    pairs = {pad: (group, now.get(pad)) for pad, group in was.items()}
    number = {pair: place for place, pair in enumerate(dict.fromkeys(pairs.values()))}
    return {pad: number[pair] for pad, pair in pairs.items()}


def relief_room(text: str, board: BoardGeometry, pads: Iterable[BoardPad]) -> dict[BoardPad, float]:
    """The room each of ``pads`` needs for the relief spokes of its pour: their width, at least :data:`LEAST_ROOM`."""
    return {pad: max([LEAST_ROOM, *map(_spokes, zones)]) for pad, _, zones in _pours_of(text, board, pads)}


def pour_room(
    text: str, board: BoardGeometry, pads: Iterable[BoardPad], *, clearance: Callable[[str], float]
) -> dict[BoardPad, float]:
    """The room each of ``pads`` needs beyond its clearance to a track for its pour to pass between the two.

    ``clearance`` tells that of a net, mm. A track that asks for more than the pad's own net stands further off by that
    much already.

    That is the pour's relief gap round the pad, its least width and its clearance to the track, and never less than
    :func:`relief_room`: a pad the pour passes needs its spokes too.
    """
    least = relief_room(text, board, pads := tuple(pads))
    return {
        pad: max([least[pad], *(_passage(zone, clearance(net)) - clearance(net) for zone in zones)])
        for pad, net, zones in _pours_of(text, board, pads)
    }


def _pours_of(text: str, board: BoardGeometry, pads: Iterable[BoardPad]) -> Iterator[tuple[BoardPad, str, list[Span]]]:
    """Each of ``pads`` with its net and that net's pours on a layer of the pad, as the file writes them."""
    items = [item for item in board_span(text).items if item.is_list and item.head == "zone"]
    pours = [(view, item) for item, view in zip(items, board.zones, strict=True) if view.is_pour]
    layers = {
        BoardPad(part.reference, pad.number, pad.centre): (pad.net, pad.layers)
        for part in board.footprints
        for pad in part.pads
    }
    for one in pads:
        net, on = layers[one]
        yield (
            one,
            net,
            [item for view, item in pours if view.net == net and any(on_layer(on, name) for name in view.layers)],
        )


def _spokes(zone: Span) -> float:
    """How wide the relief spokes of a zone are written, mm; 0 where it says nothing."""
    return _number(child(zone, "fill"), "thermal_bridge_width")


def _passage(zone: Span, clearance: float) -> float:
    """How far a track stays off a pad when the pour of ``zone`` passes between them, mm."""
    gap = max(_number(child(zone, "connect_pads"), "clearance"), clearance)
    return _number(child(zone, "fill"), "thermal_gap") + _number(zone, "min_thickness") + gap


def _number(span: Span | None, head: str) -> float:
    """The number ``head`` of ``span`` holds; 0 where it says nothing."""
    return next(iter(floats(child(span, head))), 0.0) if span is not None else 0.0
