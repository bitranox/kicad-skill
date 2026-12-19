"""What each part of a board is for: its block, its supply pins, its decoupling, and what only the caller knows.

:func:`derive_roles` reads a :class:`~kicad_skill.domain.pcb.geometry.BoardGeometry`, optionally the
board's netlist, and the caller's :class:`GivenRoles`, and returns the :class:`Roles` the role lint
measures against.

* **Blocks**: a part's functional block, the schematic sheet or SKiDL ``Group`` it is drawn in. Taken
  from the netlist's ``(sheetpath (names ...))``, else from the board's own ``sheetname``, and a
  caller's ``blocks`` map overrides both. A part at the root sheet (``/``) belongs to no block.
  SKiDL names every ``Group`` instance with a counter (``power_input`` becomes ``power_input1``, a
  name ending in a digit gets ``_1``), so for a netlist SKiDL wrote the counter is dropped, but only
  where the group has that one instance: two instances (``channel1``, ``channel2``) keep their names,
  or their parts would merge into one block. A netlist written by anything else keeps its names.
* **Supply pins**: pads whose pin type is ``power_in`` or ``power_out`` on a net that is not ground,
  from the board's pad ``pintype``, else the netlist's pin types. An IC (reference ``U`` or ``IC``)
  with no pin type in either source gets its pads on supply-named nets (``+5V``, ``VCC``, ``3V3``)
  as a guess, and :attr:`Roles.notes` says so.
* **Decoupling**: a two-pad capacitor (reference ``C``) between a ground net and a net that carries a
  supply pin. 10 uF and more is bulk. It serves the supply pin of its net whose pad lies nearest its
  own supply pad, edge to edge, among the parts of its own block when that block has one: a schematic
  draws an IC's capacitor in the IC's block, so a neighbouring block's IC that happens to sit nearer
  does not take it.
* **Edge connectors**: connectors (reference ``J`` or ``P``) whose footprint takes a wire or a cable
  from outside: everything but pin headers, pin sockets, IDC box headers and test points, which take
  jumpers, programmers and cables inside the case and may sit anywhere. The pin count does not tell
  the two apart (a two-pin terminal block and a two-pin header have the same); the library name does.
  The caller adds or removes connectors by name.
* **Caller-only roles**: heat sources, precision analog parts, parts that overhang the edge on purpose,
  and the power entry chain in netlist order. Nothing on the board says these, so they come from
  :class:`GivenRoles`, written by hand or read from a ``roles.toml`` by :func:`given_roles_from_toml`.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from kicad_skill.domain.pcb.polygon import polygon_distance
from kicad_skill.domain.schematic.values import capacitance

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - only the 3.10 interpreter takes this branch
    import tomli as tomllib

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView
    from kicad_skill.domain.schematic.netlist import Netlist

__all__ = [
    "BULK_FARADS",
    "BlockSource",
    "Decoupling",
    "GivenRoles",
    "PinTypeSource",
    "Roles",
    "RolesFileError",
    "SupplyKind",
    "SupplyPin",
    "decoupling_of",
    "derive_roles",
    "given_roles_from_toml",
    "is_edge_connector",
    "is_ground_net",
    "is_ic",
    "normalise_block",
]

#: A decoupling capacitor of this value or more is bulk, farads (rule 13).
BULK_FARADS = 10e-6

_CAPACITOR = re.compile(r"C\d+")
_CONNECTOR = re.compile(r"[JP]\d+")
_IC = re.compile(r"(U|IC)\d+")
_INBOARD_CONNECTOR = re.compile(r"PinHeader|PinSocket|IDC|Box_?Header|TestPoint", re.IGNORECASE)
_SUPPLY_NAME = re.compile(r"\+?\d+V\d*|V(CC|DD|IN|BAT|BUS|USB|SYS)\w*|\+\w+", re.IGNORECASE)
_SKIDL_AFTER_DIGIT = re.compile(r"(.*\d)_(\d+)")
_SKIDL_AFTER_OTHER = re.compile(r"(.*\D)(\d+)")
_SUPPLY_TYPES = {"power_in": "power_in", "power_out": "power_out"}
_ROOT_SHEETS = frozenset({"", "/"})
_CAPACITOR_PADS = 2

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class BlockSource(str, Enum):
    """Where a part's block came from."""

    GIVEN = "given"
    NETLIST = "netlist"
    BOARD = "board"
    NONE = "none"


