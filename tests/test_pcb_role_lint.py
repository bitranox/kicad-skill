"""The role rules of the board lint: each fires on a breach and keeps quiet on a clean case.

Layout arithmetic for the decoupling tests: the IC ``U1`` sits at (20, 20) with its supply pin 8's
1 x 1 mm pad centred at (18.5, 20), so that pad's left edge is at x = 18. A ``flip``-ped capacitor at
(x, 20) has its supply pad's right edge at x + 1.5, so its gap to the pin is 16.5 - x; an unflipped
one has its supply pad on the far side, its gap 18.5 - x, and its ground pad faces the pin.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from role_fixtures import board, cap, ic, pad, part, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import RULES, Finding, lint_board
from kicad_skill.domain.pcb.role_lint import ROLE_RULES
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles

if TYPE_CHECKING:
    from collections.abc import Collection

SEVERITY = {
    "decoupling-distance": ("warning", "error"),
    "decoupling-missing": ("error",),
    "decoupling-orientation": ("info",),
    "decoupling-order": ("warning",),
    "thermal-distance": ("warning",),
    "thermal-vias": ("info",),
    "group-intrusion": ("warning",),
    "group-spread": ("warning",),
    "power-entry-order": ("warning",),
}
ELECTROLYTIC = "Capacitor_SMD:CP_Elec_6.3x7.7"
PIN_HEADER = "Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm_Vertical"


def lint(*items: str, given: GivenRoles | None = None, with_roles: bool = True) -> list[Finding]:
    geometry = read_board(board(*items))
    roles = derive_roles(geometry, given=given) if with_roles else None
    return lint_board(geometry, roles=roles)


def rules(findings: list[Finding], rule: str) -> list[Finding]:
    return [f for f in findings if f.rule == rule]


def blocks(**members: Collection[str]) -> GivenRoles:
    return GivenRoles(blocks={ref: name for name, refs in members.items() for ref in refs})


def test_role_rules_are_part_of_the_rules_each_with_a_severity() -> None:
    assert set(ROLE_RULES) == set(SEVERITY)
    assert RULES[-len(ROLE_RULES) :] == ROLE_RULES


def test_without_roles_no_role_rule_runs() -> None:
    assert lint(ic("U1", 20, 20), with_roles=False) == []


def test_a_board_breaking_every_role_rule_gets_each_with_its_severity() -> None:
    given = GivenRoles(
        heat_sources=frozenset({"Q1"}),
        blocks={"R1": "a", "R2": "a", "R3": "b"},
        power_entry=("J1", "F1", "D1"),
    )
    findings = lint(
        ic("U1", 20, 20),
        cap("C1", 7.5, 20, "100n"),  # 11 mm out: U1 has no decoupling
        ic("U2", 20, 34),
        cap("C2", 11.5, 34, "100n"),  # 7 mm from U2.8, its ground pad facing the pin
        cap("C3", 15.5, 34, "10u", flip=True),  # the bulk nearer U2.8 than the 100n
        part("Q1", 40, 10, pad("2", 0, 0, "TAB", w=3, h=3)),  # hot, no thermal via
        part("C9", 44, 10, fp_id=ELECTROLYTIC),  # 0 mm from Q1
        part("R1", 2, 2),
        part("R2", 40, 2),  # block a spread along the top edge
        part("R3", 16, 2),  # block b inside a's hull
        part("J1", 2, 27),
        part("F1", 10, 27),
        part("D1", 5, 30),  # nearer J1 than F1 is
        given=given,
    )
    role = [f for f in findings if f.rule in ROLE_RULES]
    assert {f.rule for f in role} == set(ROLE_RULES)
    assert all(f.severity in SEVERITY[f.rule] for f in role)


# --- decoupling-distance ---------------------------------------------------------------------


def test_decoupling_distance_is_clean_near_warns_past_5_mm_and_errs_past_8_mm() -> None:
    assert rules(lint(ic("U1", 20, 20), cap("C1", 14.5, 20, "100n", flip=True)), "decoupling-distance") == []
    (warn,) = rules(lint(ic("U1", 20, 20), cap("C1", 10.5, 20, "100n", flip=True)), "decoupling-distance")
    assert warn.severity == "warning" and "6.00 mm" in warn.message and warn.items[:2] == ("C1", "U1.8")
    (err,) = rules(lint(ic("U1", 20, 20), cap("C1", 7.5, 20, "100n", flip=True)), "decoupling-distance")
    assert err.severity == "error" and "9.00 mm" in err.message


def test_decoupling_distance_leaves_a_capacitor_past_10_mm_to_decoupling_missing() -> None:
    findings = lint(ic("U1", 20, 20), cap("C1", 5.5, 20, "100n", flip=True))
    assert rules(findings, "decoupling-distance") == []
    assert len(rules(findings, "decoupling-missing")) == 1


def test_a_bulk_capacitor_warns_only_past_25_mm() -> None:
    # supply pad to pin, edge to edge: 23 mm, then 26 mm (rule 13: within about one inch of the pin)
    assert rules(lint(ic("U1", 40, 20), cap("C1", 13.5, 20, "10u", flip=True)), "decoupling-distance") == []
    (warn,) = rules(lint(ic("U1", 40, 20), cap("C1", 10.5, 20, "10u", flip=True)), "decoupling-distance")
    assert warn.severity == "warning" and "bulk" in warn.message and "26.00 mm" in warn.message


# --- decoupling-missing ----------------------------------------------------------------------


def test_decoupling_missing_fires_on_a_supply_pin_with_no_small_capacitor_within_10_mm() -> None:
    (alone,) = rules(lint(ic("U1", 20, 20)), "decoupling-missing")
    assert alone.severity == "error" and alone.items == ("U1", "U1.8") and "nearest" not in alone.message
    (far,) = rules(lint(ic("U1", 20, 20), cap("C1", 4.5, 20, "100n", flip=True)), "decoupling-missing")
    assert "the nearest, C1, is 12.00 mm away" in far.message
    assert rules(lint(ic("U1", 20, 20), cap("C1", 14.5, 20, "100n", flip=True)), "decoupling-missing") == []
    assert len(rules(lint(ic("U1", 20, 20), cap("C1", 14.5, 20, "10u", flip=True)), "decoupling-missing")) == 1


def test_a_capacitor_9_mm_out_still_counts_against_decoupling_missing() -> None:
    findings = lint(ic("U1", 20, 20), cap("C1", 7.5, 20, "100n", flip=True))
    assert rules(findings, "decoupling-missing") == []
    assert [f.severity for f in rules(findings, "decoupling-distance")] == ["error"]


def test_a_capacitor_on_another_supply_net_does_not_decouple_the_pin() -> None:
    other = (ic("U1", 20, 20), ic("U2", 40, 34, supply="+3V3"), cap("C1", 14.5, 20, "100n", supply="+3V3", flip=True))
    assert ("U1", "U1.8") in [f.items for f in rules(lint(*other), "decoupling-missing")]


# --- decoupling-orientation ------------------------------------------------------------------


def test_decoupling_orientation_fires_when_the_ground_pad_faces_the_pin() -> None:
    (info,) = rules(lint(ic("U1", 20, 20), cap("C1", 15.5, 20, "100n")), "decoupling-orientation")
    assert info.items[:2] == ("C1", "U1.8")
    assert rules(lint(ic("U1", 20, 20), cap("C1", 13.5, 20, "100n", flip=True)), "decoupling-orientation") == []


# --- decoupling-order ------------------------------------------------------------------------


def test_decoupling_order_fires_when_a_bigger_capacitor_sits_nearer_the_pin() -> None:
    wrong = lint(ic("U1", 20, 20), cap("C1", 12.5, 20, "100n", flip=True), cap("C2", 15.5, 20, "10u", flip=True))
    (finding,) = rules(wrong, "decoupling-order")
    assert finding.items == ("U1.8", "C2", "C1")
    right = lint(ic("U1", 20, 20), cap("C1", 15.5, 20, "100n", flip=True), cap("C2", 12.5, 20, "10u", flip=True))
    assert rules(right, "decoupling-order") == []


# --- thermal-distance and thermal-vias -------------------------------------------------------


def test_thermal_distance_fires_on_an_electrolytic_or_precision_part_near_a_hot_part() -> None:
    given = GivenRoles(heat_sources=frozenset({"U1"}), precision_analog=frozenset({"R4"}))
    near = lint(part("U1", 10, 10), part("C3", 16, 10, fp_id=ELECTROLYTIC), part("R4", 10, 16), given=given)
    assert sorted(f.items[0] for f in rules(near, "thermal-distance")) == ["C3", "R4"]
    far = lint(part("U1", 10, 10), part("C3", 30, 10, fp_id=ELECTROLYTIC), part("R4", 10, 30), given=given)
    assert rules(far, "thermal-distance") == []


def test_a_ceramic_capacitor_near_a_hot_part_is_not_a_thermal_finding() -> None:
    given = GivenRoles(heat_sources=frozenset({"U1"}))
    assert rules(lint(part("U1", 10, 10), part("C3", 16, 10), given=given), "thermal-distance") == []


def test_thermal_vias_fires_on_a_hot_part_with_no_via_of_its_tab_net_at_the_tab() -> None:
    given = GivenRoles(heat_sources=frozenset({"U1"}))
    hot = part("U1", 10, 10, pad("1", -3, 0, "IN"), pad("3", 0, 0, "TAB", w=3, h=3))
    (info,) = rules(lint(hot, given=given), "thermal-vias")
    assert info.items == ("U1", "U1.3")
    assert rules(lint(hot, via(10, 10, "TAB"), given=given), "thermal-vias") == []
    assert rules(lint(hot, via(12.3, 10, "TAB"), given=given), "thermal-vias") == []  # 0.8 mm off the pad
    assert len(rules(lint(hot, via(13, 10, "TAB"), given=given), "thermal-vias")) == 1  # 1.5 mm off
    assert len(rules(lint(hot, via(10, 10, "OTHER"), given=given), "thermal-vias")) == 1


def test_a_drilled_tab_is_not_its_own_thermal_via_but_another_parts_drilled_pad_counts() -> None:
    given = GivenRoles(heat_sources=frozenset({"U1"}))
    tab = '(pad "3" thru_hole rect (at 0 0) (size 3 3) (drill 1.2) (layers "*.Cu") (net "TAB"))'
    hot = part("U1", 10, 10, pad("1", -3, 0, "IN"), tab)
    assert len(rules(lint(hot, given=given), "thermal-vias")) == 1
    stitch = '(pad "1" thru_hole circle (at 0 0) (size 0.8 0.8) (drill 0.4) (layers "*.Cu") (net "TAB"))'
    assert rules(lint(hot, part("TP1", 12, 10, stitch), given=given), "thermal-vias") == []


# --- group-intrusion and group-spread --------------------------------------------------------


def test_group_intrusion_fires_on_a_part_inside_another_blocks_area() -> None:
    square = (part("R1", 10, 10), part("R2", 20, 10), part("R3", 10, 20), part("R4", 20, 20))
    given = blocks(a=["R1", "R2", "R3", "R4"], b=["R5"])
    (finding,) = rules(lint(*square, part("R5", 15, 15), given=given), "group-intrusion")
    assert finding.items == ("R5", "R1", "R2", "R3", "R4")
    assert "'a'" in finding.message and "'b'" in finding.message
    assert rules(lint(*square, part("R5", 40, 15), given=given), "group-intrusion") == []


def test_group_intrusion_leaves_every_connector_out_of_its_blocks_area() -> None:
    pair = (part("R1", 10, 10), part("R2", 14, 10), part("J1", 45, 35, fp_id="TerminalBlock:TB_1x02"))
    given = blocks(a=["R1", "R2", "J1"], b=["R5"])
    assert rules(lint(*pair, part("R5", 30, 22), given=given), "group-intrusion") == []
    inboard = GivenRoles(blocks=dict(given.blocks), inboard_connectors=frozenset({"J1"}))
    assert rules(lint(*pair, part("R5", 30, 22), given=inboard), "group-intrusion") == []
    header = (part("R1", 10, 10), part("R2", 14, 10), part("J5", 45, 35, fp_id=PIN_HEADER))
    assert (
        rules(lint(*header, part("R5", 30, 22), given=blocks(a=["R1", "R2", "J5"], b=["R5"])), "group-intrusion") == []
    )


def test_group_intrusion_lets_a_part_sharing_a_signal_net_sit_at_the_other_blocks_border() -> None:
    square = (part("R1", 10, 10), part("R2", 20, 10), part("R3", 10, 20), part("R4", 20, 20, pad("1", 0, 0, "PWM")))
    given = blocks(a=["R1", "R2", "R3", "R4"], b=["U9", "C9"])
    bordering = ic("U9", 15, 15).replace('(net "SIG")', '(net "PWM")')
    assert rules(lint(*square, bordering, cap("C9", 13, 13, "100n"), given=given), "group-intrusion") == []
    grounded = ic("U9", 15, 15)
    found = rules(lint(*square, grounded, cap("C9", 13, 13, "100n"), given=given), "group-intrusion")
    assert sorted(f.items[0] for f in found) == ["C9", "U9"]


def test_group_intrusion_ignores_parts_in_no_block() -> None:
    square = (part("R1", 10, 10), part("R2", 20, 10), part("R3", 10, 20), part("R4", 20, 20))
    assert rules(lint(*square, part("H1", 15, 15), given=blocks(a=["R1", "R2", "R3", "R4"])), "group-intrusion") == []


def test_group_spread_fires_on_a_block_spread_far_past_its_parts_area() -> None:
    (finding,) = rules(lint(part("R1", 5, 5), part("R2", 44, 34), given=blocks(a=["R1", "R2"])), "group-spread")
    assert finding.items == ("R1", "R2") and "'a'" in finding.message
    assert rules(lint(part("R1", 10, 10), part("R2", 15, 10), given=blocks(a=["R1", "R2"])), "group-spread") == []


def test_group_spread_skips_a_block_of_one_part() -> None:
    assert rules(lint(part("R1", 5, 5), given=blocks(a=["R1"])), "group-spread") == []


# --- power-entry-order -----------------------------------------------------------------------


def test_power_entry_order_fires_on_a_part_nearer_the_connector_than_the_one_before_it() -> None:
    given = GivenRoles(power_entry=("J1", "F1", "D1", "U1"))
    wrong = lint(part("J1", 2, 20), part("F1", 12, 20), part("D1", 6, 26), part("U1", 25, 20), given=given)
    (finding,) = rules(wrong, "power-entry-order")
    assert finding.items == ("D1", "F1", "J1")
    right = lint(part("J1", 2, 20), part("F1", 8, 20), part("D1", 14, 20), part("U1", 25, 20), given=given)
    assert rules(right, "power-entry-order") == []


# --- connector-edge and overhang through the roles -------------------------------------------


def test_connector_edge_spares_a_pin_header_unless_the_roles_put_it_at_an_edge() -> None:
    header = part("J5", 25, 20, fp_id=PIN_HEADER)
    assert rules(lint(header, with_roles=False), "connector-edge") == []
    assert rules(lint(header), "connector-edge") == []
    (finding,) = rules(lint(header, given=GivenRoles(edge_connectors=frozenset({"J5"}))), "connector-edge")
    assert finding.items == ("J5",)


def test_a_terminal_block_inboard_by_the_roles_is_not_a_connector_edge_finding() -> None:
    block = part("J1", 25, 20, fp_id="TerminalBlock:TB_1x02")
    assert len(rules(lint(block), "connector-edge")) == 1
    assert rules(lint(block, given=GivenRoles(inboard_connectors=frozenset({"J1"}))), "connector-edge") == []


def test_the_roles_overhang_exempts_a_part_from_the_edge_rules() -> None:
    assert rules(lint(part("R1", 49, 20)), "courtyard-outside-board") != []
    assert lint(part("R1", 49, 20), given=GivenRoles(overhang=frozenset({"R1"}))) == []
