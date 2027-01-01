"""The two-block board (:mod:`block_fixtures`) with both blocks routed, for the tests that move parts of it.

R1 and R2 are at (10, 10) and (10, 14), R3 and R4 at (35, 10) and (35, 14). Block ``left`` holds a locked track of
``A``, an arc of ``A`` and a via of ``A``; ``right`` a locked track of ``B``. ``LINK`` joins the blocks and is in none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from block_fixtures import BLOCKS, ident, two_blocks

from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import ZoneShape, zone_item

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.polygon import Point

#: The copper of ``left``.
LEFT = tuple(map(ident, ("a", "a-arc", "a-via")))
#: The track of ``LINK`` outside the blocks.
LINK = ident("link")


def track(name: str, net: str, *points: tuple[float, float], locked: bool = False) -> str:
    """A 0.25 mm track on ``F.Cu`` through two points, an arc through three, with the UUID of ``name``."""
    heads = ("start", "end") if len(points) == 2 else ("start", "mid", "end")
    path = " ".join(f"({head} {x} {y})" for head, (x, y) in zip(heads, points, strict=True))
    lock = " (locked yes)" if locked else ""
    kind = "segment" if len(points) == 2 else "arc"
    return f'\t({kind} {path} (width 0.25){lock} (layer "F.Cu") (net "{net}") (uuid "{ident(name)}"))'


def via(name: str, net: str, x: float, y: float, *, locked: bool = False) -> str:
    """A 0.6 mm through via with the UUID of ``name``."""
    lock = " (locked yes)" if locked else ""
    return (
        f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu"){lock} (net "{net}") (uuid "{ident(name)}"))'
    )


def group(block: str, *copper: str) -> str:
    """The group of ``block``: its parts and ``copper``."""
    parts = tuple(ident(ref) for ref, name in BLOCKS.items() if name == block)
    return render_group(BoardGroup(f"block:{block}", ident(f"group-{block}"), (*parts, *copper)))


def routed_blocks_board(*extra: str) -> str:
    """The board of the module text, with the ``extra`` items."""
    return two_blocks(
        track("a", "A", (9, 10), (9, 13), locked=True),
        track("a-arc", "A", (9, 13), (8.5, 13.5), (9, 14), locked=True),
        via("a-via", "A", 8, 12, locked=True),
        track("b", "B", (36, 10), (36, 14), locked=True),
        track("link", "LINK", (11, 10), (34, 10)),
        group("left", *LEFT),
        group("right", ident("b")),
        *extra,
    )


def outlined_blocks_board(*extra: str) -> str:
    """:func:`routed_blocks_board` with an outline KiCad does not read as filled, which would put all copper on it."""
    text = routed_blocks_board(*extra)
    line = '(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))'
    assert text.count(line) == 1
    return text.replace(line, line[:-1] + " (stroke (width 0.05) (type solid)) (fill no))")


def ground_pours() -> tuple[str, ...]:
    """A pour of ``GND`` over the whole of :func:`outlined_blocks_board` on each layer, not filled."""
    shape = ZoneShape(Box(0.5, 0.5, 49.5, 39.5).polygon())
    return tuple(zone_item("GND", layer, shape, name="pour GND").rstrip("\n") for layer in ("F.Cu", "B.Cu"))


def crowded_r2_board(*extra: str) -> str:
    """:func:`outlined_blocks_board` without an open net, on which moving R2 down is a gain.

    A ground pour on both layers joins the grounds, a loose track the via of ``left`` to its tracks, and a locked track
    of a net of its own lies 0.1 mm beside the ground pad of R2, a DRC error for as long as R2 stands there.
    """
    to_via = track("to-via", "A", (8, 12), (9, 12))
    beside = track("beside", "BESIDE", (11.725, 13.7), (11.725, 14.3), locked=True)
    return outlined_blocks_board(*ground_pours(), to_via, beside, *extra)


def places(text: str) -> dict[str, tuple[tuple[float, float], ...]]:
    """The points each track, arc and via of ``text`` is written with, by UUID: start, middle, end, or the centre."""
    board = read_board(text)
    points: list[tuple[Point, ...]] = [
        tuple(point for point in (item.start, item.mid, item.end) if point is not None) for item in board.tracks
    ]
    points += [(item.position,) for item in board.vias]
    items = sorted(copper_items(text), key=lambda item: item.kind.value == "via")
    return {item.uuid: tuple((p.x, p.y) for p in at) for item, at in zip(items, points, strict=True)}