class PinTypeSource(str, Enum):
    """Where a supply pin's type came from: the board's pad, the netlist, or a guess from its net's name."""

    PAD = "pad"
    NETLIST = "netlist"
    NET_NAME = "net name"


class SupplyKind(str, Enum):
    """Whether a supply pin takes power in or puts it out (a regulator's output)."""

    INPUT = "power_in"
    OUTPUT = "power_out"


@dataclass(frozen=True)
class SupplyPin:
    """One supply pin of a part: which pad, on which net, which way, and how its type was found."""

    reference: str
    pad: str
    net: str
    kind: SupplyKind
    source: PinTypeSource

    @property
    def name(self) -> str:
        """``U2.8``: the part and the pad."""
        return f"{self.reference}.{self.pad}"


@dataclass(frozen=True)
class Decoupling:
    """A decoupling capacitor: its two pads, its value, whether it is bulk, and the supply pin it serves.

    ``farads`` is ``None`` when its value does not read as a capacitance; such a capacitor is not bulk.
    ``serves`` is the supply pin of its net whose pad lies nearest its supply pad, edge to edge, in its own
    block when that block has a supply pin of the net.
    """

    capacitor: str
    supply_pad: str
    ground_pad: str
    net: str
    farads: float | None
    bulk: bool
    serves: SupplyPin


@dataclass(frozen=True)
class Roles:
    """The roles of a board's parts (see the module text for how each is found).

    Attributes:
        blocks: each part's block by reference; ``""`` for a part in no block.
        block_sources: where each part's block came from.
        grounds: the board's ground nets.
        supply_pins: every supply pin, part by part.
        decoupling: every decoupling capacitor.
        edge_connectors: the connectors that belong on a board edge.
        heat_sources: parts that run hot (a regulator, a power resistor), from the caller.
        precision_analog: parts a temperature gradient puts error into (a reference, an ADC input filter).
        overhang: parts meant to stick out past the edge.
        power_entry: the power entry parts in netlist order, the input connector first.
        notes: what was guessed rather than read, for the caller to check.
    """

    blocks: Mapping[str, str]
    block_sources: Mapping[str, BlockSource]
    grounds: frozenset[str]
    supply_pins: tuple[SupplyPin, ...]
    decoupling: tuple[Decoupling, ...]
    edge_connectors: frozenset[str]
    heat_sources: frozenset[str] = frozenset()
    precision_analog: frozenset[str] = frozenset()
    overhang: frozenset[str] = frozenset()
    power_entry: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def members(self, block: str) -> tuple[str, ...]:
        """The references in ``block``, in board order."""
        return tuple(ref for ref, name in self.blocks.items() if name == block)


