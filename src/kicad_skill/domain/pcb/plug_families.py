"""The families of what a plug or a finger goes into, and the room each needs beside itself: one table, one row each.

A room is measured from courtyard to courtyard, along the part's long sides and at its short ends. It is the sum of two
figures of unlike worth, and the table keeps them apart:

* the **reach**: how far the plug or its latch stands out past the courtyard. It comes from makers' drawings, read or
  computed; where none was found the row says so and the reach is 0.
* the **margin**: what fingers or a tool need on top. No maker gives such a figure for a board, so every margin is an
  estimate.

What is a connector at all is answered by :mod:`~kicad_skill.domain.pcb.connectors`; this module only tells which kind.
No board file holds the height of a part, so :func:`is_low` goes by the footprint's name and takes for tall what it does
not know.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple

from kicad_skill.domain.pcb.connectors import holds_no_plug, is_looked_for, leading_letters, takes_a_plug
from kicad_skill.domain.pcb.lint_support import is_hole, is_net_tie
from kicad_skill.domain.pcb.roles import is_ic

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.geometry import FootprintView

__all__ = ["PLUG_FAMILIES", "PlugFamily", "Reach", "is_low", "is_plugged_or_set", "needs_plug_room", "plug_family"]


class Reach(NamedTuple):
    """The room at one kind of side, mm, as what it is made of."""

    reach: float  # past the courtyard: from a drawing, or 0
    margin: float  # for fingers or a tool: an estimate

    @property
    def room(self) -> float:
        """What to keep free, mm."""
        return round(self.reach + self.margin, 3)


@dataclass(frozen=True)
class PlugFamily:
    """One row of the table.

    Attributes:
        name: what the answers call it.
        told_by: how a part is known to be one, in words.
        sides: the room along its long sides.
        ends: the room at its short ends.
        source: where the reach comes from.
        over_low: its plug passes over a low neighbour. ``False`` where a latch or lever swings beside the part and no
            source tells how high above the board.
        pattern: what its footprint's id matches; ``None`` when only the reference tells it.

    Raises:
        ValueError: a room of 0. A part whose plug needs no room is in no family.
    """

    name: str
    told_by: str
    sides: Reach
    ends: Reach
    source: str
    over_low: bool = True
    pattern: re.Pattern[str] | None = None

    def __post_init__(self) -> None:
        """Refuse a row that would ask for room on two of the four sides only."""
        if min(self.sides.room, self.ends.room) <= 0:
            raise ValueError(f"{self.name}: a family needs room at its sides and at its ends")


def _told(name: str = "", *, library: str = "", then: str = "") -> re.Pattern[str]:
    """A footprint whose name begins with ``name``, or whose library's does with ``library``; then comes ``then``.

    The library tells where KiCad names the footprints after a maker only.
    """
    starts = ([rf"(?:^|:)(?:{name})"] if name else []) + ([rf"^(?:{library})[^:]*:"] if library else [])
    return re.compile(f"(?:{'|'.join(starts)}){then}", re.IGNORECASE)


_NONE_FOUND: Final = "no drawing found, the whole room is an estimate"
_INSIDE: Final = "makers' drawings: the plug stays within the courtyard"
_WIRE_LIBRARIES: Final = "Connector_(JST|Molex|Stocko|Hirose|Harwin|TE-Connectivity|Wuerth|JAE)(?=:)"
_LYING: Final = ".*_Horizontal"
_UPRIGHT: Final = ".*_Vertical"

#: The first row that matches holds.
_TOLD_BY_FOOTPRINT: Final = (
    PlugFamily(
        "Tag-Connect",
        "`Tag-Connect_*`",
        Reach(0, 2.0),
        Reach(0, 2.0),
        "the maker asks for finger room, no figure read",
        pattern=_told("Tag-Connect"),
    ),
    PlugFamily(
        "IDC, latches drawn open",
        "`IDC-Header_*_Latch6.5mm_*`, `9.5mm`, `12.0mm`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "the courtyard holds the open latch",
        pattern=_told(r"IDC.*_Latch\d"),
    ),
    PlugFamily(
        "IDC, latches drawn shut",
        "`IDC-Header_*_Latch_*`, `*Ejector*`",
        Reach(0, 1.0),
        Reach(11.5, 0.5),
        "a table of latch lengths: the longest one, opened",
        over_low=False,
        pattern=_told("IDC", library="Connector_IDC", then=".*(_Latch_|Ejector)"),
    ),
    PlugFamily(
        "IDC box without latches",
        "other `IDC-*`, `BoxHeader*`",
        Reach(0, 1.5),
        Reach(0, 1.5),
        _INSIDE,
        pattern=_told("IDC|Box_?Header", library="Connector_IDC"),
    ),
    PlugFamily(
        "JST VH, upright",
        "`JST_VH_*_Vertical`",
        Reach(1.5, 1.5),
        Reach(0, 1.0),
        "computed from the catalogue: the housing at its latch",
        over_low=False,
        pattern=_told("JST_VH_", then=_UPRIGHT),
    ),
    PlugFamily(
        "Molex Micro-Fit, Nano-Fit, upright",
        "`Molex_Micro-Fit*_Vertical`, `Molex_Nano-Fit*_Vertical`",
        Reach(1.4, 1.6),
        Reach(0, 1.0),
        "computed from the drawing: housing and latch",
        over_low=False,
        pattern=_told("Molex_(Micro|Nano)-Fit", then=_UPRIGHT),
    ),
    PlugFamily(
        "Molex Mini-Fit, Mega-Fit, Ultra-Fit, upright",
        "`Molex_Mini-Fit*_Vertical`, `Mega-Fit`, `Ultra-Fit`",
        Reach(2.5, 1.5),
        Reach(0, 1.0),
        "housing from the drawing, its latch scaled off it",
        over_low=False,
        pattern=_told("Molex_(Mini|Mega|Ultra)-Fit", then=_UPRIGHT),
    ),
    PlugFamily(
        "FFC, FPC",
        "library `Connector_FFC-FPC`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "makers' drawings: the open lever stays within the courtyard",
        pattern=_told(library="Connector_FFC-FPC"),
    ),
    PlugFamily(
        "wire housing, plugged from the side",
        "`JST_*_Horizontal`, `Molex_*_Horizontal`, the other wire-to-board libraries",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "makers' drawings: the plug lies in front",
        pattern=_told("(JST|Molex)_", library=_WIRE_LIBRARIES, then=_LYING),
    ),
    PlugFamily(
        "wire housing, plugged from above",
        "other `JST_*` (PH, XH, ZH, GH, SH, EH), `Molex_*` (KK, PicoBlade), the other wire-to-board libraries",
        Reach(0, 1.5),
        Reach(0, 1.5),
        "makers' drawings: the plug stays within the courtyard; none read for EH, PicoBlade",
        pattern=_told("(JST|Molex)_", library=_WIRE_LIBRARIES),
    ),
    PlugFamily(
        "pluggable terminal 5 mm (MSTB), upright",
        "`PhoenixContact_MSTB*_Vertical`, `GMSTB*`",
        Reach(5.9, 1.1),
        Reach(0, 1.0),
        "computed from the drawings; at which long side is not known",
        pattern=_told("PhoenixContact_G?MSTB", library="Connector_Phoenix_G?MSTB", then=_UPRIGHT),
    ),
    PlugFamily(
        "pluggable terminal 3.5 mm (MC), upright",
        "`PhoenixContact_MC*_Vertical`, `Wago_734*_Vertical`",
        Reach(3.4, 1.1),
        Reach(0, 1.0),
        "computed from the drawings of MC; carried over to Wago",
        pattern=_told("PhoenixContact_MC|Wago_734", library="Connector_(Phoenix_MC|Wago)", then=_UPRIGHT),
    ),
    PlugFamily(
        "pluggable terminal, plugged from the side",
        "`PhoenixContact_MSTB*_Horizontal`, `MC*`, `Wago_734*`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "makers' drawings: the plug lies in front",
        pattern=_told("PhoenixContact_(G?MSTB|MC)|Wago_734", library="Connector_(Phoenix_(G?MSTB|MC)|Wago)"),
    ),
    PlugFamily(
        "screw or spring terminal",
        "`TerminalBlock_*`, library `TerminalBlock*`",
        Reach(0, 1.5),
        Reach(0, 1.0),
        "nothing is plugged, the tool comes from above; the names of the pins stand at the sides",
        pattern=_told("Terminal", library="TerminalBlock|Connector_Phoenix_SPT"),
    ),
    PlugFamily(
        "pin header lying down",
        "`PinHeader_*_Horizontal`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "the plug lies in front",
        pattern=_told("Pin_?Header", then=".*_(Horizontal|Angled)"),
    ),
    PlugFamily(
        "pin header, two rows or more",
        "`PinHeader_2x*`",
        Reach(0, 1.5),
        Reach(1.8, 0.7),
        "computed from the drawing of a ribbon cable socket on bare pins",
        pattern=_told("Pin_?Header", then=r".*_0?[2-9]x\d"),
    ),
    PlugFamily(
        "pin header, one row; jumper",
        "other `PinHeader_*`, `Jumper_*`",
        Reach(0, 1.5),
        Reach(0, 1.5),
        "drawing of a shunt: it covers the header's body; none read for a crimp housing",
        pattern=_told("Pin_?Header|Jumper"),
    ),
    PlugFamily(
        "pin socket",
        "`PinSocket_*`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        _NONE_FOUND,
        pattern=_told("Pin_?Socket"),
    ),
    PlugFamily(
        "USB C, Micro, Mini",
        "`USB_C_*`, `USB_Micro*`, `USB_Mini*`, `USB3_Micro*`",
        Reach(1.0, 1.2),
        Reach(1.0, 1.2),
        "drawings of the plugs; with the margin it is the distance the USB-C specification sets between two plugs",
        pattern=_told("USB3?_?(C|Micro|Mini)"),
    ),
    PlugFamily(
        "USB A, B",
        "other `USB*`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "drawing of plug A: within the courtyard; none found for B",
        pattern=_told("USB", library="Connector_USB"),
    ),
    PlugFamily(
        "RJ11, RJ45",
        "`RJ*`",
        Reach(0, 1.5),
        Reach(0, 1.5),
        _NONE_FOUND,
        pattern=_told(r"RJ\d", library="Connector_RJ"),
    ),
    PlugFamily(
        "barrel jack",
        "`BarrelJack_*`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "drawing: the plug is narrower than the courtyard",
        pattern=_told("BarrelJack", library="Connector_BarrelJack"),
    ),
    PlugFamily(
        "D-Sub, upright",
        "`DSUB-*_Vertical*`",
        Reach(1.4, 1.1),
        Reach(0.5, 1.0),
        "computed from the drawings of two hoods",
        pattern=_told("D-?SUB", library="Connector_Dsub", then=_UPRIGHT),
    ),
    PlugFamily(
        "D-Sub lying down",
        "other `DSUB-*`",
        Reach(0, 1.5),
        Reach(0.5, 1.0),
        "computed from the drawings of two hoods",
        pattern=_told("D-?SUB", library="Connector_Dsub"),
    ),
    PlugFamily(
        "SMA",
        "`SMA_*`",
        Reach(0.3, 5.7),
        Reach(0.3, 5.7),
        "drawing of the nut; none found for the spanner",
        pattern=_told("(?=SMA_)", library="Connector_Coaxial", then=".*SMA"),
    ),
    PlugFamily("BNC", "`BNC_*`", Reach(0, 5.0), Reach(0, 5.0), _NONE_FOUND, pattern=_told("BNC_")),
    PlugFamily(
        "small coaxial (MMCX, U.FL)",
        "library `Connector_Coaxial`",
        Reach(0, 1.5),
        Reach(0, 1.5),
        _NONE_FOUND,
        pattern=_told(library="Connector_Coaxial"),
    ),
    PlugFamily(
        "audio jack",
        "library `Connector_Audio`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        _NONE_FOUND,
        pattern=_told(library="Connector_Audio"),
    ),
    PlugFamily(
        "card slot",
        "library `Connector_Card`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "drawing: the card stands out in front only",
        pattern=_told(library="Connector_Card"),
    ),
    PlugFamily(
        "DIP, slide or lever switch",
        "`SW_DIP_*`, `SW_Slide*`, `SW_SPDT*`, `SW_DPDT*`, `SW_SP3T*`, `SW_Lever*`",
        Reach(0, 1.0),
        Reach(0, 1.0),
        "a tip from above",
        pattern=_told(
            "(?=SW_|DIP_?S)",
            library="Button_Switch",
            then=r".*(DIP|Slide|SPDT|DPDT|SP3T|Lever|CAS-|_SH-\d|EG\d+_)",
        ),
    ),
    PlugFamily(
        "push button",
        "other `SW_*`, library `Button_Switch*`",
        Reach(0, 3.0),
        Reach(0, 3.0),
        "a fingertip",
        pattern=_told("SW_", library="Button_Switch"),
    ),
)
_SET_BY_REFERENCE: Final = PlugFamily(
    "jumper or switch, told by its reference",
    "`JP` or `SW`, and no name above",
    Reach(0, 1.5),
    Reach(0, 1.5),
    "its type is not known",
)
_UNKNOWN: Final = PlugFamily(
    "connector of unknown type",
    "any other connector, own libraries too",
    Reach(0, 2.0),
    Reach(0, 2.0),
    "its type is not known",
)

#: Every row, in the order in which they are asked.
PLUG_FAMILIES: Final = (*_TOLD_BY_FOOTPRINT, _SET_BY_REFERENCE, _UNKNOWN)

_JUMPER_OR_SWITCH: Final = frozenset({"JP", "SW"})
#: Told by a connector's or a switch's footprint, yet a wire is soldered in or a magnet works it.
_NOTHING_PLUGGED: Final = _told(
    "SolderWire|SpringContact|(?=SW_.*REED)", library="Connector_(Wire|Pin)(?=:)|(?=Button_Switch[^:]*:.*REED)"
)
#: Chips up to 1210, and the flat packages of small diodes and transistors.
_LOW: Final = _told(
    r"((R|C|L|D|LED)_(01005|0201|0402|0603|0805|1206|1210)(_|$)"
    r"|D_(SOD-(110|123|128|323|523|882|923)|SC-80)"
    r"|T?SOT-23(?!\d)|SOT-(89|143|323|343|353|363|416|523|543|553|563|583|666|723|883|886)(?!\d)|SC-(59|70|82)(?!\d))"
)


def plug_family(footprint: FootprintView) -> PlugFamily | None:
    """What kind of plug, wire or finger goes into it; ``None`` when nothing does, so that it needs no room.

    Example:
        >>> from types import SimpleNamespace as F
        >>> def of(reference, fp_id):
        ...     found = plug_family(F(reference=reference, fp_id=fp_id, pads=(), attributes=()))
        ...     return found and (found.name, found.sides.room, found.ends.room)
        >>> of("J1", "Own:IDC-Header_2x05_P2.54mm_Latch_Vertical")
        ('IDC, latches drawn shut', 1.0, 12.0)
        >>> of("J2", "Own:Something"), of("R1", "Resistor_SMD:R_0805_2012Metric")
        (('connector of unknown type', 2.0, 2.0), None)
    """
    if not is_plugged_or_set(footprint) or _NOTHING_PLUGGED.search(footprint.fp_id):
        return None
    for family in _TOLD_BY_FOOTPRINT:
        if family.pattern is not None and family.pattern.search(footprint.fp_id):
            return family
    return _SET_BY_REFERENCE if leading_letters(footprint) in _JUMPER_OR_SWITCH else _UNKNOWN


def needs_plug_room(footprint: FootprintView) -> bool:
    """Something is plugged into it or a finger reaches for it, so it stands in the table."""
    return plug_family(footprint) is not None


def is_plugged_or_set(footprint: FootprintView) -> bool:
    """It is a connector, a jumper or a switch, a soldered wire or a reed relay included."""
    if is_hole(footprint) or is_net_tie(footprint) or is_ic(footprint.reference) or holds_no_plug(footprint):
        return False
    return is_looked_for(footprint) or takes_a_plug(footprint)


def is_low(footprint: FootprintView) -> bool:
    """A flat part, under about 2 mm by the name of its footprint, so that a plug beside it passes over it.

    Example:
        >>> from types import SimpleNamespace as F
        >>> names = ("R_0805_2012Metric", "SOT-23-5", "SOT-223-3_TabPin2", "CP_Elec_5x5.3", "D_SOD-123")
        >>> [is_low(F(fp_id=f"Own:{name}")) for name in names]
        [True, True, False, False, True]
    """
    return bool(_LOW.search(footprint.fp_id))
