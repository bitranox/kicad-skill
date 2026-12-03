"""The board house's limits and the KiCad custom rules written from them."""

from __future__ import annotations

import dataclasses

from kicad_skill.domain.sexpr import head, loads
from kicad_skill.fab import JLCPCB, PRESETS, FabRules, dru_text


def test_the_rules_file_is_one_version_line_and_four_rules_kicad_can_read() -> None:
    tree = loads(f"(rules {dru_text(JLCPCB)})")
    assert isinstance(tree, list)
    assert [head(node) for node in tree[1:]] == ["version", "rule", "rule", "rule", "rule"]


def test_every_kind_of_hole_gets_the_limit_of_its_rules() -> None:
    rules = dataclasses.replace(JLCPCB, name="Test", pth_annular_min=0.41, via_annular_min=0.12, npth_min=0.77)
    text = dru_text(rules)
    assert '(rule "Test: PTH pad annular ring"' in text
    assert "(constraint annular_width (min 0.41mm))" in text
    assert text.count("(constraint annular_width (min 0.12mm))") == 2  # small plated holes and vias
    assert "(constraint hole_size (min 0.77mm))" in text
    assert f"A.Hole_Size_X <= {rules.small_hole_max}mm" in text


def test_jlcpcb_keeps_a_margin_above_its_published_floor() -> None:
    assert (JLCPCB.track_min, JLCPCB.clearance_min, JLCPCB.via_drill_min) == (0.15, 0.15, 0.3)
    assert JLCPCB.via_diameter_min == JLCPCB.via_drill_min + 2 * JLCPCB.via_annular_min


def test_presets_name_jlcpcb_and_cannot_be_changed_by_a_caller() -> None:
    assert PRESETS["jlcpcb"] is JLCPCB
    assert isinstance(PRESETS["jlcpcb"], FabRules)
    assert not hasattr(PRESETS, "__setitem__")
