"""The board placement lint on hand-written boards: each rule fires on a breach and keeps quiet on a clean case.

Every board is a 50 x 40 mm rectangle; parts are written in KiCad 10's form, positions worked out
by hand from the file's rule (children relative to the part, angles absolute).
"""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

import pytest

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import GEOMETRY_RULES, ROLE_RULES, RULES, BoardLintLimits, Finding, lint_board

if TYPE_CHECKING:
    from collections.abc import Collection

OUTLINE = '\t(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))'
SMD_PADS = (
    '(pad "1" smd rect (at -1 0) (size 1 1.5) (layers "F.Cu") (net "A"))'
    '(pad "2" smd rect (at 1 0) (size 1 1.5) (layers "F.Cu") (net "B"))'
)
THT_PADS = (
    '(pad "1" thru_hole circle (at -1 0) (size 1.2 1.2) (drill 0.6) (layers "*.Cu") (net "A"))'
    '(pad "2" thru_hole circle (at 1 0) (size 1.2 1.2) (drill 0.6) (layers "*.Cu") (net "B"))'
)
HOLE = (
    '\t(footprint "MountingHole:MountingHole_3.2mm_M3" (layer "F.Cu") (at 5 5)'
    ' (property "Reference" "H1" (at 0 -4.2) (layer "F.Fab"))'
    ' (fp_circle (center 0 0) (end 3.45 0) (layer "F.CrtYd"))'
    ' (pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu" "*.Mask")))'
)
SEVERITY = {
    "courtyard-outside-board": "error",
    "courtyard-overlap": "error",
    "courtyard-drawing": "warning",
    "pad-edge-distance": "warning",
    "connector-edge": "info",
    "hole-keepout": "warning",
    "smd-both-sides": "info",
    "polarity-orientation": "info",
    "reference-over-pad": "warning",
    "reference-over-courtyard": "warning",
    "reference-nearer-other": "info",
    "reference-outside-board": "warning",
    "text-under-part": "warning",
    "airwire-crossings": "info",
}


def _part(
    ref: str,
    x: float,
    y: float,
    *,
    angle: float = 0.0,
    side: str = "F",
    fp_id: str = "Lib:R",
    attr: str = "smd",
    pads: str = SMD_PADS,
    text: tuple[float, float] = (0.0, -2.5),
    text_layer: str = "SilkS",
    courtyard: str = '(fp_rect (start -2 -1) (end 2 1) (layer "{side}.CrtYd"))',
) -> str:
    rot = f" {angle:g}" if angle else ""
    side_pads = pads.replace('"F.Cu"', f'"{side}.Cu"')
    return (
        f'\t(footprint "{fp_id}" (layer "{side}.Cu") (at {x} {y}{rot})'
        f' (property "Reference" "{ref}" (at {text[0]} {text[1]}{rot}) (layer "{side}.{text_layer}")'
        " (effects (font (size 1 1) (thickness 0.15))))"
        f" (attr {attr}) {courtyard.format(side=side)} {side_pads})"
    )


def _lint(
    *items: str, outline: str = OUTLINE, overhang: Collection[str] = (), limits: BoardLintLimits | None = None
) -> list[Finding]:
    text = "(kicad_pcb (version 20260206)\n" + "\n".join((outline, *items)) + "\n)\n"
    return lint_board(read_board(text), overhang=overhang, limits=limits)


def _rules(findings: list[Finding], rule: str) -> list[Finding]:
    return [f for f in findings if f.rule == rule]


def test_rules_are_listed_once_and_each_geometry_rule_has_a_severity() -> None:
    assert len(set(RULES)) == len(RULES) == len(GEOMETRY_RULES) + len(ROLE_RULES)
    assert set(GEOMETRY_RULES) == set(SEVERITY)


