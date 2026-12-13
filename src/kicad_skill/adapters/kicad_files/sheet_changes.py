"""The change-list file ``sheet-changes.json``: moves and turns on a generator's finished sheets.

A generator draws its design the same way every run; the list beside its root records the moves a person or a
review made on top of that drawing, and ``Schematic.write`` applies it
(:func:`~kicad_skill.domain.schematic.changes.apply_changes`). The file is one JSON object::

    {"changes": [
      {"kind": "move", "sheet": "mcu.kicad_sch", "ref": "R2", "unit": 1, "from": [76.2, 50.8], "dx": 2.54, "dy": 0},
      {"kind": "label", "sheet": "top.kicad_sch", "net": "MID", "from": [63.5, 50.8], "dx": 2.54, "dy": 0},
      {"kind": "turn", "sheet": "mcu.kicad_sch", "ref": "R8", "unit": 1, "from": [101.6, 76.2], "angle": 90},
      {"kind": "block", "sheet": "mcu.kicad_sch", "block": "mcu", "from": [114.3, 88.9], "dx": 0, "dy": 5.08},
      {"kind": "block", "sheet": "mcu.kicad_sch", "parts": ["R7", "D7"], "from": [152.4, 50.8], "angle": 180},
      {"kind": "field", "sheet": "out.kicad_sch", "ref": "U3", "field": "value", "from": [152.4, 83.82], "dx": -2.54,
       "dy": 0},
      {"kind": "flag", "sheet": "mcu.kicad_sch", "from": [113.03, 105.41], "dx": -2.54, "dy": 0}
    ]}

``sheet`` is a sheet's bare file name (the root's own file for the root sheet), ``from`` where the symbol's origin,
the label, the block's centre or the flag stands when its entry comes (where the generator puts it, unless an earlier
entry moved it), ``dx`` and ``dy`` the shift in mm (y down), ``angle`` a turn counterclockwise
about the symbol's origin (90, 180 or 270). A ``block`` entry names a netlist block (``block``) or lists its parts
(``parts``, at most :data:`MAX_BLOCK_PARTS`), exactly one of the two; its ``from`` is the block's centre, it turns
about that by ``angle`` (0, the default, for none) and then shifts by ``dx``, ``dy`` (default 0). A ``field`` entry
shifts the ``reference`` or ``value`` text of a part's unit; its ``from`` is the symbol's origin. A ``flag`` entry
slides the ``PWR_FLAG`` standing at ``from`` along its line by ``dx``, ``dy``. Every coordinate
and shift lies on the 1.27 mm grid within +-1000 mm; ``unit`` defaults to 1. The reader refuses, before the list
reaches the drawing, a file
larger than :data:`MAX_SHEET_CHANGES_BYTES`, more JSON values than the shared cap, more than
:data:`MAX_SHEET_CHANGES` entries (counted before any entry is looked at), an unknown ``kind`` or key, a text
longer than :data:`MAX_TEXT` characters or holding a control character, a ``sheet`` that is a path, and a number
that is off the grid, out of range, a boolean or a string.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, TypeAlias, cast

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, field_validator, model_validator

from kicad_skill.adapters.input_files import InputError, capped_json, validated
from kicad_skill.domain.schematic.changes import (
    BlockChange,
    FieldMove,
    FieldName,
    FlagMove,
    LabelMove,
    SymbolMove,
    SymbolTurn,
)
from kicad_skill.domain.schematic.geometry import key, on_grid

if TYPE_CHECKING:
    from collections.abc import Sequence, Sized
    from pathlib import Path

    from kicad_skill.domain.schematic.changes import SheetChange

__all__ = [
    "MAX_BLOCK_PARTS",
    "MAX_COORDINATE",
    "MAX_SHEET_CHANGES",
    "MAX_SHEET_CHANGES_BYTES",
    "MAX_TEXT",
    "SHEET_CHANGES",
    "AnyEntry",
    "BlockEntry",
    "BlockKey",
    "EntryKey",
    "FieldEntry",
    "FieldKey",
    "FlagEntry",
    "FlagKey",
    "LabelEntry",
    "LabelKey",
    "MoveEntry",
    "SheetChangeEntry",
    "SheetChangesFile",
    "SheetFile",
    "SymbolKey",
    "TurnEntry",
    "change_of",
    "encode_sheet_changes",
    "entry_key",
    "entry_of",
    "merge_by_key",
    "read_sheet_changes",
]

#: The list's file name beside the design's root.
SHEET_CHANGES = "sheet-changes.json"

#: The most entries a list may hold.
MAX_SHEET_CHANGES = 256

#: The most characters a reference or a net name may have.
MAX_TEXT = 256

#: The largest coordinate or shift, mm: more than the long side of A1 (841 mm), the largest paper a sheet takes.
MAX_COORDINATE = 1000.0

#: The most references a ``block`` entry may list: a block is a few parts of one sheet (pwm's largest has 11).
MAX_BLOCK_PARTS = 64

#: The largest list file, in bytes: 2 MiB. The longest entry is a ``field`` entry (a ``move`` and 29 bytes more)
#: with a 255-character sheet name and a 256-character reference; written with every character escaped as JSON's
#: longest form (12 bytes for a character outside the Basic Multilingual Plane), numbers in their longest repr (19
#: characters) and an indent of 2, it takes about 6.4 KB, so 256 such entries take about 1.6 MB
#: (``test_the_longest_list_fits_under_the_byte_cap``). The encoder here writes UTF-8 unescaped and far less. A
#: ``block`` entry listing :data:`MAX_BLOCK_PARTS` references of that length takes about 197 KB written so, so the
#: cap holds ten of those and refuses a list of more by its size
#: (``test_a_list_of_the_longest_block_entries_is_held_to_ten_by_the_byte_cap``): the cap bounds the bytes, the entry
#: count bounds the work.
MAX_SHEET_CHANGES_BYTES = 2 << 20

#: A control character (C0, DEL, C1): never part of a name, and a line break in one would forge a log line.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_SHEET_SUFFIX = ".kicad_sch"


def _on_grid(value: float) -> float:
    if not on_grid((value, 0.0)):
        raise ValueError("must lie on the 1.27 mm grid")
    return value


def _printable(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError("must hold no control character")
    return value


def _bare_sheet_file(value: str) -> str:
    stem = value.removesuffix(_SHEET_SUFFIX)
    if stem == value or not stem or stem.startswith(".") or "/" in value or "\\" in value:
        raise ValueError(f"must be a sheet's bare file name ending in {_SHEET_SUFFIX}, not a path")
    return _printable(value)


#: A coordinate or a shift: a JSON number (never a boolean or a string), bounded, on the grid.
_Mm = Annotated[float, Field(strict=True, ge=-MAX_COORDINATE, le=MAX_COORDINATE), AfterValidator(_on_grid)]

#: A reference or a net name: one to :data:`MAX_TEXT` characters, none of them a control character.
_Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT), AfterValidator(_printable)]

#: A sheet's bare file name (the rule ``Schematic.add_sheet`` applies): no folder, a stem that does not start with a
#: dot, ``.kicad_sch`` at the end; at most 255 characters, as a file name on disk.
SheetFile = Annotated[str, StringConstraints(max_length=255), AfterValidator(_bare_sheet_file)]


class MoveEntry(BaseModel, frozen=True, extra="forbid", serialize_by_alias=True):
    """Move unit ``unit`` of part ``ref`` on ``sheet`` from ``from`` by ``dx``, ``dy`` mm.

    Attributes:
        kind: ``move``.
        sheet: the sheet's file name; the root's own file for the root sheet.
        ref: the part's reference.
        unit: the unit, 1 for a single-unit part.
        from_: the symbol's origin where the generator puts it (``from`` in the file).
        dx: the shift right, mm.
        dy: the shift down, mm.
    """

    kind: Literal["move"] = "move"
    sheet: SheetFile
    ref: _Text
    unit: Annotated[int, Field(strict=True, ge=1, le=MAX_TEXT)] = 1
    from_: tuple[_Mm, _Mm] = Field(alias="from")
    dx: _Mm
    dy: _Mm


class LabelEntry(BaseModel, frozen=True, extra="forbid", serialize_by_alias=True):
    """Move the label, hierarchical label or power symbol ``net`` on ``sheet`` from ``from`` by ``dx``, ``dy`` mm.

    Attributes:
        kind: ``label``.
        sheet: the sheet's file name; the root's own file for the root sheet.
        net: the name it shows.
        from_: its connection point where the generator puts it (``from`` in the file).
        dx: the shift right, mm.
        dy: the shift down, mm.
    """

    kind: Literal["label"] = "label"
    sheet: SheetFile
    net: _Text
    from_: tuple[_Mm, _Mm] = Field(alias="from")
    dx: _Mm
    dy: _Mm


class TurnEntry(BaseModel, frozen=True, extra="forbid", serialize_by_alias=True):
    """Turn unit ``unit`` of part ``ref`` on ``sheet``, whose origin the generator puts at ``from``, by ``angle``.

    Attributes:
        kind: ``turn``.
        sheet: the sheet's file name; the root's own file for the root sheet.
        ref: the part's reference.
        unit: the unit, 1 for a single-unit part.
        from_: the symbol's origin where the generator puts it (``from`` in the file).
        angle: degrees counterclockwise about the origin: 90, 180 or 270.
    """

    kind: Literal["turn"] = "turn"
    sheet: SheetFile
    ref: _Text
    unit: Annotated[int, Field(strict=True, ge=1, le=MAX_TEXT)] = 1
    from_: tuple[_Mm, _Mm] = Field(alias="from")
    angle: Literal[90, 180, 270]


class BlockEntry(BaseModel, frozen=True, extra="forbid", serialize_by_alias=True):
    """Move a block of units on ``sheet`` as one: the units of netlist block ``block``, or of the parts ``parts``.

    Exactly one of ``block`` and ``parts`` is given. The block turns by ``angle`` about its centre ``from``, then
    shifts by ``dx``, ``dy`` mm.

    Attributes:
        kind: ``block``.
        sheet: the sheet's file name; the root's own file for the root sheet.
        block: the block's name as the board side names it (``mcu`` for SKiDL's ``/mcu1/``), or None.
        parts: the members' references, at most :data:`MAX_BLOCK_PARTS`, or empty.
        from_: the centre of the members' joint body box where the generator draws them (``from`` in the file).
        dx: the shift right, mm; 0 by default.
        dy: the shift down, mm; 0 by default.
        angle: degrees counterclockwise about the centre: 0 (the default), 90, 180 or 270.
    """

    kind: Literal["block"] = "block"
    sheet: SheetFile
    block: _Text | None = None
    parts: tuple[_Text, ...] = Field(default=(), max_length=MAX_BLOCK_PARTS)
    from_: tuple[_Mm, _Mm] = Field(alias="from")
    dx: _Mm = 0.0
    dy: _Mm = 0.0
    angle: Literal[0, 90, 180, 270] = 0

    @model_validator(mode="after")
    def _one_way(self) -> BlockEntry:
        """Refuse an entry naming both a block and parts, or neither, or a part twice."""
        if (self.block is None) == (not self.parts):
            raise ValueError("give exactly one of block and parts")
        if len(set(self.parts)) != len(self.parts):
            raise ValueError("parts lists a reference twice")
        return self


class FieldEntry(BaseModel, frozen=True, extra="forbid", serialize_by_alias=True):
    """Move the reference or value text of unit ``unit`` of part ``ref`` on ``sheet`` by ``dx``, ``dy`` mm.

    Attributes:
        kind: ``field``.
        sheet: the sheet's file name; the root's own file for the root sheet.
        ref: the part's reference.
        unit: the unit, 1 for a single-unit part.
        field: ``reference`` or ``value``.
        from_: the symbol's origin where the generator puts it (``from`` in the file).
        dx: the shift right, mm.
        dy: the shift down, mm.
    """

    kind: Literal["field"] = "field"
    sheet: SheetFile
    ref: _Text
    unit: Annotated[int, Field(strict=True, ge=1, le=MAX_TEXT)] = 1
    field: FieldName
    from_: tuple[_Mm, _Mm] = Field(alias="from")
    dx: _Mm
    dy: _Mm


class FlagEntry(BaseModel, frozen=True, extra="forbid", serialize_by_alias=True):
    """Slide the ``PWR_FLAG`` standing at ``from`` on ``sheet`` along its line by ``dx``, ``dy`` mm.

    Attributes:
        kind: ``flag``.
        sheet: the sheet's file name; the root's own file for the root sheet.
        from_: where the flag stands where the generator puts it (``from`` in the file).
        dx: the shift right, mm.
        dy: the shift down, mm.
    """

    kind: Literal["flag"] = "flag"
    sheet: SheetFile
    from_: tuple[_Mm, _Mm] = Field(alias="from")
    dx: _Mm
    dy: _Mm


#: One entry of the list, told apart by its ``kind``.
SheetChangeEntry: TypeAlias = Annotated[
    MoveEntry | LabelEntry | TurnEntry | BlockEntry | FieldEntry | FlagEntry, Field(discriminator="kind")
]

#: Any one entry, as :func:`change_of` takes it.
AnyEntry: TypeAlias = MoveEntry | LabelEntry | TurnEntry | BlockEntry | FieldEntry | FlagEntry


class SheetChangesFile(BaseModel, frozen=True, extra="forbid"):
    """The whole file: the entries, applied in this order.

    Attributes:
        changes: at most :data:`MAX_SHEET_CHANGES` entries; none is a valid list.
    """

    # The length check below sees a list or tuple, which is all JSON and this module's encoder hand it. A caller
    # building the model in Python can pass another iterable (a deque, a generator) that it lets through; this
    # bound refuses such a one after its entries were validated.
    changes: tuple[SheetChangeEntry, ...] = Field(max_length=MAX_SHEET_CHANGES)

    @field_validator("changes", mode="before")
    @classmethod
    def _at_most(cls, value: object) -> object:
        """Refuse a list over the cap by its length alone, before any entry is validated (each costs a problem)."""
        seen: object = value  # narrowed below; ``value`` goes on to pydantic as it came
        if isinstance(seen, (list, tuple)) and (count := len(cast("Sized", seen))) > MAX_SHEET_CHANGES:
            raise ValueError(f"at most {MAX_SHEET_CHANGES} entries, got {count}")
        return value


@dataclass(frozen=True)
class SymbolKey:
    """What an entry of a part moves: one unit of one part on one sheet, by its kind of entry.

    Attributes:
        kind: the entry's kind, so a move and another kind of entry for one unit are two keys.
        sheet: the sheet's file name.
        ref: the part's reference.
        unit: the unit.
    """

    kind: Literal["move", "turn"]
    sheet: str
    ref: str
    unit: int

    def __str__(self) -> str:
        return f"the {self.kind} of {self.ref} unit {self.unit} on {self.sheet}"


@dataclass(frozen=True)
class LabelKey:
    """What a ``label`` entry moves: the label of one net where the generator puts it on one sheet.

    Attributes:
        sheet: the sheet's file name.
        net: the name the label shows.
        at: where the generator puts it, on the grid (:func:`~kicad_skill.domain.schematic.geometry.key`).
    """

    sheet: str
    net: str
    at: tuple[float, float]

    def __str__(self) -> str:
        return f"the label {self.net} at ({self.at[0]:g}, {self.at[1]:g}) on {self.sheet}"


@dataclass(frozen=True)
class BlockKey:
    """What a ``block`` entry moves: the units of one named block, or of one set of parts, on one sheet.

    Attributes:
        sheet: the sheet's file name.
        block: the block's name; ``None`` for a list of parts.
        parts: the listed parts' references, sorted; empty for a named block.
    """

    sheet: str
    block: str | None
    parts: tuple[str, ...]

    def __str__(self) -> str:
        what = f"the block {self.block}" if self.block is not None else f"the block of {', '.join(self.parts)}"
        return f"{what} on {self.sheet}"


@dataclass(frozen=True)
class FieldKey:
    """What a ``field`` entry moves: one shown text of one unit of one part on one sheet.

    Attributes:
        sheet: the sheet's file name.
        ref: the part's reference.
        unit: the unit.
        field: the reference or the value.
    """

    sheet: str
    ref: str
    unit: int
    field: FieldName

    def __str__(self) -> str:
        return f"the {self.field.value} text of {self.ref} unit {self.unit} on {self.sheet}"


@dataclass(frozen=True)
class FlagKey:
    """What a ``flag`` entry moves: the ``PWR_FLAG`` standing at one point of one sheet.

    Attributes:
        sheet: the sheet's file name.
        at: where the generator puts the flag, on the grid (:func:`~kicad_skill.domain.schematic.geometry.key`).
    """

    sheet: str
    at: tuple[float, float]

    def __str__(self) -> str:
        return f"the power flag at ({self.at[0]:g}, {self.at[1]:g}) on {self.sheet}"


#: What one entry moves; two keys of different kinds are never equal.
EntryKey: TypeAlias = SymbolKey | LabelKey | BlockKey | FieldKey | FlagKey


def entry_key(entry: AnyEntry) -> EntryKey:
    """What ``entry`` moves: a list holds at most one entry per key (D-M3-11).

    The review proposes only lists with one entry per key, and ``schematic apply-review`` merges by it and refuses a
    list with two. A label is told apart by where the generator puts it too, since one net can have several labels
    on a sheet; a block by its name, or by its parts in any order; a text by its part's unit and which text it is;
    a flag by where it stands.

    Example:
        >>> entry = LabelEntry.model_validate(
        ...     {"kind": "label", "sheet": "top.kicad_sch", "net": "IN", "from": [38.1, 50.8], "dx": 1.27, "dy": 0}
        ... )
        >>> str(entry_key(entry))
        'the label IN at (38.1, 50.8) on top.kicad_sch'
        >>> move = MoveEntry.model_validate({"sheet": "a.kicad_sch", "ref": "R1", "from": [0, 0], "dx": 1.27, "dy": 0})
        >>> entry_key(move)
        SymbolKey(kind='move', sheet='a.kicad_sch', ref='R1', unit=1)
    """
    if isinstance(entry, (MoveEntry, TurnEntry)):
        return SymbolKey(entry.kind, entry.sheet, entry.ref, entry.unit)
    if isinstance(entry, BlockEntry):
        return BlockKey(entry.sheet, entry.block, tuple(sorted(entry.parts)))
    if isinstance(entry, FieldEntry):
        return FieldKey(entry.sheet, entry.ref, entry.unit, entry.field)
    if isinstance(entry, FlagEntry):
        return FlagKey(entry.sheet, key(entry.from_))
    return LabelKey(entry.sheet, entry.net, key(entry.from_))


def _keyed(entries: Sequence[AnyEntry], *, where: str) -> dict[EntryKey, int]:
    """Each entry's key with its index in ``entries``.

    Raises:
        InputError: two entries share a key.
    """
    seen: dict[EntryKey, int] = {}
    for index, entry in enumerate(entries):
        key = entry_key(entry)
        if key in seen:
            raise InputError(
                f"{where} holds two entries for {key} (entries {seen[key]} and {index}); apply-review replaces "
                "entries by what they move, so keep one of them"
            )
        seen[key] = index
    return seen


def merge_by_key(
    approved: Sequence[AnyEntry], changes: Sequence[AnyEntry], *, changes_name: str
) -> tuple[AnyEntry, ...]:
    """``changes`` merged into the ``approved`` list by key (D-M3-11), never two entries of one key.

    The approved entries whose key ``changes`` lacks come first, in the approved order; then ``changes`` whole, in
    its own order, each of its entries replacing the approved one of its key (user decision on the final review's
    D2, "The judged list's order wins"). The judged order is kept because an entry may depend on one before it: a
    turn or a text move listed after a move of its unit names in ``from`` where that move put the origin (a flag an
    earlier entry carried, where it stands after that entry), so moving it ahead of the move would make it stale.
    When ``changes`` holds every approved key, the merge is ``changes`` itself.

    ``changes_name`` names the ``changes`` list in a refusal; the approved list is the ``sheet-changes.json``
    beside the root.

    Raises:
        InputError: either list holds two entries of one key, or the merge holds more than
            :data:`MAX_SHEET_CHANGES` entries.

    Example:
        >>> def move(ref: str, dx: float) -> MoveEntry:
        ...     fields = {"kind": "move", "sheet": "top.kicad_sch", "ref": ref, "from": [0, 0], "dx": dx, "dy": 0}
        ...     return MoveEntry.model_validate(fields)
        >>> approved, changes = [move("R1", 1.27), move("R2", 2.54)], [move("R3", 1.27), move("R2", 5.08)]
        >>> merged = merge_by_key(approved, changes, changes_name="changes.json")
        >>> [(entry.ref, entry.dx) for entry in merged]
        [('R1', 1.27), ('R3', 1.27), ('R2', 5.08)]
    """
    by_key = _keyed(changes, where=changes_name)
    approved_keys = _keyed(approved, where=SHEET_CHANGES)
    untouched = (approved[index] for key, index in approved_keys.items() if key not in by_key)
    merged = (*untouched, *changes)
    if len(merged) > MAX_SHEET_CHANGES:
        raise InputError(
            f"the merged list would hold {len(merged)} entries, more than {MAX_SHEET_CHANGES}: remove entries from "
            f"{changes_name} or from the {SHEET_CHANGES} beside the root"
        )
    return merged


def change_of(entry: AnyEntry) -> SheetChange:
    """The domain's change for one entry of the file."""
    at = key(entry.from_)
    if isinstance(entry, TurnEntry):
        return SymbolTurn(entry.sheet, entry.ref, entry.unit, at, entry.angle)
    dx, dy = key((entry.dx, entry.dy))
    if isinstance(entry, BlockEntry):
        return BlockChange(entry.sheet, entry.block, entry.parts, at, dx, dy, entry.angle)
    if isinstance(entry, MoveEntry):
        return SymbolMove(entry.sheet, entry.ref, entry.unit, at, dx, dy)
    if isinstance(entry, FieldEntry):
        return FieldMove(entry.sheet, entry.ref, entry.unit, entry.field, at, dx, dy)
    if isinstance(entry, FlagEntry):
        return FlagMove(entry.sheet, at, dx, dy)
    return LabelMove(entry.sheet, entry.net, at, dx, dy)


