"""What is a connector on a board: the one answer every command builds on.

Told by the letters its reference begins with, or by its footprint:

* ``J`` and ``CN`` stand for a connector and for nothing else, whatever the footprint;
* ``P``, ``S``, ``CON`` and ``X`` have other uses too (``X`` is a crystal), so they count only together with a
  connector's footprint, a pin header included;
* any other reference (``TB1``, ``KL1``) counts when the footprint takes a wire or a plug from outside the board, unless
  its letters name another kind of part, such as a module ``U1`` or a jumper ``JP1``.

:func:`is_edge_connector` and :func:`is_looked_for` ask more of the same answer, and so does
:func:`~kicad_skill.domain.pcb.plug_families.plug_family`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from kicad_skill.domain.pcb.lint_support import is_hole, is_net_tie

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.geometry import FootprintView

__all__ = ["holds_no_plug", "is_connector", "is_edge_connector", "is_looked_for", "leading_letters", "takes_a_plug"]

_LETTERS: Final = re.compile(r"[A-Za-z]+")
_ALWAYS: Final = frozenset({"J", "CN"})
_WITH_ITS_FOOTPRINT: Final = frozenset({"P", "S", "CON", "X"})
_OTHER_PARTS: Final = frozenset({"C", "D", "F", "FB", "IC", "JP", "L", "LED", "Q", "R", "RV", "SW", "TP", "U"})
_TEST_POINT_LETTERS: Final = "TP"
_SET_BY_HAND: Final = frozenset({"JP", "SW"})
#: KiCad's own libraries of connectors: most of their footprints are named after a maker only.
_LIBRARY: Final = re.compile(r"Connector|TerminalBlock", re.IGNORECASE)
#: Matched where the name begins: further on the words name a detail (a choke "0603USB").
_NAME: Final = re.compile(
    r"Pin_?Header|Pin_?Socket|IDC|Box_?Header|JST|Molex|Connector|Terminal|D-?SUB|USB", re.IGNORECASE
)
_SWITCH_LIBRARY: Final = re.compile(r"Button_Switch", re.IGNORECASE)
_SWITCH_NAME: Final = re.compile(r"Jumper|SW_|(DIP_?)?Switch", re.IGNORECASE)
_INBOARD: Final = re.compile(r"Pin_?Header|Pin_?Socket|IDC|Box_?Header|TestPoint", re.IGNORECASE)
_TEST_POINT: Final = re.compile(r"TestPoint", re.IGNORECASE)
_NO_PLUG: Final = re.compile(r"SolderJumper|TestPoint", re.IGNORECASE)


def is_connector(fp: FootprintView) -> bool:
    """A connector, inside the board or at its edge.

    Example:
        >>> from types import SimpleNamespace as F
        >>> block, crystal = "TerminalBlock:TerminalBlock_1x02_P5.00mm", "Crystal:Crystal_HC49-4H_Vertical"
        >>> [is_connector(F(reference=ref, fp_id=block)) for ref in ("J1", "CN1", "X1", "TB1", "U1")]
        [True, True, True, True, False]
        >>> is_connector(F(reference="X1", fp_id=crystal)), is_connector(F(reference="JP1", fp_id="PinHeader_1x02"))
        (False, False)
    """
    letters = leading_letters(fp)
    if letters in _ALWAYS:
        return True
    if letters in _OTHER_PARTS or not _has_connector_footprint(fp):
        return False
    return letters in _WITH_ITS_FOOTPRINT or not _INBOARD.search(fp.fp_id)


def is_edge_connector(fp: FootprintView) -> bool:
    """A connector (:func:`is_connector`) whose footprint takes a wire from outside the board.

    Example:
        >>> from types import SimpleNamespace as F
        >>> is_edge_connector(F(reference="X1", fp_id="TerminalBlock:TerminalBlock_1x02_P5.00mm"))
        True
        >>> is_edge_connector(F(reference="J5", fp_id="Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm"))
        False
    """
    return is_connector(fp) and not _INBOARD.search(fp.fp_id)


def is_looked_for(fp: FootprintView) -> bool:
    """A part a person plugs something into or sets, and so looks for by its label: a connector, jumper or switch.

    Example:
        >>> from types import SimpleNamespace as F
        >>> [ref for ref in ("J1", "JP2", "SW3", "R4", "U5") if is_looked_for(F(reference=ref, fp_id="Lib:X"))]
        ['J1', 'JP2', 'SW3']
    """
    if is_connector(fp) or leading_letters(fp) in _SET_BY_HAND:
        return True
    return bool(_SWITCH_NAME.match(_name(fp)) or _SWITCH_LIBRARY.match(fp.fp_id))


def takes_a_plug(fp: FootprintView) -> bool:
    """Its footprint is a connector's, a pin header or a socket, whatever its reference: a plug or a wire goes there.

    Example:
        >>> from types import SimpleNamespace as F
        >>> header = "Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm"
        >>> [takes_a_plug(F(reference=ref, fp_id=header)) for ref in ("J5", "ISP1", "TP1")]
        [True, True, False]
    """
    return leading_letters(fp) != _TEST_POINT_LETTERS and _has_connector_footprint(fp)


def holds_no_plug(fp: FootprintView) -> bool:
    """A solder jumper or a test point: copper on the board, onto which nothing is plugged."""
    return bool(_NO_PLUG.search(_name(fp)))


def leading_letters(fp: FootprintView) -> str:
    """The letters its reference begins with; ``""`` when it begins with none."""
    found = _LETTERS.match(fp.reference)
    return found[0] if found else ""


def _has_connector_footprint(fp: FootprintView) -> bool:
    if is_hole(fp) or is_net_tie(fp) or _TEST_POINT.search(fp.fp_id):
        return False
    return bool(_NAME.match(_name(fp)) or _LIBRARY.match(fp.fp_id))


def _name(fp: FootprintView) -> str:
    return fp.fp_id.rpartition(":")[2]
