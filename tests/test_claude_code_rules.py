"""The rules pages the LLM steps hand their agents: found in a checkout as in an installed wheel."""

from __future__ import annotations

from pathlib import Path

import pytest

from kicad_skill.adapters.claude_code.rules import (
    RulesPageMissingError,
    placement_rules,
    rules_page,
    schematic_rules,
)

REFERENCES = Path(__file__).resolve().parents[1] / "skills" / "kicad-skill" / "references"
SKILL_PAGE = REFERENCES / "pcb-placement.md"


def test_the_rules_page_in_a_checkout_is_the_skills_page() -> None:
    assert placement_rules() == SKILL_PAGE.read_text(encoding="utf-8")


def test_the_schematic_page_in_a_checkout_is_the_skills_readability_page() -> None:
    assert schematic_rules() == (REFERENCES / "schematic-readability.md").read_text(encoding="utf-8")


def test_a_page_neither_packaged_nor_in_the_checkout_is_refused_naming_it() -> None:
    with pytest.raises(RulesPageMissingError, match=r"no-such-page\.md is neither in the installed package"):
        rules_page("no-such-page.md")
