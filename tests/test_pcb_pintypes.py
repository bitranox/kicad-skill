"""Supply pins' types written onto a board's pads, as KiCad's update from the schematic writes them."""

from __future__ import annotations

from role_fixtures import board, cap, ic, pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.pintypes import with_pin_types
from kicad_skill.domain.pcb.roles import PinTypeSource, SupplyKind, SupplyPin


def _types(text: str) -> dict[str, str]:
    return {f"{fp.reference}.{p.number}": p.pintype for fp in read_board(text).footprints for p in fp.pads}


def _pin(ref: str, number: str, kind: SupplyKind = SupplyKind.INPUT) -> SupplyPin:
    return SupplyPin(ref, number, "+5V", kind, PinTypeSource.NETLIST)


def test_each_named_supply_pin_gets_its_type_and_no_other_pad_changes() -> None:
    text = board(ic("U1", 20, 20, typed=False), ic("U2", 40, 20, typed=False), cap("C1", 15, 20, "100n"))
    typed = with_pin_types(text, [_pin("U1", "8"), _pin("U2", "4", SupplyKind.OUTPUT)])
    before, after = _types(text), _types(typed)
    assert (after["U1.8"], after["U2.4"]) == ("power_in", "power_out")
    assert {k: v for k, v in after.items() if k not in ("U1.8", "U2.4")} == {
        k: v for k, v in before.items() if k not in ("U1.8", "U2.4")
    }


def test_a_pad_that_carries_a_type_keeps_it() -> None:
    text = board(part("U1", 20, 20, pad("8", -1.5, 0, "+5V", "power_out")))
    assert with_pin_types(text, [_pin("U1", "8")]) == text


def test_a_pin_of_a_part_the_board_lacks_changes_nothing() -> None:
    text = board(ic("U1", 20, 20, typed=False))
    assert with_pin_types(text, [_pin("U9", "8"), _pin("U1", "99")]) == text


def test_the_typed_board_still_reads_with_every_part_where_it_was() -> None:
    text = board(ic("U1", 20, 20, typed=False), cap("C1", 15, 20, "100n"))
    before, after = read_board(text), read_board(with_pin_types(text, [_pin("U1", "8")]))
    assert [(fp.reference, fp.position) for fp in after.footprints] == [
        (fp.reference, fp.position) for fp in before.footprints
    ]
