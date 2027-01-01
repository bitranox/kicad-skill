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
    * :mod:`.ground_lattice` - :func:`~kicad_skill.domain.pcb.ground_lattice.lattice_points`: a lattice of ground vias
    * :mod:`.edge_gaps` - which gap of a row of vias along the outline grew the most between two boards
    * :mod:`.ground_vias` - which ground vias go, the smallest one allowed, and which new ones the fill holds
    * :mod:`.screw_rings` - :func:`~kicad_skill.domain.pcb.screw_rings.ring_items`: ground vias round the screw holes
    * :mod:`.track_ways` - how far signal tracks run from the next ground via, and one more via for the far points
    * :mod:`.owned_groups` - what a command drew in KiCad groups of its own, cleared and put there anew
    * :mod:`.plug_families` - the types of connectors and switches, and the room each needs beside itself
    * :mod:`.plug_room` - that room round a part as it lies, and the pairs of parts that lack it
    * :mod:`.row_problem` - a board as the numbers the engine takes that puts parts into rows
    * :mod:`.alignment` - how calm a placement looks: its lines, and what stands out of them
    * :mod:`.empty_rectangle` - the largest rectangle of a board that no part lies in
    * :mod:`.row_judge` - the gates a placement put into rows must pass against its start, and the rank
    * :mod:`.redraw_keep` - which tracks and vias stay when a board's tracks are drawn anew, and why
    * :mod:`.redraw_problem` - a board as a drawing problem for the track engine, and its answer as tracks and vias
    * :mod:`.unrouted` - a placed board without its routing, and what was taken off it by net
"""

from __future__ import annotations

__all__: list[str] = []
