"""The heat part Q1 with its cooling copper, in a routed block with R2, moved by each command that moves such a part.

``FOREIGN`` is a track of a net Q1 is not on; it lies where the cooling copper of Q1 goes when the part moves right by
``SHIFT``, and ends on a pad of its net, without which KiCad would give it the net of what it touches. The stand-in
router joins ``IN``, which the block holds, and ``OUT``, which leaves it, where Q1 stands then.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from block_fixtures import ident
from cooled_board_fixtures import OUTSIDE, R1
from moves_bench import MovesBench, moves_bench
from proposal_fixtures import proposal_of
from role_fixtures import board, netlist_file, pad, part
from routed_block_fixtures import track

from kicad_skill.adapters.operations.board_moves import MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput, RouteAgainInput
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.cooling import cooling_layout, cooling_zones, keepout_items, via_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.cooling import Cooling

SHIFT = (10, 0)
#: The commands that move a part of a routed block and route it again.
COMMANDS = ("apply-moves", "board move", "apply-review")
FOREIGN = "\n".join((track("foreign", "A", (36, 2), (36, 35)), track("foreign-end", "A", (36, 35), (39, 35))))
_BLOCKS = {"Q1": "power", "R2": "power"}


def _part(ref: str, x: float, y: float, *pads: str) -> str:
    return part(ref, x, y, *pads).replace('(layer "F.Cu")', f'(layer "F.Cu") (uuid "{ident(ref)}")', 1)


def layout(text: str) -> Cooling:
    """The whole cooling copper of Q1 where it stands on the board ``text``."""
    (cooling,) = cooling_layout(read_board(text), ["Q1"])
    return cooling


def heat_board(*extra: str) -> str:
    """The board of the module text with the ``extra`` items, Q1 at (20, 20)."""
    outline = '(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))'
    text = board(
        _part("Q1", 20, 20, pad("1", -4, 0, "IN"), pad("2", 2, 0, "GND", w=5, h=5), pad("3", -4, 3, "OUT")),
        _part("R2", 10, 20, pad("1", -1, 0, "IN2"), pad("2", 1, 0, "IN")),
        part("R4", 10, 35, pad("1", 1, 0, "OUT"), pad("2", -1, 0, "B")),
        R1,
        OUTSIDE,
        track("out", "OUT", (16, 23), (11, 35)),
        track("in", "IN", (11, 20), (16, 20), locked=True),
        render_group(BoardGroup("block:power", ident("group"), (ident("Q1"), ident("R2"), ident("in")))),
        *extra,
    ).replace(outline, outline[:-1] + " (stroke (width 0.05) (type solid)) (fill no))")
    laid = [layout(text)]
    return insert_items(text, [*keepout_items(laid), *via_items(laid), *cooling_zones(laid)])


def heat_bench(folder: Path, monkeypatch: pytest.MonkeyPatch, *extra: str) -> MovesBench:
    """The bench with :func:`heat_board`, a netlist that names the block and a roles file that names Q1."""
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"IN": [(11, 20, 26, 20)], "OUT": [(26, 23, 11, 35)]}))
    bench = moves_bench(folder, monkeypatch)
    bench.pcb.write_text(heat_board(*extra), encoding="utf-8")
    netlist_file(folder / "b.net", {**_BLOCKS, "R1": "", "R4": ""})
    (folder / "roles.toml").write_text('heat_sources = ["Q1"]\n', encoding="utf-8")
    return bench


def move_q1(bench: MovesBench, command: str, keep: Keep = Keep.ALWAYS, *, named: bool = True) -> Outcome:
    """Q1 moved by ``SHIFT`` with ``command``; apply-review only judges, and has no ``keep``.

    Unless ``named``, the roles do not say that Q1 is a heat part: only its cooling copper on the board does.
    """
    roles, netlist = bench.folder / "roles.toml", bench.folder / "b.net"
    if not named:
        roles.write_text("", encoding="utf-8")
    again = RouteAgainInput(keep=keep, netlist=str(netlist), roles=str(roles))
    if command == "apply-moves":
        order = OrderRequest(given=GivenRoles(blocks=_BLOCKS, heat_sources=frozenset({"Q1"} if named else ())))
        request = MovesRequest(moves=(PartMove("Q1", shift=SHIFT),), order=order, keep=keep)
        return apply_board_moves(bench.pcb, request, settings=bench.settings)
    if command == "board move":
        move = FootprintMove("Q1", to=(20 + SHIFT[0], 20 + SHIFT[1]))
        return move_board_footprint(bench.pcb, move=move, again=again, settings=lambda: bench.settings)
    first = ChangeCall(moves=(PartMoveInput(reference="R1", shift=(0, -1)),))
    proposal = proposal_of(bench.pcb, (first,), netlist=netlist, roles=roles)
    edited = ChangeCall(moves=(PartMoveInput(reference="Q1", shift=SHIFT),))
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes((edited,)))
    return apply_review(proposal.folder, settings=bench.settings)