class GivenRoles(BaseModel):
    """The roles only the caller knows, and the derived ones the caller corrects.

    ``blocks`` maps a reference to its block and wins over the netlist and the board.
    ``edge_connectors`` and ``inboard_connectors`` add a connector to, or take it from, the derived set.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    blocks: dict[Name, Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)]] = Field(
        default_factory=dict
    )
    edge_connectors: frozenset[Name] = frozenset()
    inboard_connectors: frozenset[Name] = frozenset()
    heat_sources: frozenset[Name] = frozenset()
    precision_analog: frozenset[Name] = frozenset()
    overhang: frozenset[Name] = frozenset()
    power_entry: tuple[Name, ...] = ()

    def references(self) -> frozenset[str]:
        """Every reference the caller names."""
        named = {*self.blocks, *self.edge_connectors, *self.inboard_connectors, *self.heat_sources}
        return frozenset({*named, *self.precision_analog, *self.overhang, *self.power_entry})


class RolesFileError(ValueError):
    """A roles file that is not TOML or names a role that does not exist."""


def given_roles_from_toml(text: str) -> GivenRoles:
    """The caller's roles from a ``roles.toml``: top-level keys named as :class:`GivenRoles`' fields.

    Raises:
        RolesFileError: the text is not TOML, or a key or value does not fit; one ``field: reason``
            per problem.

    Example:
        >>> given_roles_from_toml('heat_sources = ["U1"]\\n[blocks]\\nNT1 = "mcu"\\n').blocks
        {'NT1': 'mcu'}
    """
    try:
        data: dict[str, Any] = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise RolesFileError(f"not TOML: {error}") from None
    try:
        return GivenRoles.model_validate(data)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in error.errors())
        raise RolesFileError(f"not a roles file: {problems}") from None


# --- names -----------------------------------------------------------------------------------


def is_ground_net(name: str) -> bool:
    """A net named as ground: ``GND`` anywhere in its last path part (``GNDA``, ``/mcu/GND``), or ``VSS...``.

    Example:
        >>> [is_ground_net(n) for n in ("GNDA", "/x/AGND", "VSS", "VCC")]
        [True, True, True, False]
    """
    bare = name.rsplit("/", 1)[-1].upper()
    return "GND" in bare or bare.startswith("VSS")


def _skidl_base(segment: str) -> str:
    """The ``Group`` name SKiDL numbered: ``power_input1`` -> ``power_input``, ``stage2_1`` -> ``stage2``."""
    found = _SKIDL_AFTER_DIGIT.fullmatch(segment) or _SKIDL_AFTER_OTHER.fullmatch(segment)
    return found[1] if found else segment


def normalise_block(path: str, *, skidl: bool = False, siblings: Iterable[str] = ()) -> str:
    """A block name from a sheet path: its parts joined by ``/``, without the slashes around it.

    With ``skidl``, each part loses SKiDL's instance counter unless ``siblings`` (the other sheet paths
    of the same netlist) holds a second instance of that group under the same parent.

    Example:
        >>> normalise_block("/power_input1/", skidl=True), normalise_block("/Power/"), normalise_block("/")
        ('power_input', 'Power', '')
        >>> normalise_block("/ch1/", skidl=True, siblings=["/ch1/", "/ch2/"])
        'ch1'
    """
    segments = [s for s in path.split("/") if s]
    if not skidl:
        return "/".join(segments)
    instances: dict[tuple[tuple[str, ...], str], set[str]] = {}
    for other in (path, *siblings):
        parts = [s for s in other.split("/") if s]
        for depth, segment in enumerate(parts):
            instances.setdefault((tuple(parts[:depth]), _skidl_base(segment)), set()).add(segment)
    named = [
        _skidl_base(s) if len(instances[(tuple(segments[:depth]), _skidl_base(s))]) == 1 else s
        for depth, s in enumerate(segments)
    ]
    return "/".join(named)


def is_ic(reference: str) -> bool:
    """An integrated circuit by its reference: ``U`` or ``IC`` and a number.

    Example:
        >>> is_ic("U4"), is_ic("IC2"), is_ic("R1"), is_ic("U4A")
        (True, True, False, False)
    """
    return bool(_IC.fullmatch(reference))


def is_edge_connector(fp: FootprintView) -> bool:
    """A connector (reference ``J``/``P`` and a number) whose footprint takes a wire from outside the board.

    Example:
        >>> from types import SimpleNamespace as F
        >>> is_edge_connector(F(reference="J1", fp_id="TerminalBlock:TerminalBlock_1x02_P5.00mm"))
        True
        >>> is_edge_connector(F(reference="J5", fp_id="Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm"))
        False
    """
    return bool(_CONNECTOR.fullmatch(fp.reference)) and not _INBOARD_CONNECTOR.search(fp.fp_id)


# --- blocks ----------------------------------------------------------------------------------


def _blocks(
    board: BoardGeometry, netlist: Netlist | None, given: GivenRoles
) -> tuple[dict[str, str], dict[str, BlockSource]]:
    skidl = netlist is not None and netlist.tool.startswith("SKiDL")
    paths = [p.sheetpath for p in netlist.parts.values()] if netlist is not None else []
    blocks: dict[str, str] = {}
    sources: dict[str, BlockSource] = {}
    for fp in board.footprints:
        ref = fp.reference
        part = netlist.parts.get(ref) if netlist is not None else None
        if ref in given.blocks:
            blocks[ref], sources[ref] = given.blocks[ref], BlockSource.GIVEN
        elif part is not None and part.sheetpath:
            name = normalise_block(part.sheetpath, skidl=skidl, siblings=paths)
            blocks[ref], sources[ref] = name, BlockSource.NETLIST if name else BlockSource.NONE
        elif fp.sheetname not in _ROOT_SHEETS:
            blocks[ref], sources[ref] = normalise_block(fp.sheetname), BlockSource.BOARD
        else:
            blocks[ref], sources[ref] = "", BlockSource.NONE
    return blocks, sources


# --- supply pins -----------------------------------------------------------------------------


def _pin_kind(text: str) -> SupplyKind | None:
    found = _SUPPLY_TYPES.get(text.strip().lower().replace("-", "_"))
    return SupplyKind(found) if found else None


def _typed_pins(fp: FootprintView, netlist: Netlist | None) -> tuple[dict[str, tuple[str, PinTypeSource]], bool]:
    """Each pad's pin type with its source, and whether either source typed any pin of the part."""
    part = netlist.parts.get(fp.reference) if netlist is not None else None
    listed: Mapping[str, str] = part.pin_types if part is not None else {}
    found: dict[str, tuple[str, PinTypeSource]] = {}
    for pad in fp.pads:
        if pad.pintype:
            found[pad.number] = (pad.pintype, PinTypeSource.PAD)
        elif pad.number in listed:
            found[pad.number] = (listed[pad.number], PinTypeSource.NETLIST)
    return found, bool(found) or bool(listed)


