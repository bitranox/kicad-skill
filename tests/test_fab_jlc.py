"""JLC's BOM and CPL list the fitted parts only, and name every part a person must look at."""

from __future__ import annotations

import pytest

from kicad_skill.fab import JlcBomLine, JlcInputError, JlcPlacement, jlc_assembly, jlc_bom_csv, jlc_cpl_csv

HEADER = '"Ref","Value","Footprint","LCSC","DNP","ExcludeFromBom"\n'


def _bom(*rows: str) -> str:
    return HEADER + "".join(f"{row}\n" for row in rows)


def _pos(*rows: str) -> str:
    return "Ref,Val,Package,PosX,PosY,Rot,Side\n" + "".join(f"{row}\n" for row in rows)


BOM = _bom(
    '"R10","10k","Resistor_SMD:R_0603","C25804","",""',
    '"R2","10k","Resistor_SMD:R_0603","C25804","",""',
    '"C1","100n","Capacitor_SMD:C_0603","","",""',
    '"C2","1u","Capacitor_SMD:C_0603","C15849","Nicht bestuecken",""',
    '"C3","1u","Capacitor_SMD:C_0603","C15849","","Excluded from BOM"',
    '"H1","MountingHole","MountingHole:MountingHole_3.2mm","","",""',
)
POS = _pos(
    '"R2","10k","R_0603",10.000000,-5.000000,90.000000,top',
    '"R10","10k","R_0603",12.000000,-5.000000,0.000000,bottom',
    '"C1","100n","C_0603",3.000000,-4.000000,180.000000,top',
    '"C2","1u","C_0603",4.000000,-4.000000,0.000000,top',
    '"FID1","Fiducial","Fiducial",1.000000,-1.000000,0.000000,top',
)


def test_bom_lines_group_by_value_footprint_and_lcsc_in_natural_order() -> None:
    assembly = jlc_assembly(BOM, POS)
    assert assembly.bom == (
        JlcBomLine(comment="100n", designators=("C1",), footprint="C_0603", lcsc=""),
        JlcBomLine(comment="MountingHole", designators=("H1",), footprint="MountingHole_3.2mm", lcsc=""),
        JlcBomLine(comment="10k", designators=("R2", "R10"), footprint="R_0603", lcsc="C25804"),
    )
    assert assembly.parts == 4


def test_dnp_and_excluded_parts_are_left_out_whatever_language_the_flag_is_in() -> None:
    assembly = jlc_assembly(BOM, POS)
    fitted = {ref for line in assembly.bom for ref in line.designators}
    assert fitted == {"C1", "H1", "R2", "R10"}
    assert "C2" in assembly.not_assembled


def test_the_cpl_carries_kicad_positions_in_mm_with_jlc_layer_names() -> None:
    placements = jlc_assembly(BOM, POS).placements
    assert [p.designator for p in placements] == ["C1", "R2", "R10"]
    assert placements[2] == JlcPlacement(
        designator="R10", mid_x="12.000000mm", mid_y="-5.000000mm", layer="Bottom", rotation="0.000000"
    )


def test_parts_to_check_by_hand_are_named() -> None:
    assembly = jlc_assembly(BOM, POS)
    assert assembly.no_lcsc == ("C1", "H1")
    assert assembly.missing_position == ("H1",)
    assert assembly.not_assembled == ("C2", "FID1")


def test_a_reference_listed_twice_is_fitted_once() -> None:
    bom = _bom('"U1","LM358","Package_SO:SOIC-8","C7950","",""', '"U1","LM358","Package_SO:SOIC-8","C7950","",""')
    assembly = jlc_assembly(bom, _pos('"U1","LM358","SOIC-8",1,2,0,top'))
    assert assembly.bom[0].designators == ("U1",)
    assert len(assembly.placements) == 1


def test_the_written_files_have_jlc_headers_and_quote_designator_lists() -> None:
    assembly = jlc_assembly(BOM, POS)
    bom_lines = jlc_bom_csv(assembly).splitlines()
    assert bom_lines[0] == "Comment,Designator,Footprint,LCSC Part #,Quantity"
    assert bom_lines[-1] == '10k,"R2,R10",R_0603,C25804,2'
    assert jlc_cpl_csv(assembly).splitlines()[:2] == [
        "Designator,Mid X,Mid Y,Layer,Rotation",
        "C1,3.000000mm,-4.000000mm,Top,180.000000",
    ]
    assert jlc_bom_csv(assembly).endswith("\r\n")


def test_a_byte_order_mark_before_the_header_is_ignored() -> None:
    assembly = jlc_assembly(chr(0xFEFF) + BOM, POS)
    assert assembly.parts == 4


@pytest.mark.parametrize(
    ("bom", "pos", "named"),
    [
        ('"Ref","Value","Footprint"\n"R1","1k","R:R"\n', POS, "LCSC, DNP, ExcludeFromBom"),
        (BOM, "Ref,Val,PosX,PosY\n", "Rot, Side"),
        ("", POS, "Ref, Value"),
    ],
)
def test_a_missing_column_is_refused_by_name(bom: str, pos: str, named: str) -> None:
    with pytest.raises(JlcInputError, match=named):
        jlc_assembly(bom, pos)
