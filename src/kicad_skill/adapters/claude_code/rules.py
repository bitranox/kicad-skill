"""The rules pages an LLM step copies into its agent's working directory.

The agent reads only inside that directory, so a page has to be there as a file. Each page's one source is the
skill's ``references/`` folder: ``pcb-placement.md`` for the board steps (the repair and the placement review),
``schematic-readability.md`` for the schematic review. The wheel carries a copy of each as package data
(``kicad_skill/rules/``, force-included at build time), and a source checkout, where the package is imported from
``src/``, has the skill folder beside it.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

__all__ = [
    "RULES_PAGE",
    "SCHEMATIC_RULES_PAGE",
    "RulesPageMissingError",
    "placement_rules",
    "rules_page",
    "schematic_rules",
]

#: The placement page's file name, the same in the skill and in the wheel.
RULES_PAGE = "pcb-placement.md"

#: The schematic page's file name, the same in the skill and in the wheel.
SCHEMATIC_RULES_PAGE = "schematic-readability.md"

# src/kicad_skill/adapters/claude_code/rules.py -> the repository root is four levels above this folder.
_CHECKOUT_PAGES = Path(__file__).resolve().parents[4] / "skills" / "kicad-skill" / "references"


class RulesPageMissingError(RuntimeError):
    """Neither the installed package nor a source checkout holds a rules page."""


def rules_page(name: str) -> str:
    """The text of the rules page ``name`` (:data:`RULES_PAGE` or :data:`SCHEMATIC_RULES_PAGE`).

    Raises:
        RulesPageMissingError: the package carries no copy and no checkout lies around it.
    """
    # One part per joinpath: Traversable.joinpath takes several parts only from Python 3.11 on.
    packaged = resources.files("kicad_skill").joinpath("rules").joinpath(name)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    checkout = _CHECKOUT_PAGES / name
    if checkout.is_file():
        return checkout.read_text(encoding="utf-8")
    msg = f"the rules page {name} is neither in the installed package nor at {checkout}"
    raise RulesPageMissingError(msg)


def placement_rules() -> str:
    """The text of the placement rules page.

    Raises:
        RulesPageMissingError: the package carries no copy and no checkout lies around it.
    """
    return rules_page(RULES_PAGE)


def schematic_rules() -> str:
    """The text of the schematic readability page.

    Raises:
        RulesPageMissingError: the package carries no copy and no checkout lies around it.
    """
    return rules_page(SCHEMATIC_RULES_PAGE)
