"""BOM rows group identical parts and list references in natural order."""

from __future__ import annotations

from kicad_skill.fab import BomRow, bom_csv, bom_rows, natural_key
from kicad_skill.schematic import Part

FP_R = "Resistor_SMD:R_0805_2012Metric"
FP_C = "Capacitor_SMD:C_0805_2012Metric"


def _part(ref: str, value: str, footprint: str) -> Part:
    return Part(ref=ref, value=value, footprint=footprint, lib_id="Device:X", pins={})


def test_identical_value_and_footprint_share_one_row_with_r2_before_r10() -> None:
    rows = bom_rows([_part("R10", "10k", FP_R), _part("R2", "10k", FP_R), _part("C1", "100n", FP_C)])
    assert rows == [BomRow(("C1",), "100n", FP_C), BomRow(("R2", "R10"), "10k", FP_R)]
    assert rows[1].qty == 2


def test_same_value_on_another_footprint_is_its_own_row() -> None:
    rows = bom_rows([_part("R1", "10k", FP_R), _part("R2", "10k", "Resistor_THT:R_Axial")])
    assert [r.refs for r in rows] == [("R1",), ("R2",)]


def test_mounting_holes_are_not_parts_to_buy() -> None:
    rows = bom_rows([_part("H1", "MountingHole", "MountingHole:MountingHole_3.2mm_M3"), _part("R1", "1k", FP_R)])
    assert [r.refs for r in rows] == [("R1",)]


def test_rows_sort_by_reference_prefix_then_number() -> None:
    parts = [_part("U2", "ATtiny45", "x"), _part("D1", "SS14", "y"), _part("J10", "T", "z"), _part("J2", "T", "w")]
    assert [r.refs[0] for r in bom_rows(parts)] == ["D1", "J2", "J10", "U2"]


def test_the_csv_quotes_a_value_holding_a_comma_and_ends_lines_in_crlf() -> None:
    text = bom_csv([BomRow(("C1", "C2"), "10u,25V", FP_C)])
    assert text == f'Qty,References,Value,Footprint\r\n2,C1 C2,"10u,25V",{FP_C}\r\n'


def test_natural_order_reads_digit_runs_as_numbers_wherever_they_are() -> None:
    refs = ["U2B", "U10A", "U2A", "R1", "R", "C10", "C9"]
    assert sorted(refs, key=natural_key) == ["C9", "C10", "R", "R1", "U2A", "U2B", "U10A"]
