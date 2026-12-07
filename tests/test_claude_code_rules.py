"""The placement rules page the LLM repair step hands its agent: found in a checkout as in an installed wheel."""

from __future__ import annotations

from pathlib import Path

from kicad_skill.adapters.claude_code.rules import placement_rules

SKILL_PAGE = Path(__file__).resolve().parents[1] / "skills" / "kicad-skill" / "references" / "pcb-placement.md"


def test_the_rules_page_in_a_checkout_is_the_skills_page() -> None:
    assert placement_rules() == SKILL_PAGE.read_text(encoding="utf-8")
