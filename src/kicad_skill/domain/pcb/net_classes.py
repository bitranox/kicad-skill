"""Which net classes a ``.kicad_pro`` gives a net: those named for it, and those of each pattern that matches it.

Measured on KiCad 10.0.8 through ``NETINFO_ITEM.GetNetClassSlow()``: a pattern matches the whole name, upper and lower
case told apart, as a wildcard (``*`` and ``?``, every other character as it stands) or as a regular expression.

Example:
    >>> pattern_matches("VIN*", "VIN_RAW"), pattern_matches("A[12]", "A2"), pattern_matches("[Q]", "[Q]")
    (True, True, True)
    >>> pattern_matches("VIN", "VIN2"), assigned_classes("Power"), assigned_classes(["Power", "High"])
    (False, ('Power',), ('Power', 'High'))
"""

from __future__ import annotations

import re
from typing import cast

__all__ = ["assigned_classes", "pattern_matches"]


def pattern_matches(pattern: object, net: str) -> bool:
    """Whether a netclass pattern, as the JSON holds it, matches the net; one that is no text matches none."""
    if not isinstance(pattern, str):
        return False
    wildcard = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    if re.fullmatch(wildcard, net):
        return True
    try:
        return re.fullmatch(pattern, net) is not None
    except re.error:  # a name such as +5V is no regular expression
        return False


def assigned_classes(value: object) -> tuple[str, ...]:
    """The classes of one ``netclass_assignments`` entry: a list since KiCad 9, one name before; else none."""
    named = cast("list[object]", value) if isinstance(value, list) else [value]
    return tuple(name for name in named if isinstance(name, str))
