"""Edits of a text by position, made in one pass: the text cut into slices once and joined once.

Every board change that names items by position (cut them out, take a child away, insert a lock) builds its
:class:`TextEdit` records first and hands them to :func:`splice`, so its cost grows in step with the text however many
items it touches; rebuilding the text once per item grows with their product.

Example:
    >>> splice("abcdef", [TextEdit(1, 3, ""), TextEdit(4, 4, "X")])
    'adXef'
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["TextEdit", "splice"]


class TextEdit(NamedTuple):
    """The text from ``start`` to ``end`` replaced by ``put``; ``start == end`` inserts."""

    start: int
    end: int
    put: str = ""


def splice(text: str, edits: Iterable[TextEdit]) -> str:
    """``text`` with ``edits`` made, in order of position; two inserts at one position keep the order given.

    Two cuts that overlap or touch (one item named twice, two items side by side) take their joined span away once;
    an edit inside a span already cut away puts its text where that span ended.

    Example:
        >>> splice("abcdef", [TextEdit(1, 4), TextEdit(2, 5)]), splice("abcdef", [TextEdit(1, 5), TextEdit(2, 3)])
        ('af', 'af')
        >>> splice("ab", [TextEdit(1, 1, "Y"), TextEdit(1, 1, "X")])
        'aYXb'
    """
    kept: list[str] = []
    at = 0
    for edit in sorted(edits, key=lambda edit: (edit.start, edit.end)):
        kept += (text[at : max(at, edit.start)], edit.put)
        at = max(at, edit.end)
    kept.append(text[at:])
    return "".join(kept)
