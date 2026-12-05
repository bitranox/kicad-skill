"""A ``.kicad_pcb`` as board geometry, read from its text alone (KiCad's Python board module not needed).

Contents:
    * :mod:`.frame` - a footprint's own frame: its numbers, drawings and where they land on the board
    * :mod:`.polygon` - points, boxes, polygons, crossings, distances, hulls and flattened arcs
    * :mod:`.shapes` - drawings as polylines, and lines chained into closed outlines
    * :mod:`.pads` - pads: centre, absolute angle, size, drill, net and copper outline
    * :mod:`.texts` - a footprint's reference text and the box its glyphs fill
    * :mod:`.geometry` - :func:`~kicad_skill.domain.pcb.geometry.read_board`: the whole board
"""

from __future__ import annotations

__all__: list[str] = []
