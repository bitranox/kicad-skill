"""Which reference labels ``board place-texts`` hid for the name of a pin, written on the board.

A label hidden so stays hidden until the user shows it, and nothing on the board tells it from one the user hid. So its
part gets a hidden field, :data:`LABEL_MARK`, that says which name it went for: a later run can then say that the name
is gone. KiCad keeps the field when it saves the board, and neither its DRC nor its comparison with the schematic
minds it.

A mark counts only while the label is hidden: one the user showed again has none after the next run. So a label the
user hides is never told as the command's, nor is one hidden by a version that wrote no marks.

A board can come from anybody, so a field counts as a mark only when it says what this command could have written:
``PAD: TEXT (front)`` or ``(back)``, on one line, a pad and a text a request may hold (:func:`read_name`). Any other
field of that name is somebody else's. It stays as it is, and its part gets no mark beside it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.owned_groups import NO_ID, numbered, used_ids
from kicad_skill.domain.pcb.text_request import MAX_CHARACTERS, MAX_NAME, TextSide, prints_as_it_reads
from kicad_skill.domain.pcb.texts import is_hidden, reference_item
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import quoted
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping

    from kicad_skill.domain.sexpr import Span

__all__ = ["LABEL_MARK", "LabelMark", "MarkedName", "label_marks", "read_name", "with_label_marks"]

#: The name of the field.
LABEL_MARK = "kicad_skill:label_hidden_for"


_SIDES = (TextSide.FRONT, TextSide.BACK)


@dataclass(frozen=True)
class MarkedName:
    """The name of a pin on one side, as a mark says it: ``J1.1: IN (front)``."""

    pad: str
    text: str
    side: TextSide

    def __str__(self) -> str:
        return f"{self.pad}: {self.text} ({self.side.value})"


@dataclass(frozen=True)
class LabelMark:
    """The label of the part ``of``, hidden for the pin's ``name``."""

    of: str
    name: MarkedName


def read_name(says: str) -> MarkedName | None:
    """The name a mark that ``says`` this holds; ``None`` when this command does not write such a mark.

    Example:
        >>> read_name("J1.1: IN (front)")
        MarkedName(pad='J1.1', text='IN', side=<TextSide.FRONT: 'front'>)
        >>> read_name("J1.1: IN"), read_name("J1.1: I\\nN (front)"), read_name("J1: IN (front)")
        (None, None, None)
    """
    side = next((side for side in _SIDES if says.endswith(f" ({side.value})")), None)
    if side is None or len(says) > _MOST or len(says.splitlines()) != 1:
        return None
    words = says.removesuffix(f" ({side.value})").split(": ")
    # A pad's and a text's own ": " cannot be told from the one between them, so the first cut that fits is taken.
    cuts = ((": ".join(words[:n]), ": ".join(words[n:])) for n in range(1, len(words)))
    return next((MarkedName(pad, text, side) for pad, text in cuts if _is_pad(pad) and _is_text(text)), None)


#: The longest mark: a pad and a text at their limits and what stands round them.
_MOST = MAX_NAME + MAX_CHARACTERS + len(":  (front)")


def _is_pad(name: str) -> bool:
    _, dot, number = name.rpartition(".")
    return bool(dot and number) and len(name) <= MAX_NAME


def _is_text(text: str) -> bool:
    return len(text) <= MAX_CHARACTERS and prints_as_it_reads(text)


def label_marks(text: str) -> tuple[LabelMark, ...]:
    """Every hidden label of the board ``text`` that is marked, in the order of the file.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    parts = _parts(text)
    return tuple(
        LabelMark(part.reference, part.name) for part in parts if part.name is not None and is_hidden(part.label)
    )


def with_label_marks(text: str, names: Mapping[str, MarkedName], *, never: Collection[str] = ()) -> str:
    """The board ``text`` with a mark for each label of ``names``: its reference and the name it went for.

    Other marks stay but for those of labels that show or are in ``never``, the ones the user wants hidden. A name that
    :func:`read_name` would not read back is not written.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    used = used_ids(text)
    edits: list[TextEdit] = []
    for part in _parts(text):
        if part.mark is not None and part.name is None:  # somebody else's field
            continue
        name = names.get(part.reference)
        if part.reference in never or not is_hidden(part.label):
            name = None
        elif name is None:
            continue
        if part.mark is not None and (name is None or str(part.name) != str(name)):
            edits.append(TextEdit(_line_start(text, part.mark.start), part.mark.end))
        if name is not None and str(part.name) != str(name) and read_name(str(name)) is not None:
            edits.append(TextEdit(part.label.end, part.label.end, _field(part.label, str(name), used)))
    return splice(text, edits)


@dataclass(frozen=True)
class _Part:
    """A part with a reference label, its field of the name :data:`LABEL_MARK`, and what that says as a mark."""

    reference: str
    label: Span
    mark: Span | None
    name: MarkedName | None


def _parts(text: str) -> Iterator[_Part]:
    for item in board_span(text).items:
        if not item.is_list or item.head != "footprint" or (found := reference_item(item)) is None:
            continue
        marks = (one for one in item.items if one.head == "property" and _word(one, 1) == LABEL_MARK)
        mark = next(marks, None)
        yield _Part(found[1], found[0], mark, read_name(_word(mark, 2)) if mark is not None else None)


def _word(item: Span, place: int) -> str:
    return item.items[place].text if len(item.items) > place and not item.items[place].is_list else ""


def _field(label: Span, name: str, used: set[str]) -> str:
    """The mark as KiCad writes a hidden field; the short form of KiCad 7 beside a label of that version."""
    if label.head == "fp_text":
        return f"\n\t\t(property {quoted(LABEL_MARK)} {quoted(name)})"
    body = (
        f"\n\t\t(property {quoted(LABEL_MARK)} {quoted(name)}\n\t\t\t(at 0 0 0)\n\t\t\t(unlocked yes)\n"
        f'\t\t\t(layer "F.Fab")\n\t\t\t(hide yes)\n\t\t\t(uuid "{NO_ID}")\n\t\t\t(effects\n\t\t\t\t(font\n'
        "\t\t\t\t\t(size 1 1)\n\t\t\t\t\t(thickness 0.15)\n\t\t\t\t)\n\t\t\t)\n\t\t)"
    )
    return next(iter(numbered([body], used, space=LABEL_MARK).values()))


def _line_start(text: str, at: int) -> int:
    """Where the blanks before ``at`` begin."""
    while text[at - 1].isspace():
        at -= 1
    return at