def test_a_board_breaking_every_rule_gets_each_rule_with_its_severity() -> None:
    findings = _lint(
        _part("R1", 49, 20),  # outside the outline
        _part("R2", 20, 30),
        _part("R3", 23, 30),  # overlaps R2
        _part("R4", 2.5, 10),  # pad 1.0 mm from the edge
        _part("J1", 25, 20, fp_id="Conn:J", attr="through_hole", pads=THT_PADS),  # far from every edge
        HOLE,
        _part("R5", 9, 5),  # within 4.5 mm of H1
        _part("R6", 35, 20, side="B"),  # SMD on the bottom too
        _part("D1", 35, 10, fp_id="Diode:D"),
        _part("D2", 40, 10, fp_id="Diode:D", angle=90),  # faces another way
        _part("R7", 12, 30, text=(0, 0)),  # its text over its own pads and body
        _part("R8", 25, 37, text=(0, 4)),  # its text past the bottom edge
        _part("R9", 12, 20, courtyard=CROSSING),  # its courtyard drawn as two crossing rectangles
        '\t(gr_text "+12V" (at 20 30) (layer "F.SilkS"))',  # a text under R2
    )
    assert {f.rule for f in findings} == set(GEOMETRY_RULES)
    assert all(f.severity == SEVERITY[f.rule] for f in findings)


def test_a_clean_board_has_no_findings() -> None:
    connector = _part("J1", 25, 2.5, fp_id="Conn:J", attr="through_hole", pads=THT_PADS, text=(0, 3))
    assert _lint(_part("R1", 25, 20), connector) == []


def test_an_overhang_name_the_board_lacks_is_refused() -> None:
    with pytest.raises(ValueError, match="R9"):
        _lint(_part("R1", 25, 20), overhang={"R9"})


# --- courtyard-outside-board -----------------------------------------------------------------


def test_courtyard_outside_board_fires_past_the_edge_and_spares_an_overhanging_part() -> None:
    (finding,) = _rules(_lint(_part("R1", 49, 20)), "courtyard-outside-board")
    assert "R1" in finding.message and finding.at == (49, 20)
    assert _rules(_lint(_part("R1", 48, 20)), "courtyard-outside-board") == []  # touching the edge is on the board
    assert _lint(_part("R1", 49, 20), overhang={"R1"}) == []


def test_courtyard_outside_board_fires_over_a_cut_out() -> None:
    cutout = '\t(gr_circle (center 26 20) (end 26.5 20) (layer "Edge.Cuts"))'
    assert _rules(_lint(_part("R1", 25, 20), cutout), "courtyard-outside-board") != []
    assert _rules(_lint(_part("R1", 20, 20), cutout), "courtyard-outside-board") == []


def test_a_cut_out_in_the_notch_between_two_courtyard_pieces_is_clean() -> None:
    # Body (-2..2, -1..1) and shaft (3..5, -1..0): the cut-out at x 2.2..2.8, y -0.8..-0.2 lies between them.
    pieces = '(fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) (fp_rect (start 3 -1) (end 5 0) (layer "F.CrtYd"))'
    cutout = '\t(gr_rect (start 27.2 19.2) (end 27.8 19.8) (layer "Edge.Cuts"))'
    assert _rules(_lint(_part("RV1", 25, 20, courtyard=pieces), cutout), "courtyard-outside-board") == []


def test_without_an_outline_one_finding_says_nothing_was_measured_against_it() -> None:
    findings = _lint(_part("R1", 2.5, 20, text=(0, 30)), outline="")
    (finding,) = _rules(findings, "courtyard-outside-board")
    assert finding.at is None and "no closed outline" in finding.message
    assert not {"pad-edge-distance", "reference-outside-board"} & {f.rule for f in findings}


# --- courtyard-overlap -----------------------------------------------------------------------


def test_courtyard_overlap_fires_on_shared_area_not_on_touching() -> None:
    (finding,) = _rules(_lint(_part("R1", 20, 20), _part("R2", 23, 20)), "courtyard-overlap")
    assert "R1" in finding.message and "R2" in finding.message
    assert _rules(_lint(_part("R1", 20, 20), _part("R2", 24, 20)), "courtyard-overlap") == []


def test_courtyards_on_opposite_sides_do_not_overlap() -> None:
    assert _rules(_lint(_part("R1", 20, 20), _part("R2", 23, 20, side="B")), "courtyard-overlap") == []


def test_a_part_in_the_notch_between_two_courtyard_pieces_does_not_overlap_them() -> None:
    # The shaft (3..5, -1..0) leaves 2..5 x 0..1 free under it: a 1 x 0.8 part fits there.
    pieces = '(fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) (fp_rect (start 3 -1) (end 5 0) (layer "F.CrtYd"))'
    small = '(fp_rect (start -0.5 0) (end 0.5 0.8) (layer "{side}.CrtYd"))'
    board = (_part("RV1", 20, 20, courtyard=pieces), _part("C1", 23.5, 20, courtyard=small, text=(0, 3)))
    assert _rules(_lint(*board), "courtyard-overlap") == []
    assert _rules(_lint(board[0], _part("C1", 23.5, 19.5, courtyard=small)), "courtyard-overlap") != []


