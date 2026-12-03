"""Checks on a design, without file access: netlist equivalence and KiCad's ERC and DRC reports.

Contents:
    * :mod:`.connectivity` - whether two netlists join the same pins, net names ignored
    * :mod:`.report` - kicad-cli's ERC and DRC JSON reports as typed results
    * :mod:`.courtyard` - which parts' courtyards collide, named from a DRC report

The public API, with kicad-cli wired in, is :mod:`kicad_skill.check`.
"""

from __future__ import annotations

__all__: list[str] = []