def entry_of(change: SheetChange) -> AnyEntry:
    """The file's entry for one change; numbers rounded to 0.001 mm, so ``3.8100000000000005`` is written ``3.81``.

    Raises:
        ValidationError: the change does not fit the file (a name too long, a number out of range).
    """
    at = list(key(change.at))
    if isinstance(change, SymbolTurn):
        turn = {"kind": "turn", "sheet": change.sheet, "ref": change.ref, "unit": change.unit, "angle": change.angle}
        return TurnEntry.model_validate({**turn, "from": at})
    shift = key((change.dx, change.dy))
    common = {"sheet": change.sheet, "from": at, "dx": shift[0], "dy": shift[1]}
    if isinstance(change, BlockChange):
        named = {"block": change.block} if change.block is not None else {"parts": list(change.parts)}
        return BlockEntry.model_validate({"kind": "block", **named, **common, "angle": change.angle})
    if isinstance(change, SymbolMove):
        return MoveEntry.model_validate({"kind": "move", "ref": change.ref, "unit": change.unit, **common})
    if isinstance(change, FieldMove):
        text = {"ref": change.ref, "unit": change.unit, "field": change.field.value}
        return FieldEntry.model_validate({"kind": "field", **text, **common})
    if isinstance(change, FlagMove):
        return FlagEntry.model_validate({"kind": "flag", **common})
    return LabelEntry.model_validate({"kind": "label", "net": change.net, **common})


def encode_sheet_changes(changes: Sequence[SheetChange]) -> bytes:
    """``changes`` as the bytes of a ``sheet-changes.json`` (UTF-8, indented, a newline at the end).

    Raises:
        ValidationError: more than :data:`MAX_SHEET_CHANGES` changes, or one does not fit the file.
    """
    listed = SheetChangesFile(changes=tuple(entry_of(c) for c in changes))
    return listed.model_dump_json(indent=2).encode("utf-8") + b"\n"


def read_sheet_changes(path: str | Path) -> tuple[SheetChange, ...]:
    """The changes a ``sheet-changes.json`` lists, in order.

    Raises:
        InputError: the file is missing or not a ``.json``, larger than :data:`MAX_SHEET_CHANGES_BYTES`, not JSON
            within the shared caps, or does not fit :class:`SheetChangesFile` (one ``field: reason`` per problem).
    """
    source, held = capped_json(path, role="change list", max_bytes=MAX_SHEET_CHANGES_BYTES)
    return tuple(change_of(e) for e in validated(SheetChangesFile, held, source=source).changes)
