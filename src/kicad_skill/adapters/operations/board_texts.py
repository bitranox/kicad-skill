"""Print the names of pins, texts beside parts and a table on a board's silkscreen, and write it through the guard.

The words and their sides come from the caller (:class:`TextsInput`, the same for the CLI's file and the MCP tool);
the places are found by :mod:`kicad_skill.domain.pcb.board_texts` and drawn by
:mod:`kicad_skill.domain.pcb.text_print`, everything in one KiCad group. A second run takes the group's texts off
before it looks for room, so it finds the places of the first.

Only silkscreen changes, so nothing is refilled or routed and KiCad is not run. A reference label in the way of a text
is moved to another spot at its part, and where it has none the text gives way
(:mod:`kicad_skill.domain.pcb.texts_and_labels`). Only the name of a pin does not: where it has no other place either,
the label is hidden and the answer names it (:mod:`kicad_skill.domain.pcb.names_over_labels`), which is no ``no``. It
stays hidden until the user shows it, so the board says for which name it went
(:mod:`kicad_skill.domain.pcb.label_marks`), and a run that does not print that name says so.

A text can become false when a part moves or a net is renamed, so the commands that do either say so
(:func:`texts_note`, :func:`printed_texts_note`). A text the user put on the board is never touched: after a move the
note says to look at those too, since a board does not tell which of them names a part's function.
"""

from __future__ import annotations

import time
from collections import Counter
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

from kicad_skill.adapters.input_files import MAX_SHOWN_PROBLEMS, InputError, capped_json, existing_file, validated
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    RefusedData,
    Skipped,
    WriteData,
    seconds_since,
    write_data,
)
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.pcb.board_groups import shown_name
from kicad_skill.domain.pcb.board_texts import TextKind
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.label_marks import MarkedName, label_marks, with_label_marks
from kicad_skill.domain.pcb.lint_support import natural
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.silk import RELAXED_LIMITS
from kicad_skill.domain.pcb.text_print import (
    cleared,
    holds_texts,
    is_texts_group,
    own_texts,
    printed,
    printed_words,
    with_hidden_references,
)
from kicad_skill.domain.pcb.text_request import (
    MAX_CHARACTERS,
    MAX_NAME,
    PartText,
    PinText,
    TableGroup,
    TextsError,
    TextSide,
    TextsRequest,
    TextTable,
)
from kicad_skill.domain.pcb.texts_and_labels import place_texts_and_labels

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from kicad_skill.domain.pcb.board_texts import NotPlaced, PlacedText, TextPlan
    from kicad_skill.domain.pcb.names_over_labels import HiddenLabel
    from kicad_skill.domain.pcb.silk import SilkLimits

__all__ = [
    "PartTextInput",
    "PinTextInput",
    "TableGroupInput",
    "TableInput",
    "TextsData",
    "TextsInput",
    "place_board_texts",
    "printed_texts_note",
    "texts_file",
    "texts_note",
]

_COMMAND = "board place-texts"
#: The most texts beside pins and parts, rows and cells in a row of the table, and parts to hide, in one request.
MAX_TEXTS = 500
MAX_ROWS = 100
MAX_COLUMNS = 8
MAX_HIDDEN = 500
#: The largest texts file read, in bytes.
_MAX_FILE = 1_000_000

#: How many of the board's own texts a note quotes, and how much of each.
_QUOTED = 3
_QUOTED_CHARACTERS = 32

_SIDES = {Side.FRONT: TextSide.FRONT, Side.BACK: TextSide.BACK}

_Name = Annotated[str, StringConstraints(min_length=1, max_length=MAX_NAME)]
_Words = Annotated[str, StringConstraints(max_length=MAX_CHARACTERS)]
_Millimetres = Annotated[float, Field(allow_inf_nan=False, ge=-10_000, le=10_000)]


class PinTextInput(BaseModel, frozen=True, extra="forbid"):
    """The name of one pin.

    Attributes:
        pad: the pad, ``J1.1``.
        text: what is printed.
        side: ``front``, ``back``, ``both``, or ``any``: the front, or the back when the front has no room.
        at: a point near the pad meant (mm), for a part with several pads of one number.
    """

    pad: _Name
    text: _Words
    side: TextSide
    at: tuple[_Millimetres, _Millimetres] | None = None