def _supply_pins(board: BoardGeometry, netlist: Netlist | None) -> tuple[list[SupplyPin], list[str]]:
    pins: list[SupplyPin] = []
    notes: list[str] = []
    for fp in board.footprints:
        typed, any_typed = _typed_pins(fp, netlist)
        pads = [pad for pad in fp.pads if pad.number and pad.net and not is_ground_net(pad.net)]
        if any_typed:
            for pad in pads:
                kind = _pin_kind(typed[pad.number][0]) if pad.number in typed else None
                if kind is not None:
                    pins.append(SupplyPin(fp.reference, pad.number, pad.net, kind, typed[pad.number][1]))
            continue
        if not is_ic(fp.reference):
            continue
        guessed = [p for p in pads if _SUPPLY_NAME.fullmatch(p.net.rsplit("/", 1)[-1])]
        pins.extend(SupplyPin(fp.reference, p.number, p.net, SupplyKind.INPUT, PinTypeSource.NET_NAME) for p in guessed)
        if guessed:
            nets = ", ".join(sorted({p.net for p in guessed}))
            notes.append(
                f"{fp.reference}'s supply pins are guessed from net names ({nets}): neither the board nor "
                "the netlist gives its pin types"
            )
    return pins, notes


# --- decoupling ------------------------------------------------------------------------------


def _copper_pads(fp: FootprintView) -> list[PadView]:
    return [pad for pad in fp.pads if pad.number and pad.net]


