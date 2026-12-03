"""Reference designators in natural order: ``R2`` before ``R10``, ``C1`` before ``R1``."""

from __future__ import annotations

import re

__all__ = ["natural_key"]

_DIGITS = re.compile(r"(\d+)")


def natural_key(ref: str) -> tuple[tuple[str, int], ...]:
    """A sort key that orders the digit runs in ``ref`` as numbers and the rest as text.

    Example:
        >>> sorted(["R10", "C1", "R2", "R1A", "R"], key=natural_key)
        ['C1', 'R', 'R1A', 'R2', 'R10']
    """
    pieces = _DIGITS.split(ref)
    texts = pieces[0::2]
    numbers = [int(digits) for digits in pieces[1::2]]
    return tuple((text, numbers[i] if i < len(numbers) else -1) for i, text in enumerate(texts))
