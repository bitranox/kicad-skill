"""One finding of a lint: which rule, how severe, what is wrong and where.

Shared by the schematic readability lint (:mod:`kicad_skill.domain.schematic.lint`) and the board
placement lint (:mod:`kicad_skill.domain.pcb.lint`), so callers treat both alike.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

__all__ = ["Finding", "Severity"]

Severity = Literal["error", "warning", "info"]


@dataclass(frozen=True)
class Finding:
    """One lint finding.

    Attributes:
        rule: the rule id, one of the lint's ``RULES`` (stable kebab-case).
        severity: ``error`` (breaks a MUST rule), ``warning`` (a SHOULD rule or an estimate),
            ``info`` (a count or a hint to look at).
        message: what is wrong and where, for a person.
        at: the point (mm, sheet or board) the finding is about; None when it is about names, not a place.
        items: what it names, for a program: part references (``R1``) and pads (``R1.2``), the
            part a finding is about first; empty where the message alone says it.
    """

    rule: str
    severity: Severity
    message: str
    at: tuple[float, float] | None = None
    items: tuple[str, ...] = ()