def _decoupling(
    board: BoardGeometry, pins: list[SupplyPin], grounds: frozenset[str], blocks: Mapping[str, str]
) -> list[Decoupling]:
    by_net: dict[str, list[SupplyPin]] = {}
    for pin in pins:
        by_net.setdefault(pin.net, []).append(pin)
    outline = {(fp.reference, pad.number): pad.outline for fp in board.footprints for pad in fp.pads}
    found: list[Decoupling] = []
    for fp in board.footprints:
        pads = _copper_pads(fp)
        if not _CAPACITOR.fullmatch(fp.reference) or len(pads) != _CAPACITOR_PADS:
            continue
        supply = [pad for pad in pads if pad.net in by_net]
        ground = [pad for pad in pads if pad.net in grounds]
        if len(supply) != 1 or len(ground) != 1:
            continue
        pad = supply[0]
        block = blocks.get(fp.reference, "")
        own = [pin for pin in by_net[pad.net] if block and blocks.get(pin.reference) == block]
        serves = min(
            own or by_net[pad.net],
            key=lambda pin: (polygon_distance(pad.outline, outline[(pin.reference, pin.pad)]), pin.name),
        )
        farads = capacitance(fp.value)
        bulk = farads is not None and farads >= BULK_FARADS
        found.append(Decoupling(fp.reference, pad.number, ground[0].number, pad.net, farads, bulk, serves))
    return found


# --- the whole -------------------------------------------------------------------------------


def _check_names(board: BoardGeometry, given: GivenRoles) -> None:
    unknown = given.references() - {fp.reference for fp in board.footprints}
    if unknown:
        raise ValueError(f"the roles name parts the board does not have: {', '.join(sorted(unknown))}")


def derive_roles(board: BoardGeometry, *, netlist: Netlist | None = None, given: GivenRoles | None = None) -> Roles:
    """The roles of ``board``'s parts, from the board, its netlist and what the caller gives.

    Args:
        board: the board as :func:`~kicad_skill.domain.pcb.geometry.read_board` reads it.
        netlist: the board's netlist (blocks from its sheet paths, pin types the board lacks).
        given: the roles only the caller knows, and corrections to the derived ones.

    Raises:
        ValueError: ``given`` names a part the board does not have (a typo would change nothing).

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('''(kicad_pcb (footprint "TerminalBlock:TB_1x02" (layer "F.Cu") (at 5 5)
        ...   (property "Reference" "J1" (at 0 0) (layer "F.Fab"))))''')
        >>> sorted(derive_roles(board).edge_connectors)
        ['J1']
        >>> derive_roles(board, given=GivenRoles(blocks={"J1": "in"})).blocks
        {'J1': 'in'}
    """
    chosen = given or GivenRoles()
    _check_names(board, chosen)
    blocks, sources = _blocks(board, netlist, chosen)
    nets = {pad.net for fp in board.footprints for pad in fp.pads if pad.net}
    if netlist is not None:
        nets |= set(netlist.nets)
    grounds = frozenset(n for n in nets if is_ground_net(n))
    pins, notes = _supply_pins(board, netlist)
    edge = {fp.reference for fp in board.footprints if is_edge_connector(fp)}
    return Roles(
        blocks=blocks,
        block_sources=sources,
        grounds=grounds,
        supply_pins=tuple(pins),
        decoupling=tuple(_decoupling(board, pins, grounds, blocks)),
        edge_connectors=frozenset((edge | chosen.edge_connectors) - chosen.inboard_connectors),
        heat_sources=chosen.heat_sources,
        precision_analog=chosen.precision_analog,
        overhang=chosen.overhang,
        power_entry=chosen.power_entry,
        notes=tuple(notes),
    )


def decoupling_of(roles: Roles) -> dict[str, tuple[str, ...]]:
    """Each part's decoupling and bulk caps, by the part's reference; a cap never lists itself."""
    caps: dict[str, set[str]] = {}
    for cap in roles.decoupling:
        if cap.capacitor != cap.serves.reference:
            caps.setdefault(cap.serves.reference, set()).add(cap.capacitor)
    return {part: tuple(sorted(found)) for part, found in caps.items()}
