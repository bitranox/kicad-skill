"""A heat part that stays keeps its thermal vias when another part on its tab's net moves, whatever command moves it.

The tab of Q1 is on ``VOUT``, a net the router undoes and routes. The boards come with and without a routed block, and
the roles name Q1 or do not: neither may matter. The stand-in router deletes no via unless a test says so, so what is
missing here was taken by the move.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from board_fixtures import needs_cli_and_footprints
from cooled_board_fixtures import OUTSIDE
from moves_bench import MovesBench, is_cut_out, moves_bench
from proposal_fixtures import proposal_of
from role_fixtures import board, netlist_file, pad, part
from routed_block_fixtures import track

from kicad_skill.adapters.operations.board_moves import MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput, RouteAgainInput
from kicad_skill.domain.pcb.block_moves import MoveRules, parts_moved, unmoved_board
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.cooling import cooling_layout, cooling_zones, keepout_items, via_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import standing_cooling
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.thermal_vias import standing_vias
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.cooling import Cooling

_BLOCKS = {"R2": "b", "R3": "b"}
_RULES = MoveRules(caps={}, blocks=_BLOCKS, overhang=(), grounds=("GND",), via_gap=0.2)
_ROUTER = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]
_NAMED = pytest.mark.parametrize("named", [True, False], ids=["roles", "no roles"])
_COMMAND = pytest.mark.parametrize("command", ["apply-moves", "board move"])


def _uuid_part(ref: str, x: float, y: float, *pads: str) -> str:
    return part(ref, x, y, *pads).replace('(layer "F.Cu")', f'(layer "F.Cu") (uuid "{ident(ref)}")', 1)


def _layout(text: str) -> Cooling:
    (cooling,) = cooling_layout(read_board(text), ["Q1"])
    return cooling


def _hot_board(*extra: str, blocked: bool = True) -> str:
    """Q1 with its cooling copper on ``VOUT``, R2 on that net too, and R3, with R2 a routed block or not."""
    outline = '(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))'
    group = render_group(BoardGroup("block:b", ident("g"), (ident("R2"), ident("R3"), ident("x"))))
    text = board(
        _uuid_part("Q1", 20, 20, pad("1", -4, 0, "IN"), pad("2", 2, 0, "VOUT", w=5, h=5), pad("3", -4, 3, "GND")),
        _uuid_part("R2", 40, 20, pad("1", -1, 0, "VOUT"), pad("2", 1, 0, "X")),
        _uuid_part("R3", 40, 30, pad("1", -1, 0, "Y"), pad("2", 1, 0, "X")),
        OUTSIDE,
        track("x", "X", (41, 20), (41, 30), locked=blocked),
        *([group] if blocked else []),
    ).replace(outline, outline[:-1] + " (stroke (width 0.05) (type solid)) (fill no))")
    laid = [_layout(text)]
    return insert_items(text, [*keepout_items(laid), *via_items(laid), *cooling_zones(laid), *extra])


def _without_vias(text: str, count: int) -> str:
    """The board as the user leaves it who deletes the first ``count`` thermal vias."""
    for at in _layout(text).vias[:count]:
        line = next(line for line in text.splitlines() if line.startswith(f"\t(via (at {at.x:g} {at.y:g})"))
        text = text.replace(line + "\n", "")
    return text


def _standing(text: str) -> int:
    return standing_vias(_layout(text), read_board(text).vias)


def _bench(folder: Path, monkeypatch: pytest.MonkeyPatch, text: str, *, named: bool) -> MovesBench:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"X": [(41, 21, 41, 30)], "VOUT": [(24, 20, 39, 21)]}))
    bench = moves_bench(folder, monkeypatch)
    bench.pcb.write_text(text, encoding="utf-8")
    netlist_file(folder / "b.net", {**_BLOCKS, "Q1": ""})
    (folder / "roles.toml").write_text('heat_sources = ["Q1"]\n' if named else "", encoding="utf-8")
    return bench


def _move_r2(bench: MovesBench, command: str, *, named: bool) -> tuple[str, list[str]]:
    """The board after R2 went 1 mm down with ``command``, and what the outcome says of the cooling of Q1."""
    if command == "apply-moves":
        given = GivenRoles(blocks=_BLOCKS, heat_sources=frozenset({"Q1"} if named else ()))
        request = MovesRequest(moves=(PartMove("R2", shift=(0, 1)),), order=OrderRequest(given=given), keep=Keep.ALWAYS)
        outcome = apply_board_moves(bench.pcb, request, settings=bench.settings)
    else:
        files = {"netlist": str(bench.folder / "b.net"), "roles": str(bench.folder / "roles.toml")}
        again = RouteAgainInput(keep=Keep.ALWAYS, **files)
        move = FootprintMove("R2", to=(40, 21))
        outcome = move_board_footprint(bench.pcb, move=move, again=again, settings=lambda: bench.settings)
    return bench.written, [entry.reason for entry in outcome.skipped if entry.what == "cooling Q1"]


@pytest.mark.parametrize("deleted", [0, 3])
@pytest.mark.parametrize("blocked", [True, False], ids=["block", "no block"])
def test_a_move_takes_no_thermal_via_of_a_part_that_stays(*, blocked: bool, deleted: int) -> None:
    text = _without_vias(_hot_board(blocked=blocked), deleted)
    stood = _standing(text)
    assert stood == len(_layout(text).vias) - deleted > 0
    moved = parts_moved(text, [PartMove("R2", shift=(0, 1))], _RULES)
    assert (_standing(moved.text), moved.cooled) == (stood, ())
    assert _standing(unmoved_board(text, moved, ("GND",)).text) == stood


def test_other_loose_copper_of_the_tabs_net_goes_as_before() -> None:
    """A via of the net outside the cooling box, and one in it that a track ends on, are no thermal vias."""
    box = _layout(_hot_board()).box
    corner = (box.x0 + 0.4, box.y0 + 0.4)
    via = '\t(via (at {} {}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "VOUT") (uuid "{}"))\n'
    away = (box.x0 + 0.4, 2.0)
    text = _hot_board(
        via.format(45, 35, "far"), via.format(*corner, "ended-on"), track("end", "VOUT", corner, away) + "\n"
    )
    moved = parts_moved(text, [PartMove("R2", shift=(0, 1))], _RULES).text
    assert _standing(moved) == _standing(text)
    assert [name for name in ("far", "ended-on", ident("end")) if name in moved] == []


def test_a_neighbour_that_comes_close_costs_no_thermal_via_and_does_not_shift_one() -> None:
    """The layout the part would get now has a smaller box; its copper lies as it did."""
    text = _hot_board(blocked=False)
    near = parts_moved(text, [PartMove("R3", shift=(-14.5, -6.0))], _RULES).text
    assert _layout(near).box != _layout(text).box
    (kept,) = standing_cooling(near, [_layout(near)])
    assert (kept.box, set(kept.vias)) == (_layout(text).box, set(_layout(text).vias))


class TestCommands:
    pytestmark = _ROUTER

    @_COMMAND
    @_NAMED
    def test_every_thermal_via_stands_after_the_command(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, *, named: bool
    ) -> None:
        text = _hot_board()
        written, said = _move_r2(_bench(tmp_path, monkeypatch, text, named=named), command, named=named)
        assert read_board(written).footprint("R2").position.y == 21, "the premise: the move was written"
        assert (_standing(written), said) == (_standing(text), [])

    @_COMMAND
    @_NAMED
    def test_a_via_the_user_deleted_stays_deleted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, *, named: bool
    ) -> None:
        text = _without_vias(_hot_board(), 3)
        written, _ = _move_r2(_bench(tmp_path, monkeypatch, text, named=named), command, named=named)
        assert _standing(written) == _standing(text)

    @_NAMED
    def test_the_vias_the_routers_undo_takes_stand_again_before_it_routes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, named: bool
    ) -> None:
        """Without a routed block the undo of the net takes them; laid only at the end, a track may be in the way."""
        monkeypatch.setenv("FAKE_KRT_UNDO_VIAS", "1")
        text = _hot_board(blocked=False)
        bench = _bench(tmp_path, monkeypatch, text, named=named)
        written, said = _move_r2(bench, "apply-moves", named=named)
        undo, *routes = bench.runs()
        assert "--undo" in undo and routes, "the premise"
        assert [_standing(bench.given(at)) for at in range(1, len(routes) + 1)] == [_standing(text)] * len(routes)
        assert (_standing(written), said) == (_standing(text), [])

    @_NAMED
    def test_a_review_list_in_two_calls_costs_no_thermal_via(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, named: bool
    ) -> None:
        """A review writes no board here, so the boards the router was given show it, the unmoved one's among them."""
        text = _hot_board()
        bench = _bench(tmp_path, monkeypatch, text, named=named)
        first = ChangeCall(moves=(PartMoveInput(reference="R3", shift=(0, 1)),))
        proposal = proposal_of(bench.pcb, (first,), netlist=tmp_path / "b.net", roles=tmp_path / "roles.toml")
        calls = [ChangeCall(moves=(PartMoveInput(reference="R2", shift=(0, step)),)) for step in (2, -1)]
        (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes(calls))
        apply_review(proposal.folder, settings=bench.settings)
        whole = [given for given in map(bench.given, range(len(bench.runs()))) if not is_cut_out(given)]
        assert whole, "the premise: nets were routed on the whole board"
        assert {_standing(given) for given in whole} == {_standing(text)}
