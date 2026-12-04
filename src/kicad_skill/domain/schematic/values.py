"""Part values read as numbers: what the placement helpers and the lint both sort capacitors by."""

from __future__ import annotations

import re

__all__ = ["capacitance"]

_MICRO = chr(0xB5)  # the micro sign, kept out of the source as a character
_RKM = re.compile(rf"^(\d+(?:\.\d+)?)?([pnu{_MICRO}m])(\d*)", re.IGNORECASE)
_SCALE = {"p": 1e-12, "n": 1e-9, "u": 1e-6, _MICRO: 1e-6, "m": 1e-3}


def capacitance(value: str) -> float | None:
    """A capacitor value in farads from RKM or plain notation (``100n``, ``4u7``, ``47u/50V``, ``0.1uF``).

    Returns ``None`` for a value it cannot read.

    Examples:
        >>> capacitance("4u7")
        4.7e-06
        >>> capacitance("47u/50V") == 47e-6
        True
        >>> capacitance("big") is None
        True
    """
    found = _RKM.match(value.strip())
    if found is None or not (found[1] or found[3]):
        return None
    whole, unit, fraction = found[1] or "0", found[2].lower(), found[3]
    number = float(f"{whole}.{fraction}") if fraction and "." not in whole else float(whole)
    return round(number * _SCALE[unit], 18)
