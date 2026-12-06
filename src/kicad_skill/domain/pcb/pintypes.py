"""Write supply pins' electrical types onto a board's pads, the way KiCad's update from the schematic does.

KiCad writes each pad's schematic pin type as ``(pintype "power_in")`` when a board is updated from its
schematic; a board built another way (from a netlist through a script) carries none. A tool reading the
board alone then has to guess supply pins from net names, and KiCadRoutingTools' placer prices a decap
limit only for pins it finds by type, never for net-name guesses. The roles already know each supply pin's
type from the netlist, so this hands that knowledge on in the form KiCad itself uses.

A pad that already carries a ``pintype`` keeps it: the board's own type wins over the netlist's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import reference
from kicad_skill.domain.sexpr import quoted, spans

if TYPE_CHECKING:
    from collections.abc import Iterable

    from kicad_skill.domain.pcb.roles import SupplyPin

__all__ = ["with_pin_types"]


def with_pin_types(text: str, pins: Iterable[SupplyPin]) -> str:
    """``text`` with each supply pin's type written onto its pad, where the pad carries none.

    Args:
        text: the board's ``.kicad_pcb`` text.
        pins: the supply pins to type, by reference and pad number.

    Returns:
        The board text; unchanged where no named pad lacks a type.

    Example:
        >>> board = '(kicad_pcb (footprint "L:U" (property "Reference" "U1") (pad "8" smd rect)))'
        >>> from kicad_skill.domain.pcb.roles import PinTypeSource, SupplyKind, SupplyPin
        >>> pin = SupplyPin("U1", "8", "+5V", SupplyKind.INPUT, PinTypeSource.NETLIST)
        >>> with_pin_types(board, [pin])
        '(kicad_pcb (footprint "L:U" (property "Reference" "U1") (pad "8" smd rect (pintype "power_in"))))'
    """
    wanted = {(pin.reference, pin.pad): pin.kind.value for pin in pins}
    inserts: list[tuple[int, str]] = []
    for footprint in spans(text).items:
        if footprint.head != "footprint":
            continue
        ref = reference(footprint)
        for pad in footprint.items:
            if pad.head != "pad" or any(i.head == "pintype" for i in pad.items):
                continue
            number = next((i.text for i in pad.items[1:2] if not i.is_list), "")
            kind = wanted.get((ref, number))
            if kind is not None:
                inserts.append((pad.end - 1, f" (pintype {quoted(kind)})"))
    for at, item in sorted(inserts, reverse=True):
        text = text[:at] + item + text[at:]
    return text
