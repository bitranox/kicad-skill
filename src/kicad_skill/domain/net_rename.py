"""Rename one net in a ``.kicad_pcb`` text, changing only the atoms that name it.

A KiCad 10 board names a net on each item that carries it, as ``(net "NAME")`` on pads, tracks,
arcs, vias and zones, and has no net table (measured on 10.0.8). A KiCad 9 board also lists each
net once at the top as ``(net 3 "NAME")`` and writes ``(net 3 "NAME")`` on its items; the name is
the last atom of the list either way. Every such list naming the old net gets the new name; every
other byte stays as written (:func:`kicad_skill.domain.sexpr.spans`), so nothing moves and no
track is re-routed.

Names are compared and written the way KiCad shows them: ``A/B`` matches the ``A{slash}B`` the
file holds and is written that way, while ``~{RESET}`` (an overbar) is kept as it is.

A new name the board already carries is refused, since the rename would join the two nets into
one: that is a change to the circuit, not a name. Net-class assignments in the ``.kicad_pro`` are
outside the board file and not touched here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.sexpr import SexprError, Span, net_name_escape, quoted, spans, unescape_string

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["NetRenameError", "RenamedNet", "rename_net"]


class NetRenameError(ValueError):
    """The net cannot be renamed as asked: an empty or unchanged name, a missing net, or a name already in use."""


@dataclass(frozen=True)
class RenamedNet:
    """The board text after the rename, and how many net-name atoms changed.

    Attributes:
        text: the whole ``.kicad_pcb`` text with the net renamed.
        old: the name it had, as KiCad shows it.
        new: the name it has now, as KiCad shows it.
        count: how many ``(net ...)`` lists named it (pads, tracks, vias, zones, a net table entry).
    """

    text: str
    old: str
    new: str
    count: int


def _net_names(root: Span) -> Iterator[Span]:
    """The quoted name atom of every ``(net ...)`` list in the board, at any depth."""
    stack = [root]
    while stack:
        span = stack.pop()
        if not span.is_list:
            continue
        last = span.items[-1] if len(span.items) > 1 else None
        if span.head == "net" and last is not None and last.quoted:
            yield last
        stack.extend(span.items)


def _check_names(old: str, new: str) -> None:
    if not old.strip():
        raise NetRenameError('the old net name is empty; KiCad 9\'s (net 0 "") is "no net", not a net to rename')
    if not new.strip():
        raise NetRenameError("the new net name is empty")
    if new == old:
        raise NetRenameError(f"the net is already called {old}")


def rename_net(text: str, old: str, new: str) -> RenamedNet:
    """Rename net ``old`` to ``new`` on every pad, track, via and zone of the board ``text``.

    Args:
        text: the ``.kicad_pcb`` text.
        old: the net's name as KiCad shows it (``A/B``, ``~{RESET}``).
        new: the name it gets, as KiCad shows it.

    Raises:
        NetRenameError: ``old`` or ``new`` is empty, or ``new`` equals ``old``; the board carries no net ``old``; it
            already carries a net ``new``; or the text is not a whole board.

    Example:
        >>> board = '(kicad_pcb (pad "1" smd (net "RESET")) (segment (net "RESET")))'
        >>> renamed = rename_net(board, "RESET", "~{RESET}")
        >>> renamed.count, renamed.text
        (2, '(kicad_pcb (pad "1" smd (net "~{RESET}")) (segment (net "~{RESET}")))')
    """
    _check_names(old, new)
    try:
        root = spans(text)
    except SexprError as error:
        raise NetRenameError(f"the board file does not parse whole: {error}") from None
    names = list(_net_names(root))
    shown = {unescape_string(atom.text) for atom in names}
    if old not in shown:
        raise NetRenameError(f"the board has no net {old}")
    if new in shown:
        raise NetRenameError(f"the board already carries a net {new}; renaming {old} to it would join the two nets")
    hits = sorted((atom for atom in names if unescape_string(atom.text) == old), key=lambda a: a.start, reverse=True)
    written = quoted(net_name_escape(new))
    for atom in hits:
        text = text[: atom.start] + written + text[atom.end :]
    return RenamedNet(text=text, old=old, new=new, count=len(hits))