def test_a_part_without_a_courtyard_overlaps_by_its_pads_copper() -> None:
    bare = _part("NT1", 22.4, 20, courtyard="", text=(0, 3))  # pad copper reaches x 20.9, inside R1's 18..22
    assert _rules(_lint(_part("R1", 20, 20), bare), "courtyard-overlap") != []
    assert _rules(_lint(_part("R1", 20, 20), bare.replace("(at 22.4 20)", "(at 23.6 20)")), "courtyard-overlap") == []


# --- courtyard-drawing ----------------------------------------------------------------------

# RV1's courtyard on the pwm boards, scaled down: two rectangles sharing a band, which KiCad joins by line order.
CROSSING = (
    '(fp_rect (start -2 -1) (end 1 1) (layer "{side}.CrtYd")) (fp_rect (start -1 0.5) (end 2 2) (layer "{side}.CrtYd"))'
)


def _lines(*corners: tuple[float, float]) -> str:
    return " ".join(
        f'(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "{{side}}.CrtYd"))' for a, b in pairwise(corners)
    )


def test_courtyard_drawing_fires_on_two_outlines_whose_lines_cross() -> None:
    (finding,) = _rules(_lint(_part("RV1", 20, 20, courtyard=CROSSING)), "courtyard-drawing")
    assert finding.items == ("RV1",)
    assert "F.CrtYd" in finding.message and "one closed outline" in finding.message


def test_courtyard_drawing_judges_each_courtyard_layer_on_its_own() -> None:
    # Edge-mount connectors draw the same outline on F.CrtYd and B.CrtYd: two layers, nothing crosses.
    both = '(fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) (fp_rect (start -2 -1) (end 2 1) (layer "B.CrtYd"))'
    shifted = both.replace('(start -2 -1) (end 2 1) (layer "B', '(start -1 0) (end 3 2) (layer "B')
    assert _rules(_lint(_part("J1", 20, 20, courtyard=both)), "courtyard-drawing") == []
    assert _rules(_lint(_part("J1", 20, 20, courtyard=shifted)), "courtyard-drawing") == []


def test_courtyard_drawing_keeps_quiet_on_pieces_that_only_touch_or_stand_apart() -> None:
    body = '(fp_rect (start -2 -1) (end 2 1) (layer "{side}.CrtYd"))'
    touching = body + ' (fp_rect (start 2 -1) (end 4 0) (layer "{side}.CrtYd"))'
    apart = body + ' (fp_rect (start 3 -1) (end 5 0) (layer "{side}.CrtYd"))'
    assert _rules(_lint(_part("RV1", 20, 20, courtyard=touching)), "courtyard-drawing") == []
    assert _rules(_lint(_part("RV1", 20, 20, courtyard=apart)), "courtyard-drawing") == []
    assert _rules(_lint(_part("R1", 20, 20)), "courtyard-drawing") == []


def test_courtyard_drawing_leaves_a_self_crossing_or_open_outline_to_kicads_drc() -> None:
    # kicad-cli DRC reports both as malformed_courtyard (measured on KiCad 10.0.8); a second report adds nothing.
    bowtie = _lines((-2, -1), (2, 1), (2, -1), (-2, 1), (-2, -1))
    open_box = _lines((-2, -1), (2, -1), (2, 1), (-2, 1))
    assert _rules(_lint(_part("R1", 20, 20, courtyard=bowtie)), "courtyard-drawing") == []
    assert _rules(_lint(_part("R1", 20, 20, courtyard=open_box)), "courtyard-drawing") == []


def test_a_part_without_a_courtyard_is_not_a_courtyard_drawing_finding() -> None:
    assert _rules(_lint(_part("NT1", 20, 20, courtyard="")), "courtyard-drawing") == []


# --- pad-edge-distance -----------------------------------------------------------------------


def test_pad_edge_distance_fires_on_copper_too_near_the_edge() -> None:
    (finding,) = _rules(_lint(_part("R1", 2.5, 20)), "pad-edge-distance")  # pad 1 copper x 1.0..2.0
    assert "R1 pad 1 is 1.00 mm" in finding.message and finding.at == (1.5, 20)
    assert _rules(_lint(_part("R1", 3.0, 20)), "pad-edge-distance") == []  # exactly 1.5 mm is allowed
    assert _rules(_lint(_part("R1", 2.9, 20)), "pad-edge-distance") != []


