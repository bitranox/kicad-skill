"""The texts of a plan on the board: their items, the KiCad group that holds them, and hidden reference labels.

Everything ``board place-texts`` prints is in one KiCad group, :data:`TEXTS_GROUP`. That is how the next run finds what
to replace (:mod:`~kicad_skill.domain.pcb.owned_groups`): :func:`cleared` takes the silkscreen texts and lines of the
group off the board, and :func:`printed` puts the new ones there and names them in the group.

A printed item's UUID follows from what it says and where, so printing the same plan twice gives the same text.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_texts import TextKind
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.frame import child
from kicad_skill.domain.pcb.geometry import Side, silk_words
from kicad_skill.domain.pcb.owned_groups import (
    NO_ID,
    ClearedBoard,
    cleared_groups,
    group_members,
    mm,
    numbered,
    used_ids,
    with_groups,
)
from kicad_skill.domain.pcb.silk_label import TEXTS_GROUP
from kicad_skill.domain.pcb.texts import reference_item
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import quoted
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

    from kicad_skill.domain.pcb.board_texts import PlacedText, TextPlan
    from kicad_skill.domain.pcb.polygon import Point
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "TEXTS_GROUP",
    "ClearedBoard",
    "cleared",
    "holds_texts",
    "is_texts_group",
    "own_texts",
    "printed",
    "printed_words",
    "with_hidden_references",
]

_GROUP = re.compile(rf'\(\s*group\s*"{TEXTS_GROUP}"')
_SILK = {side: f"{side.value}.SilkS" for side in Side}


def holds_texts(text: str) -> bool:
    """The board ``text`` has a texts group.

    Example:
        >>> holds_texts('(kicad_pcb (group "kicad_skill:texts" (members "a")))'), holds_texts("(kicad_pcb)")
        (True, False)
    """
    return _GROUP.search(text) is not None


def own_texts(text: str) -> tuple[str, ...]:
    """What the silkscreen texts of the board itself say that are not in the texts group, in the order of the file.

    Raises:
        BoardFileError: the text is not a whole board.

    Example:
        >>> own_texts('''(kicad_pcb (gr_text "PWR ON" (at 1 1) (layer "F.SilkS") (uuid "a"))
        ...   (gr_text "IN" (at 5 5) (layer "F.SilkS") (uuid "b")) (group "kicad_skill:texts" (members "b")))''')
        ('PWR ON',)
    """
    if "gr_text" not in text:  # spares a board without any text the parse
        return ()
    root = board_span(text)
    laid = group_members(root, TEXTS_GROUP)
    return tuple(says for item in root.items if item_id(item) not in laid and (says := silk_words(item)))


def printed_words(text: str) -> tuple[str, ...]:
    """What the silkscreen texts in the texts group say, in the order of the file: those :func:`cleared` takes away.

    Raises:
        BoardFileError: the text is not a whole board.

    Example:
        >>> printed_words('''(kicad_pcb (gr_text "PWR ON" (at 1 1) (layer "F.SilkS") (uuid "a"))
        ...   (gr_text "IN" (at 5 5) (layer "F.SilkS") (uuid "b")) (group "kicad_skill:texts" (members "b")))''')
        ('IN',)
    """
    if not holds_texts(text):
        return ()
    root = board_span(text)
    laid = group_members(root, TEXTS_GROUP)
    return tuple(says for item in root.items if item_id(item) in laid and (says := silk_words(item)))


def is_texts_group(name: str) -> bool:
    """Whether a KiCad group of this name holds what was printed."""
    return name == TEXTS_GROUP


def cleared(text: str) -> ClearedBoard:
    """``text`` without what an earlier run printed: the silkscreen texts and lines in the texts group.

    Of several groups of that name (a group copied in KiCad) the first stays and the others go.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return cleared_groups(text, is_texts_group, _is_print)


def printed(text: str, plan: TextPlan, limits: SilkLimits) -> str:
    """The board ``text`` (:func:`cleared`) with every place of ``plan`` drawn and in the texts group.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    items = numbered(_drawn(plan, limits), used_ids(text), space=TEXTS_GROUP)
    return with_groups(text, {TEXTS_GROUP: items})


def with_hidden_references(text: str, references: Collection[str]) -> str:
    """``text`` with the reference label of each part of ``references`` hidden, as KiCad hides it.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    labels = [reference_item(item) for item in board_span(text).items if item.is_list and item.head == "footprint"]
    return splice(text, [_hiding(text, label[0]) for label in labels if label is not None and label[1] in references])


def _hiding(text: str, label: Span) -> TextEdit:
    """The edit that hides ``label``: after its layer, where KiCad writes it."""
    hide = child(label, "hide")
    if hide is not None:
        return TextEdit(hide.start, hide.end, "(hide yes)")
    after = child(label, "layer") or label.items[2]
    if label.head == "fp_text":  # KiCad 7 and older have a bare word
        shown = not any(item.text == "hide" and not item.quoted for item in label.items if not item.is_list)
        return TextEdit(after.end, after.end, " hide" if shown else "")
    blanks = after.start
    while text[blanks - 1].isspace():
        blanks -= 1
    return TextEdit(after.end, after.end, f"{text[blanks : after.start] or ' '}(hide yes)")


def _is_print(item: Span) -> bool:
    layer = child(item, "layer")
    on = layer.items[1].text if layer is not None and len(layer.items) > 1 else ""
    return item.head in {"gr_text", "gr_line"} and on in _SILK.values()


def _drawn(plan: TextPlan, limits: SilkLimits) -> Iterator[str]:
    """Every item of ``plan``."""
    yield from (_text_item(text, limits) for text in plan.texts)
    if plan.table is not None:
        yield from (_text_item(text, limits) for text in plan.table.texts)
        yield from (_line_item(line, _SILK[plan.table.side], limits) for line in plan.table.lines)


def _text_item(text: PlacedText, limits: SilkLimits) -> str:
    size, back = mm(limits.min_height), text.side is Side.BACK
    ways = [way for way, wanted in (("left", text.kind is TextKind.TABLE), ("mirror", back)) if wanted]
    justify = f"\n\t\t\t(justify {' '.join(ways)})" if ways else ""
    return (
        f"\t(gr_text {quoted(text.text)}\n\t\t(at {mm(text.anchor.x)} {mm(text.anchor.y)} {text.angle:g})\n"
        f'\t\t(layer "{_SILK[text.side]}")\n\t\t(uuid "{NO_ID}")\n\t\t(effects\n\t\t\t(font\n'
        f"\t\t\t\t(size {size} {size})\n\t\t\t\t(thickness {mm(limits.min_pen)})\n\t\t\t){justify}\n\t\t)\n\t)\n"
    )


def _line_item(line: tuple[Point, Point], layer: str, limits: SilkLimits) -> str:
    start, end = line
    return (
        f"\t(gr_line\n\t\t(start {mm(start.x)} {mm(start.y)})\n\t\t(end {mm(end.x)} {mm(end.y)})\n"
        f"\t\t(stroke\n\t\t\t(width {mm(limits.min_pen)})\n\t\t\t(type solid)\n\t\t)\n"
        f'\t\t(layer "{layer}")\n\t\t(uuid "{NO_ID}")\n\t)\n'
    )
