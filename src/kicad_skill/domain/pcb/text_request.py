"""The texts a caller wants on a board's silkscreen, and what about them cannot be done on that board.

:class:`TextsRequest` holds the words and the side of each; places, angles and the size are found by
:mod:`kicad_skill.domain.pcb.board_texts`. :func:`resolved` finds the pads and parts a request names, and refuses
everything wrong with the request at once, so a caller fixes it in one go.

A pad is named ``J1.1``: the part's reference, a dot, the pad's number. Only copper pads count. A part may have several
pads of one number (a potentiometer's two ``1``); such a name needs a position, and the nearest pad to it is meant.

A text is refused when KiCad would print something else than it says: ``${...}`` and ``@{...}`` are worked out (KiCad
10.0.8 prints ``@{1+1}`` as ``2``), ``{slash}`` and its like stand for one character, and a control character is no
glyph. The markup of an overbar (``~{RST}``), a superscript and a subscript stays allowed.
"""

from __future__ import annotations

import math
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_groups import shown_name
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView
    from kicad_skill.domain.pcb.polygon import Point

__all__ = [
    "MAX_CHARACTERS",
    "MAX_NAME",
    "NamedPad",
    "PartText",
    "PinText",
    "ResolvedTexts",
    "TableGroup",
    "TextSide",
    "TextTable",
    "TextsError",
    "TextsRequest",
    "prints_as_it_reads",
    "resolved",
]

#: The most characters of one text, and of the name of a pad or part.
MAX_CHARACTERS = 64
MAX_NAME = 256

_SAID = {Side.FRONT: "the front", Side.BACK: "the back"}
_MOST_POSITIONS = 6  # of the pads one name fits, listed in a refusal; a tab may have a hundred
#: Characters without a glyph: control and format characters, half a surrogate pair, line and paragraph separators.
_NO_GLYPH = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


class TextSide(str, Enum):
    """Where a text is wanted: on one side, on both, or on the first of front and back that has room."""

    FRONT = "front"
    BACK = "back"
    BOTH = "both"
    ANY = "any"

    @property
    def sides(self) -> tuple[Side, ...]:
        """The sides it may stand on, the first choice first."""
        return {TextSide.FRONT: (Side.FRONT,), TextSide.BACK: (Side.BACK,)}.get(self, (Side.FRONT, Side.BACK))


@dataclass(frozen=True)
class PinText:
    """The name of one pin: its pad (``J1.1``), what is printed, the side, and a point near the pad meant."""

    pad: str
    text: str
    side: TextSide
    at: Point | None = None


@dataclass(frozen=True)
class PartText:
    """A text beside a part."""

    reference: str
    text: str
    side: TextSide


@dataclass(frozen=True)
class TableGroup:
    """Rows of a table under one name, which stands in front of the first."""

    name: str
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class TextTable:
    """A table: a column of group names, then the columns of the rows."""

    groups: tuple[TableGroup, ...]
    side: TextSide


@dataclass(frozen=True)
class TextsRequest:
    """Everything one run prints, and the parts whose reference it hides."""

    pins: tuple[PinText, ...] = ()
    parts: tuple[PartText, ...] = ()
    table: TextTable | None = None
    hide: tuple[str, ...] = ()


class TextsError(ValueError):
    """The request cannot be done on this board; ``problems`` says why, one line each."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


@dataclass(frozen=True)
class NamedPad:
    """A pin's name with the pad it belongs to."""

    asked: PinText
    part: FootprintView
    pad: PadView


@dataclass(frozen=True)
class ResolvedTexts:
    """A request with its pads and parts found on the board.

    Attributes:
        pins: the pin names, those of one part together, parts in the order they were first named.
        parts: the part texts with their parts.
    """

    pins: tuple[NamedPad, ...] = ()
    parts: tuple[tuple[PartText, FootprintView], ...] = field(default=())


