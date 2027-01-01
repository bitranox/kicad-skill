"""How wide each net of a redrawn board should be, and how wide it is drawn at first.

A supply net should have the largest of its role's width, its class's and its widest piece today. Where nothing that
wide gets through, the whole net is drawn as wide as its tightest passage lets it, and
:mod:`kicad_skill.domain.pcb.redraw_necks` widens the pieces that have the room.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.entry_chain import entry_chains
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.routing.raw_names import board_names
from kicad_skill.domain.routing.steer import net_class_sizes

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.redraw_problem import RedrawProblem
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.pcb.widen_tracks import WidthCaps

__all__ = [
    "ENTRY_CHAIN_WIDTH",
    "ENTRY_SUPPLY_WIDTH",
    "OTHER_SUPPLY_WIDTH",
    "WIDTH_GRID",
    "SupplyWidth",
    "drawn_widths",
    "on_width_grid",
    "supply_widths",
]

#: What the nets between the power connector and the supply it feeds should have, mm.
ENTRY_CHAIN_WIDTH = 1.2
#: What the supply net an entry chain ends at should have, mm.
ENTRY_SUPPLY_WIDTH = 1.0
#: What every other supply net should have, mm.
OTHER_SUPPLY_WIDTH = 0.6

#: Widths that follow from the room are written on this grid, mm, rounded down.
WIDTH_GRID = 0.05
_ROUNDING = 1e-6
_DIGITS = 6


@dataclass(frozen=True)
class SupplyWidth:
    """The widths of a supply net, mm.

    Attributes:
        wanted: what it should have where there is room.
        narrow: what it is drawn at when the nets get into each other's way: its class's, else what is wanted.
    """

    wanted: float
    narrow: float


def supply_widths(
    text: str, project: str | None, *, roles: Roles | None = None, caps: WidthCaps
) -> dict[str, SupplyWidth]:
    """What each supply net of the board ``text`` should have, by its name as KiCad shows it.

    Supply nets are those on the supply pins of ``roles`` and the nets of the entry chains, and no other.

    Args:
        text: the board with its tracks of today.
        project: the ``.kicad_pro`` text, for the net classes.
        roles: the board's roles; derived from the board when not given.
        caps: the widest a net may become.

    Raises:
        BoardFileError, BoardGeometryError: the text is not a whole board.
    """
    board = read_board(text)
    roles = roles or derive_roles(board)
    usual = dict.fromkeys({pin.net for pin in roles.supply_pins} - roles.grounds, OTHER_SUPPLY_WIDTH)
    for chain in entry_chains(board, roles):
        usual |= {chain.supply: ENTRY_SUPPLY_WIDTH} | dict.fromkeys(chain.nets, ENTRY_CHAIN_WIDTH)
    raw = {shown: name for name, shown in board_names(text).items()}
    today: dict[str, float] = {}
    for track in board.tracks:
        today[track.net] = max(today.get(track.net, 0.0), track.width)
    widths: dict[str, SupplyWidth] = {}
    for net, role in sorted(usual.items()):
        named = net_class_sizes(project, raw.get(net, net)).track
        wanted = min(caps.of(net), max(role, named or 0.0, today.get(net, 0.0)))
        widths[net] = SupplyWidth(wanted, min(wanted, named or wanted))
    return widths


def drawn_widths(problem: RedrawProblem, widest: Sequence[float]) -> dict[str, float]:
    """The width each net of ``problem`` can be drawn at: its own there, or less where nothing that wide gets through.

    Args:
        problem: the board to draw, each net at the width it should have.
        widest: the widest track each of its nets has a way for, as the engine tells it, in their order. A net without
            any way keeps its width: no width would give it one.
    """
    fits = (on_width_grid(width - problem.grid.step) for width in widest)
    return {
        net.name: min(net.width, fit) if fit > 0 else net.width for net, fit in zip(problem.nets, fits, strict=True)
    }


def on_width_grid(width: float) -> float:
    """``width`` rounded down to the grid widths are written on.

    Example:
        >>> on_width_grid(1.168), on_width_grid(0.3), on_width_grid(-0.02)
        (1.15, 0.3, 0.0)
    """
    return max(0.0, round(math.floor(width / WIDTH_GRID + _ROUNDING) * WIDTH_GRID, _DIGITS))