class PartTextInput(BaseModel, frozen=True, extra="forbid"):
    """A text beside a part: its reference, what is printed, and the side as for a pin."""

    ref: _Name
    text: _Words
    side: TextSide


class TableGroupInput(BaseModel, frozen=True, extra="forbid"):
    """Rows of the table under one name, which stands in front of the first."""

    name: _Words
    rows: tuple[Annotated[tuple[_Words, ...], Field(min_length=1, max_length=MAX_COLUMNS)], ...] = Field(
        min_length=1, max_length=MAX_ROWS
    )


class TableInput(BaseModel, frozen=True, extra="forbid"):
    """A table on one side: ``front``, ``back`` or ``any``."""

    side: TextSide
    groups: tuple[TableGroupInput, ...] = Field(min_length=1, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def _one_table(self) -> TableInput:
        if self.side is TextSide.BOTH:
            raise ValueError("a table stands on one side: front, back or any")
        if (rows := sum(len(group.rows) for group in self.groups)) > MAX_ROWS:
            raise ValueError(f"the table has {rows} rows, at most {MAX_ROWS} are possible")
        return self


class TextsInput(BaseModel, frozen=True, extra="forbid"):
    """Everything one run prints; what an earlier run printed and this one does not name goes.

    Attributes:
        pins: names beside pads.
        parts: texts beside parts.
        table: a table in the free area nearest the middle of the board.
        hide: parts whose reference label is hidden, until it is shown again in KiCad.
    """

    pins: tuple[PinTextInput, ...] = Field(default=(), max_length=MAX_TEXTS)
    parts: tuple[PartTextInput, ...] = Field(default=(), max_length=MAX_TEXTS)
    table: TableInput | None = None
    hide: tuple[_Name, ...] = Field(default=(), max_length=MAX_HIDDEN)

    @model_validator(mode="after")
    def _not_too_many(self) -> TextsInput:
        if (texts := len(self.pins) + len(self.parts)) > MAX_TEXTS:
            raise ValueError(f"pins and parts hold {texts} texts, at most {MAX_TEXTS} are possible")
        return self


class PrintedTextData(BaseModel, frozen=True):
    """A text beside a pin or part, printed: where KiCad has it (its middle, mm) and its angle.

    ``over_via``: it lies over a via the mask covers. ``at_plug``: it stands between its connector and the board's edge,
    where a plug or a cable hides it; no other place was free. ``holes``: how many drilled holes take a piece out of a
    letter. ``cut_sign``: one of them is in the middle of a minus, a dot, a
    plus or a slash.
    """

    kind: TextKind
    of: str
    text: str
    side: TextSide
    at: tuple[float, float]
    angle: float
    over_via: bool
    at_plug: bool
    holes: int
    cut_sign: bool


class PinData(BaseModel, frozen=True):
    """A pin named in the request: the pad, where it is, its net, its text, and the sides the text is printed on."""

    pad: str
    at: tuple[float, float]
    net: str
    text: str
    sides: list[TextSide]


class NotPlacedData(BaseModel, frozen=True):
    """A text or the table that found no room; ``side`` is the one asked for.

    ``labels``: the reference labels that would be in its way and have no other place.
    """

    kind: TextKind
    of: str
    text: str
    side: TextSide
    reason: str
    other_side_has_room: bool
    labels: list[str]


class HiddenLabelData(BaseModel, frozen=True):
    """A reference label hidden for the name of a pin that had no other place, given as ``PAD: TEXT (side)``.

    Of the label, the pad and the text what is longer than 32 characters is cut, and what does not print is escaped.
    """

    label: str
    name: str


class TableData(BaseModel, frozen=True):
    """The table as printed: its side and the box round it, ``(x0, y0, x1, y1)`` in mm; ``holes`` as for a text."""

    side: TextSide
    box: tuple[float, float, float, float]
    over_via: bool
    holes: int


class TextsData(BaseModel, frozen=True):
    """What printing the texts did.

    Attributes:
        board: the board.
        height: the height of every text, mm.
        pen: the stroke of every text and line, mm.
        pins: every pin named, with its net: read here whether a text is still true.
        texts: the texts beside pins and parts, with their places.
        table: the table, when it was asked for and found room.
        not_placed: what found no room, and why.
        hidden: the parts whose reference label the request hides.
        cut_signs: the texts, those of the table included, with a hole in the middle of a minus, a dot, a plus or a
            slash: no other place was free.
        moved_labels: the reference labels moved to another spot at their part, out of the way of a text.
        labels_hidden_for_names: the reference labels this run hid because neither they nor the name of a pin had
            another place.
        labels_left_hidden: the labels an earlier run hid for a name that is not printed any more. They stay hidden
            until the user shows them in KiCad, and every run names them.
        removed: the texts an earlier run printed that this request does not name, taken off the board: one entry for
            each that stood there. A name printed on both sides and asked for on one now is one of them; a text that
            is asked for and found no room is in ``not_placed`` instead. What is longer than 32 characters is cut, and
            what does not print is escaped.
        left_group: what else was in the group of the printed texts: it stays on the board, out of the group.
        not_read: silkscreen and mask items whose ink cannot be told, one entry per kind and layer; a text may lie on
            one.
        not_written: why nothing was written; empty when the board was.
        write: the write, when one happened.
        seconds: wall time.
    """

    board: str
    height: float
    pen: float
    pins: list[PinData]
    texts: list[PrintedTextData]
    table: TableData | None
    not_placed: list[NotPlacedData]
    hidden: list[str]
    cut_signs: list[str]
    moved_labels: list[str]
    labels_hidden_for_names: list[HiddenLabelData]
    labels_left_hidden: list[HiddenLabelData]
    removed: list[str]
    left_group: list[str]
    not_read: list[str]
    not_written: str = ""
    write: WriteData | None = None
    seconds: float = 0.0


def texts_file(path: str | Path) -> TextsInput:
    """The texts a JSON file holds (:class:`TextsInput`).

    Raises:
        InputError: the file is missing, larger than 1 MB, not JSON, or malformed (one ``field: reason`` per problem).
    """
    source, held = capped_json(path, role="texts file", max_bytes=_MAX_FILE)
    return validated(TextsInput, held, source=source)


def texts_note(text: str) -> str:
    """What a command that moved a part of the board ``text`` says about the texts on it; ``""`` when it has none.

    Raises:
        BoardFileError: the text is not a whole board.

    Example:
        >>> texts_note("(kicad_pcb)")
        ''
    """
    return "; ".join(filter(None, (printed_texts_note(text), _own_texts_note(own_texts(text)))))


def _own_texts_note(says: tuple[str, ...]) -> str:
    """What to do about texts of the board that ``board place-texts`` did not print."""
    if not says:
        return ""
    different = list(dict.fromkeys(says))
    quoted = [f'"{_shortened(shown_name(one))}"' for one in different[:_QUOTED]]
    first = ", ".join([*quoted, *(["..."] if len(different) > _QUOTED else [])])
    return (
        f"the board has {len(says)} printed text(s) of its own ({first}): they stayed where they are, and one that"
        " names a part's function may stand at the wrong part now: look at them"
    )


def _shortened(words: str) -> str:
    return words if len(words) <= _QUOTED_CHARACTERS else f"{words[: _QUOTED_CHARACTERS - 3]}..."


def printed_texts_note(text: str) -> str:
    """What a command that moved a part or renamed a net of the board ``text`` says about what this command printed.

    Example:
        >>> printed_texts_note("(kicad_pcb)")
        ''
    """
    if not holds_texts(text):
        return ""
    return (
        "the board holds texts printed by board place-texts; one beside a moved part or naming a changed net may be"
        " wrong now: run board place-texts again, with its texts file corrected"
    )


def place_board_texts(board: str | Path, args: TextsInput, *, force: bool = False) -> Outcome:
    """Print ``args`` on ``board`` in place of what an earlier run printed.

    What found room is written even when something found none. The answer is ``yes`` when everything has its place,
    ``no`` when something found none (``data.not_placed``) or the write was refused.

    Raises:
        InputError: ``board`` is missing or no ``.kicad_pcb``, the request names a part or pad the board lacks or holds
            a text that cannot be printed (every such problem in one message), the board is too large, or a silkscreen
            rule in the board's project file cannot be read.
        BoardFileError, BoardGeometryError: the file is not a whole board.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    limits = board_silk_limits(pcb)
    read = BoardAsRead(pcb)
    text = read.text
    data, after = _texts_on(pcb, text, args, limits)
    skipped = (*_left_off(data), *_hidden_lines(data), *_left_lines(data), *_removed_line(data))
    answer = Answer.NO if data.not_placed else Answer.YES
    if after == text:
        nothing = bool(data.not_placed) and not data.texts and data.table is None
        why = "no text found room" if nothing else "every text already stands at its place"
        done = data.model_copy(update={"not_written": why, "seconds": seconds_since(started)})
        return Outcome(command=_COMMAND, answer=answer, data=done, skipped=skipped)
    wrote = write_board(read, after.encode("utf-8"), force=force, redrawn=is_texts_group)
    if not wrote.written:
        return wrote.refusal(_COMMAND)
    done = data.model_copy(update={"write": wrote.data, "seconds": seconds_since(started)})
    return Outcome(command=_COMMAND, answer=answer, data=done, skipped=(*skipped, *wrote.skipped))


def _texts_on(pcb: Path, text: str, args: TextsInput, limits: SilkLimits) -> tuple[TextsData, str]:
    """What the answer says of ``args`` on the board ``text`` (``pcb``), and the board with them printed.

    Raises:
        InputError: the board cannot take the request (:class:`TextsError`).
    """
    before = cleared(text)
    bare = with_hidden_references(before.text, frozenset(args.hide))
    try:
        found = place_texts_and_labels(bare, _request(args), limits, relaxed=RELAXED_LIMITS)
    except TextsError as error:
        raise InputError(_listed(error.problems)) from error
    plan = found.plan
    everything = (*plan.texts, *(plan.table.texts if plan.table is not None else ()))
    hidden = {one.of: _name_hidden_for(one, plan) for one in found.hidden}
    marked = with_label_marks(found.text, hidden, never=frozenset(args.hide))
    data = TextsData(
        board=str(pcb),
        height=limits.min_height,
        pen=limits.min_pen,
        pins=_pins(plan),
        texts=[_printed_text(one) for one in plan.texts],
        table=_table(plan),
        not_placed=[_not_placed(one) for one in plan.not_placed],
        hidden=list(dict.fromkeys(args.hide)),
        cut_signs=[f"{one.of}: {one.text} ({_SIDES[one.side].value})" for one in everything if one.cut.sign],
        moved_labels=list(found.moved),
        labels_hidden_for_names=[_hidden_label(label, name) for label, name in hidden.items()],
        labels_left_hidden=_left_hidden(marked, plan),
        removed=_removed(text, args),
        left_group=list(before.left_group),
        not_read=list(plan.not_read),
    )
    return data, printed(marked, plan, limits)


def _left_off(data: TextsData) -> tuple[Skipped, ...]:
    """What was not printed because a reference label stands in its way that has no other place."""
    return tuple(
        Skipped(
            what=f"{one.of}: {one.text or 'the table'} ({one.side.value})",
            reason=f"label {', '.join(one.labels)} in the way",
        )
        for one in data.not_placed
        if one.labels
    )


def _name_hidden_for(one: HiddenLabel, plan: TextPlan) -> MarkedName:
    """The name ``one`` is hidden for, on the side it stands on; a name for ``any`` side has one of the two."""
    stands = (_SIDES[text.side] for text in plan.texts if (text.of, text.text) == (one.pad, one.text))
    side = next(stands, one.side) if one.side is TextSide.ANY else one.side
    return MarkedName(one.pad, one.text, side)


def _hidden_label(label: str, name: MarkedName) -> HiddenLabelData:
    """``label`` and the ``name`` it is hidden for as the answer shows them; a board can hold any text for either."""
    pad, text = _shortened(shown_name(name.pad)), _shortened(shown_name(name.text))
    return HiddenLabelData(label=_shortened(shown_name(label)), name=str(MarkedName(pad, text, name.side)))


def _left_hidden(text: str, plan: TextPlan) -> list[HiddenLabelData]:
    """The labels marked on the board ``text`` as hidden for a name that ``plan`` does not print."""
    there = {str(MarkedName(one.of, one.text, _SIDES[one.side])) for one in plan.texts if one.kind is TextKind.PIN}
    marks = sorted(label_marks(text), key=lambda mark: natural(mark.of))
    return [_hidden_label(mark.of, mark.name) for mark in marks if str(mark.name) not in there]


def _hidden_lines(data: TextsData) -> tuple[Skipped, ...]:
    """Which labels are not on the board any more, and for what."""
    return tuple(
        Skipped(what=f"label {one.label}", reason=f"hidden for {one.name}, which had no other place")
        for one in data.labels_hidden_for_names
    )


def _left_lines(data: TextsData) -> tuple[Skipped, ...]:
    """Which labels need not be hidden any more, as far as the names they went for tell."""
    return tuple(
        Skipped(
            what=f"label {one.label}",
            reason=f"still hidden for {one.name}, which is not printed any more: show it in KiCad",
        )
        for one in data.labels_left_hidden
    )


def _removed(text: str, args: TextsInput) -> list[str]:
    """What an earlier run printed on the board ``text`` and ``args`` does not ask for, as the answer shows it."""
    gone = Counter(printed_words(text)) - Counter(_asked(args))
    return [_shortened(shown_name(says)) for says in gone.elements()]


def _asked(args: TextsInput) -> Iterator[str]:
    """Every text ``args`` asks for, one for each side it is to stand on."""
    for one in (*args.pins, *args.parts):
        yield from (one.text,) * (2 if one.side is TextSide.BOTH else 1)
    for group in args.table.groups if args.table is not None else ():
        yield group.name
        for row in group.rows:
            yield from row


def _removed_line(data: TextsData) -> tuple[Skipped, ...]:
    """How many texts of an earlier run went."""
    if not data.removed:
        return ()
    reason = "taken off: the request does not name them any more (data.removed)"
    return (Skipped(what=f"{len(data.removed)} text(s) of an earlier run", reason=reason),)


def _listed(problems: tuple[str, ...]) -> str:
    """The ``problems`` of a request in one line, those past :data:`MAX_SHOWN_PROBLEMS` counted."""
    more = len(problems) - MAX_SHOWN_PROBLEMS
    return "; ".join([*problems[:MAX_SHOWN_PROBLEMS], *([f"and {more} more"] if more > 0 else [])])


def _request(args: TextsInput) -> TextsRequest:
    pins = (PinText(p.pad, p.text, p.side, Point(*p.at) if p.at is not None else None) for p in args.pins)
    parts = (PartText(p.ref, p.text, p.side) for p in args.parts)
    table = None
    if args.table is not None:
        table = TextTable(tuple(TableGroup(g.name, g.rows) for g in args.table.groups), args.table.side)
    return TextsRequest(tuple(pins), tuple(parts), table, args.hide)


def _pins(plan: TextPlan) -> list[PinData]:
    """Every pin named, in the order the request first names their parts."""
    stands = {(text.of, text.text, text.side, text.pad) for text in plan.texts}
    return [
        PinData(
            pad=pin.asked.pad,
            at=(pin.pad.centre.x, pin.pad.centre.y),
            net=pin.pad.net,
            text=pin.asked.text,
            sides=[_SIDES[side] for side in Side if (pin.asked.pad, pin.asked.text, side, pin.pad.centre) in stands],
        )
        for pin in plan.resolved.pins
    ]


def _printed_text(text: PlacedText) -> PrintedTextData:
    return PrintedTextData(
        kind=text.kind,
        of=text.of,
        text=text.text,
        side=_SIDES[text.side],
        at=(text.anchor.x, text.anchor.y),
        angle=text.angle,
        over_via=text.over_via,
        at_plug=text.at_plug,
        holes=text.cut.holes,
        cut_sign=text.cut.sign,
    )


def _table(plan: TextPlan) -> TableData | None:
    if (table := plan.table) is None:
        return None
    x0, y0, x1, y1 = (round(edge, 4) for edge in (table.box.x0, table.box.y0, table.box.x1, table.box.y1))
    holes = sum(text.cut.holes for text in table.texts)
    return TableData(side=_SIDES[table.side], box=(x0, y0, x1, y1), over_via=table.over_via, holes=holes)


def _not_placed(one: NotPlaced) -> NotPlacedData:
    return NotPlacedData(
        kind=one.kind,
        of=one.of,
        text=one.text,
        side=one.side,
        reason=one.reason,
        other_side_has_room=one.other_side_has_room,
        labels=list(one.labels),
    )
