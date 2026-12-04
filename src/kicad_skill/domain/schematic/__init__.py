"""Schematic sheets drawn by code and checked against the board netlist, without file access.

Contents:
    * :mod:`.geometry` - the 1.27 mm connection grid and symbol transforms
    * :mod:`.netlist` - parts and nets of a KiCad netlist
    * :mod:`.symbols` - library symbols: pins, body outline, field positions
    * :mod:`.connectivity` - which pins a drawing connects, checked against the netlist
    * :mod:`.sheet` - placing parts, running wires, rendering the ``.kicad_sch`` text
    * :mod:`.placement` - rule-based placement: chains, rails, shunts, decoupling, pulls, edge labels
    * :mod:`.placement_shapes` - outlines, pin sides, text extents and orientation choice for placement
    * :mod:`.placement_nets` - which pin of a part leads where, for placement

The public API, with file access wired in, is :mod:`kicad_skill.schematic`.
"""

from __future__ import annotations

__all__: list[str] = []
