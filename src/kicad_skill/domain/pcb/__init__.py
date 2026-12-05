"""A ``.kicad_pcb`` as board geometry, read from its text alone (KiCad's Python board module not needed), and its lint.

Contents:
    * :mod:`.frame` - a footprint's own frame: its numbers, drawings and where they land on the board
    * :mod:`.polygon` - points, boxes, polygons, crossings, overlap, distances, hulls and flattened arcs
    * :mod:`.shapes` - drawings as polylines, and lines chained into closed outlines
    * :mod:`.pads` - pads: centre, absolute angle, size, drill, net and copper outline
    * :mod:`.texts` - a footprint's reference text and the box its ink fills
    * :mod:`.geometry` - :func:`~kicad_skill.domain.pcb.geometry.read_board`: the whole board, tracks included
    * :mod:`.roles` - :func:`~kicad_skill.domain.pcb.roles.derive_roles`: blocks, supply pins, decoupling, the rest
    * :mod:`.lint` - :func:`~kicad_skill.domain.pcb.lint.lint_board`: the placement rules a script can measure
    * :mod:`.role_lint` - the rules that need the roles: decoupling, thermal, blocks, power entry
    * :mod:`.lint_support` - the limits and helpers both rule sets share
    * :mod:`.placer` - :class:`~kicad_skill.domain.pcb.placer.Placer`: parts placed in the board text
    * :mod:`.floorplan` - :func:`~kicad_skill.domain.pcb.floorplan.plan_blocks`: one region per schematic block
"""

from __future__ import annotations

__all__: list[str] = []
