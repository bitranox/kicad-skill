"""The ring board with one routed block, for the tests that run KiCad: ``mcu`` holds R2 and a locked track of ``A``.

The track touches no pad, so nothing but the group speaks for it. R1 is on ``A`` too and in no block.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from block_fixtures import ident
from board_fixtures import ring_board
from test_board_draw_kicad import NETS

from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, ZoneShape, insert_items, zone_item

if TYPE_CHECKING:
    from pathlib import Path

#: The block's track.
HELD = ident("held")


def ring_track(name: str, y: float, *, net: str = "A", locked: bool = True) -> str:
    """A 5 mm track at height ``y``, away from every part, with the UUID ``name``."""
    lock = " (locked yes)" if locked else ""
    return f'\t(segment (start 10 {y}) (end 15 {y}) (width 0.3){lock} (layer "F.Cu") (net "{net}") (uuid "{name}"))\n'


def held_ring(path: Path, *copper: str, members: tuple[str, ...] = (HELD,), nets: dict[str, str] | None = None) -> Path:
    """The board of the module text with ``copper`` beside; ``members`` are the block's besides R2."""
    named = {pin: (nets or {}).get(net, net) for pin, net in NETS.items()}
    board = ring_board(path, nets=named)
    text = board.read_text(encoding="utf-8")
    part = next(fp.uuid for fp in read_board(text).footprints if fp.reference == "R2")
    group = render_group(BoardGroup("block:mcu", ident("group"), (part, *members)))
    held = ring_track(HELD, 45, net=(nets or {}).get("A", "A"))
    board.write_text(insert_items(text, [held, *copper, group]), encoding="utf-8")
    return board


def poured(board: Path) -> Path:
    """``board``, a ring board, with a pour of ``GND`` over the whole of each outer layer."""
    area = ZoneShape(Box(1, 1, 59, 49).polygon())
    pours = [zone_item("GND", layer, area, name="pour GND") for layer in COPPER_LAYERS]
    board.write_text(insert_items(board.read_text(encoding="utf-8"), pours), encoding="utf-8")
    return board


def in_block(board: Path) -> set[str]:
    """What the one block group of ``board`` holds."""
    (group,) = board_groups(board.read_text(encoding="utf-8"))
    return set(group.members)


def locked_copper(board: Path) -> set[str]:
    """The locked tracks and vias of ``board``."""
    return {item.uuid for item in copper_items(board.read_text(encoding="utf-8")) if item.locked}
