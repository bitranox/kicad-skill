"""The placement rules page the LLM repair step copies into its agent's working directory.

The agent reads only inside that directory, so the page has to be there as a file. Its one source is the skill's
``references/pcb-placement.md``: the wheel carries a copy as package data (``kicad_skill/rules/``, force-included at
build time), and a source checkout, where the package is imported from ``src/``, has the skill folder beside it.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

__all__ = ["RULES_PAGE", "RulesPageMissingError", "placement_rules"]

#: The page's file name, the same in the skill and in the wheel.
RULES_PAGE = "pcb-placement.md"

# src/kicad_skill/adapters/claude_code/rules.py -> the repository root is four levels above this folder.
_CHECKOUT_PAGE = Path(__file__).resolve().parents[4] / "skills" / "kicad-skill" / "references" / RULES_PAGE


class RulesPageMissingError(RuntimeError):
    """Neither the installed package nor a source checkout holds the placement rules page."""


def placement_rules() -> str:
    """The text of the placement rules page.

    Raises:
        RulesPageMissingError: the package carries no copy and no checkout lies around it.
    """
    # One part per joinpath: Traversable.joinpath takes several parts only from Python 3.11 on.
    packaged = resources.files("kicad_skill").joinpath("rules").joinpath(RULES_PAGE)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    if _CHECKOUT_PAGE.is_file():
        return _CHECKOUT_PAGE.read_text(encoding="utf-8")
    msg = f"the placement rules page {RULES_PAGE} is neither in the installed package nor at {_CHECKOUT_PAGE}"
    raise RulesPageMissingError(msg)