def resolved(request: TextsRequest, board: BoardGeometry) -> ResolvedTexts:
    """The pads and parts ``request`` names on ``board``.

    Raises:
        TextsError: a text cannot be printed as it is, or a pad or part is not there or not told apart; every problem
            is named.
    """
    pads, parts = _pads_by_name(board), _parts_by_name(board)
    problems: list[str] = []
    pins: list[NamedPad] = []
    for asked in request.pins:
        found = _pad(asked, pads, parts)
        if isinstance(found, str):
            problems.append(found)
        else:
            pins.append(NamedPad(asked, *found))
        problems += _text_faults(shown_name(asked.pad), asked.text)
    problems += _named_twice(pins)
    beside: list[tuple[PartText, FootprintView]] = []
    for text in request.parts:
        name = shown_name(text.reference)
        here = parts.get(text.reference, [])
        if len(here) == 1:
            beside.append((text, here[0]))
        else:
            problems.append(f"{name}: {len(here)} parts have this name" if here else f"{name}: no part {name}")
        problems += _text_faults(name, text.text)
    if request.table is not None:
        problems += _table_faults(request.table)
    hidden = dict.fromkeys(shown_name(ref) for ref in request.hide if ref not in parts)
    problems += [f"{name}: no part {name}, so there is no reference to hide" for name in hidden]
    if problems:
        raise TextsError(tuple(dict.fromkeys(problems)))
    order = {id(pin.part): place for place, pin in reversed(tuple(enumerate(pins)))}
    return ResolvedTexts(tuple(sorted(pins, key=lambda pin: order[id(pin.part)])), tuple(beside))


_Pads = dict[str, list[tuple["FootprintView", "PadView"]]]


def _pads_by_name(board: BoardGeometry) -> _Pads:
    found: _Pads = defaultdict(list)
    for fp in board.footprints:
        for pad in fp.pads:
            if pad.number and pad.is_copper:
                found[f"{fp.reference}.{pad.number}"].append((fp, pad))
    return found


def _parts_by_name(board: BoardGeometry) -> dict[str, list[FootprintView]]:
    found: dict[str, list[FootprintView]] = defaultdict(list)
    for fp in board.footprints:
        found[fp.reference].append(fp)
    return dict(found)


def _pad(asked: PinText, pads: _Pads, parts: dict[str, list[FootprintView]]) -> tuple[FootprintView, PadView] | str:
    """The part and pad ``asked`` names, or what is wrong with the name."""
    here, name = pads.get(asked.pad, []), shown_name(asked.pad)
    if asked.at is not None and here:
        at = asked.at
        return min(here, key=lambda found: math.dist((at.x, at.y), (found[1].centre.x, found[1].centre.y)))
    if len(here) == 1:
        return here[0]
    if here:
        places = [f"({pad.centre.x:g}, {pad.centre.y:g})" for _, pad in here]
        more = len(places) - _MOST_POSITIONS
        shown = " and ".join(places[:_MOST_POSITIONS]) + (f" and {more} more" if more > 0 else "")
        return f"{name}: {len(here)} pads have this name, at {shown}; give the position of one as at"
    ref, dot, number = asked.pad.rpartition(".")
    if not dot:
        return f"{name}: a pad is named by its part and its number, such as J1.1"
    ref, number = shown_name(ref), shown_name(number)
    return f"{name}: {ref} has no pad {number}" if asked.pad.rpartition(".")[0] in parts else f"{name}: no part {ref}"


def _named_twice(pins: Sequence[NamedPad]) -> Iterator[str]:
    seen: defaultdict[int, set[Side]] = defaultdict(set)
    for pin in pins:
        sides = set(pin.asked.side.sides)
        if twice := seen[id(pin.pad)] & sides:
            where = " and on ".join(_SAID[side] for side in Side if side in twice)
            yield f"{shown_name(pin.asked.pad)}: named twice on {where}"
        seen[id(pin.pad)] |= sides


def prints_as_it_reads(text: str) -> bool:
    """Whether a request may ask for ``text``.

    Example:
        >>> prints_as_it_reads("~{RST}"), prints_as_it_reads("A\\nB"), prints_as_it_reads("${REFERENCE}")
        (True, False, False)
    """
    return next(_text_faults("", text), None) is None


def _text_faults(of: str, text: str) -> Iterator[str]:
    """Why KiCad would not print ``text`` as it reads."""
    if not text.strip():
        yield f"{of}: the text is empty"
        return
    if odd := next((c for c in text if unicodedata.category(c) in _NO_GLYPH), None):
        yield f"{of}: the text {text!r} holds a control character, U+{ord(odd):04X}"
        return
    if any(start in text for start in ("${", "@{")):
        yield f"{of}: KiCad works out ${{...}} and @{{...}}, so {text!r} would print something else"
    elif (printed := unescape_string(text)) != text:
        yield f"{of}: KiCad prints {text!r} as {printed!r}"


def _table_faults(table: TextTable) -> Iterator[str]:
    lengths = sorted({len(row) for group in table.groups for row in group.rows})
    if len(lengths) != 1:
        yield f"table: every row needs the same number of cells, these have {' and '.join(map(str, lengths)) or 'none'}"
    for group in table.groups:
        yield from _text_faults("table", group.name)
        for row in group.rows:
            for cell in row:
                yield from _text_faults(f"table, group {shown_name(group.name)}", cell)