def test_pad_edge_distance_spares_connectors_holes_and_overhanging_parts() -> None:
    assert _rules(_lint(_part("J1", 2.5, 20)), "pad-edge-distance") == []
    assert _rules(_lint(_part("R1", 2.5, 20), overhang={"R1"}), "pad-edge-distance") == []


def test_pad_edge_distance_measures_to_a_cut_out_and_follows_the_limit() -> None:
    cutout = '\t(gr_rect (start 30 18) (end 32 22) (layer "Edge.Cuts"))'
    assert _rules(_lint(_part("R1", 27.5, 20), cutout), "pad-edge-distance") != []  # pad 2 ends 1.0 mm short
    loose = BoardLintLimits(pad_edge_distance=0.5)
    assert _rules(_lint(_part("R1", 27.5, 20), cutout, limits=loose), "pad-edge-distance") == []


# --- connector-edge --------------------------------------------------------------------------


def test_connector_edge_fires_on_a_connector_away_from_every_edge() -> None:
    (finding,) = _rules(_lint(_part("J1", 25, 20)), "connector-edge")
    assert "J1" in finding.message
    assert _rules(_lint(_part("J1", 5, 20)), "connector-edge") == []  # courtyard 3.0 mm in: at the limit
    assert _rules(_lint(_part("J1", 5.1, 20)), "connector-edge") != []


def test_connector_edge_ignores_jumpers_and_other_parts() -> None:
    assert _rules(_lint(_part("JP1", 25, 20), _part("R1", 25, 10)), "connector-edge") == []


# --- hole-keepout ----------------------------------------------------------------------------


def test_hole_keepout_fires_on_a_courtyard_near_a_mounting_hole() -> None:
    (finding,) = _rules(_lint(HOLE, _part("R1", 9, 5)), "hole-keepout")  # courtyard edge 2.0 mm from the centre
    assert "R1" in finding.message and "H1" in finding.message and finding.at == (5, 5)
    assert _rules(_lint(HOLE, _part("R1", 11.5, 5)), "hole-keepout") == []  # 4.5 mm: at the limit
    assert _rules(_lint(HOLE, _part("R1", 11.4, 5)), "hole-keepout") != []


def test_hole_keepout_counts_parts_on_the_bottom_too() -> None:
    assert _rules(_lint(HOLE, _part("R1", 9, 5, side="B")), "hole-keepout") != []


# --- smd-both-sides --------------------------------------------------------------------------


def test_smd_both_sides_fires_on_smd_parts_on_both_sides() -> None:
    (finding,) = _rules(_lint(_part("R1", 10, 20), _part("R2", 30, 20, side="B")), "smd-both-sides")
    assert "R2" in finding.message
    assert _rules(_lint(_part("R1", 10, 20), _part("R2", 30, 20)), "smd-both-sides") == []
    assert _rules(_lint(_part("R1", 10, 20, side="B"), _part("R2", 30, 20, side="B")), "smd-both-sides") == []


def test_smd_both_sides_fires_on_a_through_hole_part_on_the_bottom() -> None:
    tht = _part("R1", 25, 20, side="B", attr="through_hole", pads=THT_PADS)
    findings = _rules(_lint(tht), "smd-both-sides")
    assert [f.items for f in findings] == [("R1",)]
    assert "R1 is a through-hole part on the bottom" in findings[0].message
    assert _rules(_lint(tht.replace('(layer "B.Cu")', '(layer "F.Cu")', 1)), "smd-both-sides") == []


# --- polarity-orientation --------------------------------------------------------------------


def test_polarity_orientation_fires_on_diodes_of_one_footprint_facing_two_ways() -> None:
    parts = (_part("D1", 10, 10, fp_id="Diode:D"), _part("D2", 20, 10, fp_id="Diode:D"))
    turned = _part("D3", 30, 10, fp_id="Diode:D", angle=180)
    (finding,) = _rules(_lint(*parts, turned), "polarity-orientation")
    assert "turn D3 to 0 deg" in finding.message and finding.at == (30, 10)
    assert _rules(_lint(*parts), "polarity-orientation") == []


def test_polarity_orientation_groups_by_footprint_and_side() -> None:
    other = _part("D2", 20, 10, fp_id="Diode:D_Big", angle=90)
    bottom = _part("D3", 30, 10, fp_id="Diode:D", angle=90, side="B")
    assert _rules(_lint(_part("D1", 10, 10, fp_id="Diode:D"), other, bottom), "polarity-orientation") == []


def test_polarity_orientation_counts_polarised_capacitors_only() -> None:
    plain = (_part("C1", 10, 10, fp_id="C:C_0805"), _part("C2", 20, 10, fp_id="C:C_0805", angle=90))
    polar = (_part("C1", 10, 10, fp_id="C:CP_Elec_6.3x7.7"), _part("C2", 20, 10, fp_id="C:CP_Elec_6.3x7.7", angle=90))
    assert _rules(_lint(*plain), "polarity-orientation") == []
    assert _rules(_lint(*polar), "polarity-orientation") != []
    resistors = (_part("R1", 10, 10), _part("R2", 20, 10, angle=90))
    assert _rules(_lint(*resistors), "polarity-orientation") == []


# --- reference rules -------------------------------------------------------------------------


def test_reference_over_pad_fires_on_text_over_copper_on_its_side() -> None:
    (finding,) = _rules(_lint(_part("R1", 25, 20, text=(0, 0))), "reference-over-pad")
    assert "R1.1" in finding.message and "R1.2" in finding.message
    assert _rules(_lint(_part("R1", 25, 20)), "reference-over-pad") == []


def test_reference_over_pad_names_another_parts_pad_and_ignores_the_other_side() -> None:
    text_on_r2 = _part("R1", 25, 20, text=(0, 5))  # lands on R2's pads at y 25
    assert "R2.1" in _rules(_lint(text_on_r2, _part("R2", 25, 25, text=(0, 3))), "reference-over-pad")[0].message
    assert _rules(_lint(text_on_r2, _part("R2", 25, 25, side="B")), "reference-over-pad") == []


def test_a_bottom_reference_is_checked_against_bottom_copper() -> None:
    findings = _rules(_lint(_part("R1", 25, 20, side="B", text=(0, 0))), "reference-over-pad")
    assert [f.items for f in findings] == [("R1", "R1.1", "R1.2")]


def test_a_hidden_or_fab_reference_is_not_checked() -> None:
    hidden = _part("R1", 25, 20, text=(0, 0)).replace("(thickness 0.15)))", "(thickness 0.15)) (hide yes))")
    assert "(hide yes)" in hidden
    fab = _part("R1", 25, 20, text=(0, 0), text_layer="Fab")
    assert _lint(hidden) == [] and _lint(fab) == []


def test_reference_over_courtyard_fires_on_its_own_body_and_on_another_part() -> None:
    (own,) = _rules(_lint(_part("R1", 25, 20, text=(0, 0))), "reference-over-courtyard")
    assert "its own body" in own.message
    findings = _lint(_part("R1", 25, 20, text=(0, 5)), _part("R2", 25, 25.5, text=(0, 3)))
    (other,) = _rules(findings, "reference-over-courtyard")
    assert "the body or courtyard of R2" in other.message
    assert _rules(_lint(_part("R1", 25, 20)), "reference-over-courtyard") == []


def test_reference_nearer_other_names_the_part_the_label_reads_as() -> None:
    # R1's label stands 5 mm below R1, right above R2
    parts = (_part("R1", 25, 12, text=(0, 5)), _part("R2", 25, 20))
    (found,) = _rules(_lint(*parts), "reference-nearer-other")
    assert found.items == ("R1", "R2")
    assert _rules(_lint(_part("R1", 25, 12), _part("R2", 25, 20)), "reference-nearer-other") == []


def test_reference_over_courtyard_ignores_a_courtyard_on_the_other_side() -> None:
    findings = _lint(_part("R1", 25, 20, text=(0, 5)), _part("R2", 25, 25.5, side="B", text=(0, 3)))
    assert _rules(findings, "reference-over-courtyard") == []


def test_reference_outside_board_fires_on_text_past_the_edge() -> None:
    (finding,) = _rules(_lint(_part("R1", 25, 37, text=(0, 4))), "reference-outside-board")
    assert finding.at == (25, 41)
    assert _rules(_lint(_part("R1", 25, 37, text=(0, 2))), "reference-outside-board") == []
