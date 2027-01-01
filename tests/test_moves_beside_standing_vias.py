"""Moves beside vias that hold their place: the thermal vias of a heat part that stays, and locked ground vias.

Q1 stands at (22, 27) on the two-block board (:mod:`routed_block_fixtures`) with its cooling copper laid; its thermal
vias are those of the layout. R9, in no block, and R2, of block ``left``, both have a signal pad 1 mm left of their
centre, so either comes from the right with that pad first. The other vias are the tests' own.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ground_via, grouped_part, ident
from board_fixtures import needs_cli_and_footprints
from moves_bench import MovesBench, moves_bench
from proposal_fixtures import proposal_of
from role_fixtures import netlist_file, pad, part
from routed_block_fixtures import group, outlined_blocks_board, via
from test_pcb_screw_rings import hole_pad

from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData
from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.adapters.operations.placement import BlockPartMoveData, move_board_footprint
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, apply_review
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput, RouteAgainInput
from kicad_skill.domain.pcb.block_moves import MoveRules, move_on_board, parts_moved, settled, vias_under
from kicad_skill.domain.pcb.cooling import cooling_layout, cooling_zones, keepout_items, via_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.thermal_vias import standing_vias
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.cooling import Cooling

RULES = MoveRules(caps={}, blocks=BLOCKS, overhang=(), grounds=("GND",), via_gap=0.2)
_R9 = (8, 30)
_R2 = (10, 14)
#: What a pad comes to lie on, and how near one that does not touch may come: exactly the clearance is enough.
_NEAR = [
    pytest.param(-0.5, "lies on", id="on it"),
    pytest.param(0.15, "lies nearer than 0.2 mm to", id="nearer than the clearance"),
    pytest.param(0.2, "", id="at the clearance"),
    pytest.param(0.25, "", id="further away"),
]


def _bare(*extra: str, tab: str = "GND", pads: tuple[str, str] = ("S", "S")) -> str:
    q1 = grouped_part("Q1", 22, 27, pad("1", -4, 0, "IN"), pad("2", 2, 0, tab, w=5, h=5))
    return outlined_blocks_board(
        q1, grouped_part("R9", *_R9, pad("1", -1, 0, pads[0]), pad("2", 1, 0, pads[1])), *extra
    )


def _cooling(tab: str = "GND") -> Cooling:
    (cooling,) = cooling_layout(read_board(_bare(tab=tab)), ["Q1"])
    return cooling


def _hot(*extra: str, tab: str = "GND", pads: tuple[str, str] = ("S", "S")) -> str:
    laid = [_cooling(tab)]
    return insert_items(
        _bare(*extra, tab=tab, pads=pads), [*keepout_items(laid), *via_items(laid), *cooling_zones(laid)]
    )


def _outermost() -> Point:
    """The thermal via furthest to the right."""
    return max(_cooling().vias, key=lambda at: (at.x, at.y))


def _beside(at: Point, gap: float, start: tuple[float, float]) -> tuple[float, float]:
    """The shift that puts pad 1 of a part from ``start`` to ``gap`` mm right of the 0.6 mm via ``at``."""
    return (round(at.x + 0.3 + gap + 1.5 - start[0], 4), round(at.y - start[1], 4))


def _standing(text: str, tab: str = "GND") -> int:
    return standing_vias(_cooling(tab), read_board(text).vias)


_ALL = len(_cooling().vias)


def _with_router(tests: type) -> type:
    """Tests that need KiCad and the stand-in router, whose build links this interpreter by a POSIX symlink."""
    for mark in (*needs_cli_and_footprints, pytest.mark.os_posix):
        tests = mark(tests)
    return tests


@pytest.mark.parametrize(("ref", "start"), [("R9", _R9), ("R2", _R2)], ids=["in no block", "of a block"])
@pytest.mark.parametrize(("gap", "says"), _NEAR)
def test_a_pad_on_or_too_near_a_thermal_via_of_a_part_that_stays_does_not_fit(
    ref: str, start: tuple[float, float], gap: float, says: str
) -> None:
    at = _outermost()
    moved = move_on_board(_hot(), [PartMove(ref, shift=_beside(at, gap, start))], RULES)
    assert moved.misfits == ()
    clause = f"{ref}.1 {says} a thermal via of Q1 at ({at.x:g}, {at.y:g})"
    assert (clause in [misfit.message for misfit in moved.copper_misfits]) is bool(says)
    assert bool(moved.copper_misfits) is bool(says)
    assert (moved.vias, _standing(moved.text)) == ((), _ALL)


def test_a_tab_on_a_net_that_is_no_ground_keeps_its_vias_too() -> None:
    at = _outermost()
    moved = move_on_board(_hot(tab="VOUT"), [PartMove("R9", shift=_beside(at, 0.15, _R9))], RULES)
    said = [misfit.message for misfit in moved.copper_misfits]
    assert f"R9.1 lies nearer than 0.2 mm to a thermal via of Q1 at ({at.x:g}, {at.y:g})" in said


def test_a_pad_on_the_net_of_the_tab_joins_the_via() -> None:
    text = _hot(pads=("GND", "GND"))
    moved = move_on_board(text, [PartMove("R9", shift=_beside(_outermost(), -0.5, _R9))], RULES)
    assert (moved.copper_misfits, _standing(moved.text)) == ((), _ALL)


def test_a_hole_on_a_thermal_via_of_a_part_that_stays_takes_and_names_none() -> None:
    """The hole is on the net of the tab, so its pad joins the via and only the two holes are too near."""
    pin = part("J1", 40, 30, hole_pad(size=1.6, drill="0.8", plated=True, net="GND", number="1"))
    at = _outermost()
    moved = move_on_board(_hot(pin), [PartMove("J1", shift=(round(at.x - 40, 4), round(at.y - 30, 4)))], RULES)
    assert (moved.vias, _standing(moved.text)) == ((), _ALL)
    assert vias_under(moved.text, ["J1"], via_gap=0.2, hole_gaps=RULES.hole_gaps) == ()


@pytest.mark.parametrize(
    ("classes", "fits"), [((("Mains", 0.6),), True), ((("Mains", 0.6), ("Signal", 0.4)), False)], ids=["other", "own"]
)
def test_the_clearance_of_the_two_nets_counts_not_the_largest_of_the_project(
    classes: tuple[tuple[str, float], ...], *, fits: bool
) -> None:
    """0.3 mm away, with ``Mains`` for a net neither is on, and ``Signal`` for the pad's."""
    clearances = NetClearances(classes=classes, patterns=(("Mains", "L1"), ("Signal", "S")))
    rules = replace(RULES, via_gap=0.6, clearances=clearances)
    moved = move_on_board(_hot(), [PartMove("R9", shift=_beside(_outermost(), 0.3, _R9))], rules)
    assert (not moved.copper_misfits, moved.vias, _standing(moved.text)) == (fits, (), _ALL)


def test_a_touch_is_found_where_the_project_asks_for_no_clearance() -> None:
    rules = replace(RULES, clearances=NetClearances(default=0.0, minimum=0.0))
    moved = move_on_board(_hot(), [PartMove("R9", shift=_beside(_outermost(), 0, _R9))], rules)
    assert [" lies on " in misfit.message for misfit in moved.copper_misfits] == [True]


@pytest.mark.parametrize(("gap", "says"), _NEAR)
def test_the_copper_of_a_carried_block_does_not_fit_there_either(gap: float, says: str) -> None:
    """The via of ``left`` at (8, 12) is its copper furthest to the left."""
    at = _outermost()
    shift = (round(at.x + 0.6 + gap - 8, 4), round(at.y - 12, 4))
    moved = move_on_board(_hot(), [BlockMove(block="left", shift=shift)], RULES)
    assert (moved.carried, moved.misfits, moved.vias) == (("left",), (), ())
    said = [misfit.message for misfit in moved.copper_misfits]
    clause = f"the via of net A at ({8 + shift[0]:g}, {at.y:g}) {says} a thermal via of Q1 at ({at.x:g}, {at.y:g})"
    assert (said.count(clause), bool(said)) == (int(bool(says)), bool(says))
    assert not [one for one in said if "the via of net GND" in one], "each via is named once, as the heat part's"
    assert _standing(moved.text) == _ALL


def test_a_track_of_a_carried_block_does_not_fit_on_a_thermal_via() -> None:
    at = _outermost()
    moved = move_on_board(_hot(), [BlockMove(block="left", shift=(at.x - 9, at.y - 11))], RULES)
    said = [misfit.message for misfit in moved.copper_misfits]
    assert any(one.startswith("the track of net A") and f"via of Q1 at ({at.x:g}, {at.y:g})" in one for one in said)


def test_a_locked_thermal_via_is_named_as_the_heat_parts_and_once() -> None:
    at = _outermost()
    text = _hot()
    line = next(one for one in text.splitlines() if one.startswith(f"\t(via (at {at.x:g} {at.y:g})"))
    text = text.replace(line, line.replace(" (net ", " (locked yes) (net "))
    moved = move_on_board(text, [PartMove("R9", shift=_beside(at, 0.15, _R9))], RULES)
    said = [one.message for one in moved.copper_misfits if f"at ({at.x:g}, {at.y:g})" in one.message]
    assert said == [f"R9.1 lies nearer than 0.2 mm to a thermal via of Q1 at ({at.x:g}, {at.y:g})"]


def test_the_thermal_vias_of_a_heat_part_that_moves_itself_hold_no_place() -> None:
    """R9 goes where Q1 stood."""
    at = _outermost()
    moves = [PartMove("Q1", shift=(0, -11)), PartMove("R9", shift=_beside(at, -0.5, _R9))]
    moved = move_on_board(_hot(), moves, replace(RULES, heat=("Q1",)))
    assert (moved.copper_misfits, moved.cooled) == ((), ("Q1",))


@pytest.mark.parametrize("size", [0.6, 0.8], ids=["outside the cooling box", "a stitch via in it"])
def test_any_other_loose_ground_via_gives_way_as_before(size: float) -> None:
    box = _cooling().box
    at = Point(45, 25) if size == 0.6 else Point(box.x1 - 0.5, box.y0 + 0.5)
    text = _hot(ground_via(at.x, at.y, "g").replace("(size 0.6)", f"(size {size})"))
    moved = move_on_board(text, [PartMove("R9", shift=_beside(at, 0, _R9))], RULES)
    assert ([one.uuid for one in moved.vias], moved.copper_misfits) == ([ident("g")], ())


def test_only_the_place_the_last_of_several_calls_leaves_a_part_at_counts() -> None:
    """The first puts R9 onto a thermal via, the second takes it on."""
    first = parts_moved(_hot(), [PartMove("R9", shift=_beside(_outermost(), -0.5, _R9))], RULES)
    second = parts_moved(first.text, [PartMove("R9", shift=(5, 0))], RULES, before=["R9"])
    done = settled(first.followed_by(second), via_gap=0.2, clearances=RULES.clearances, hole_gaps=RULES.hole_gaps)
    assert (done.copper_misfits, done.vias, _standing(done.text)) == ((), (), _ALL)


_FREE = Point(42, 25)
_LOCKED = "the locked via of net GND at (42, 25)"


@pytest.mark.parametrize(("ref", "start"), [("R9", _R9), ("R2", _R2)], ids=["in no block", "of a block"])
@pytest.mark.parametrize(("gap", "says"), _NEAR)
def test_a_pad_on_or_too_near_a_locked_ground_via_does_not_fit(
    ref: str, start: tuple[float, float], gap: float, says: str
) -> None:
    text = _bare(via("g", "GND", _FREE.x, _FREE.y, locked=True))
    moved = move_on_board(text, [PartMove(ref, shift=_beside(_FREE, gap, start))], RULES)
    assert [one.message for one in moved.copper_misfits] == ([f"{ref}.1 {says} {_LOCKED}"] if says else [])
    assert (moved.misfits, moved.vias, ident("g") in moved.text) == ((), (), True)


def test_a_ground_via_another_block_holds_is_a_locked_one() -> None:
    text = _bare(via("g", "GND", _FREE.x, _FREE.y, locked=True))
    old, new = group("right", ident("b")), group("right", ident("b"), ident("g"))
    assert text.count(old) == 1
    moved = move_on_board(text.replace(old, new), [PartMove("R9", shift=_beside(_FREE, -0.5, _R9))], RULES)
    assert [one.message for one in moved.copper_misfits] == [f"R9.1 lies on {_LOCKED}"]


def test_a_locked_ground_via_under_a_carried_block_is_named_once() -> None:
    text = _bare(via("g", "GND", _FREE.x, _FREE.y, locked=True))
    moved = move_on_board(text, [BlockMove(block="left", shift=(_FREE.x - 8, _FREE.y - 12))], RULES)
    said = [misfit.message for misfit in moved.copper_misfits]
    assert said == ["the via of net A at (42, 25) lies on the via of net GND at (42, 25)"]


def test_a_ground_pad_joins_a_locked_ground_via() -> None:
    text = _bare(via("g", "GND", _FREE.x, _FREE.y, locked=True), pads=("GND", "GND"))
    assert move_on_board(text, [PartMove("R9", shift=_beside(_FREE, -0.5, _R9))], RULES).copper_misfits == ()


@_with_router
class TestCommands:
    @staticmethod
    def _run(bench: MovesBench, command: str, shift: tuple[float, float]) -> tuple[Answer, list[str], str]:
        """R9 moved, or R2 with ``board move``: the answer, ``copper_misfits`` and ``not_written``."""
        if command == "apply-moves":
            outcome, data = bench.apply(PartMove("R9", shift=shift))
            return outcome.answer, data.copper_misfits, data.not_written
        netlist = netlist_file(bench.folder / "b.net", {**BLOCKS, "Q1": "", "R9": ""})
        if command == "judge-moves":
            outcome = judge_board_moves(bench.pcb, bench.request(PartMove("R9", shift=shift)), settings=bench.settings)
            assert isinstance(outcome.data, JudgeData)
            judged = outcome.data.moves
            assert isinstance(judged, MovesData)
            return outcome.answer, judged.copper_misfits, judged.not_written
        if command == "board move":
            move = FootprintMove("R2", to=(_R2[0] + shift[0], _R2[1] + shift[1]))
            again = RouteAgainInput(keep=Keep.ALWAYS, netlist=str(netlist))
            outcome = move_board_footprint(bench.pcb, move=move, again=again, settings=lambda: bench.settings)
            assert isinstance(outcome.data, BlockPartMoveData)
            return outcome.answer, outcome.data.moves.copper_misfits, outcome.data.not_written
        first = ChangeCall(moves=(PartMoveInput(reference="R4", shift=(0, 9)),))
        proposal = proposal_of(bench.pcb, (first,), netlist=netlist)
        edited = ChangeCall(moves=(PartMoveInput(reference="R9", shift=shift),))
        (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes((edited,)))
        outcome = apply_review(proposal.folder, settings=bench.settings)
        shutil.rmtree(proposal.folder)  # the next one would be made in the same second
        assert isinstance(outcome.data, ApplyReviewData)
        return outcome.answer, outcome.data.copper_misfits, outcome.data.not_written

    @pytest.mark.parametrize("kind", ["thermal", "locked"])
    @pytest.mark.parametrize("command", ["apply-moves", "judge-moves", "apply-review", "board move"])
    def test_the_command_refuses_the_place_before_it_routes_and_takes_the_one_beside_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, kind: str
    ) -> None:
        """The project's largest clearance is that of a net on neither copper, so 0.3 mm away is far enough."""
        tracks = {"A": [(9, 10, 9, 13)], "B": [(36, 10, 36, 14)], "LINK": [(11, 10, 34, 10)]}
        monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps(tracks))
        bench = moves_bench(tmp_path, monkeypatch)
        bench.pcb.write_text(_hot(via("g", "GND", _FREE.x, _FREE.y, locked=True)), encoding="utf-8")
        classes = [{"name": "Default", "clearance": 0.2}, {"name": "Mains", "clearance": 0.6, "priority": 0}]
        patterns = [{"netclass": "Mains", "pattern": "L1"}]
        project = {"net_settings": {"classes": classes, "netclass_patterns": patterns}}
        bench.pcb.with_suffix(".kicad_pro").write_text(json.dumps(project), encoding="utf-8")
        at, start = (_outermost() if kind == "thermal" else _FREE), (_R2 if command == "board move" else _R9)
        named = f"a thermal via of Q1 at ({at.x:g}, {at.y:g})" if kind == "thermal" else _LOCKED
        before = bench.pcb.read_bytes()

        answer, misfits, why = self._run(bench, command, _beside(at, 0.15, start))
        assert any(named in one for one in misfits)
        assert why.startswith(f"moved copper that does not fit: {misfits[0]}")
        assert (answer, bench.runs(), bench.pcb.read_bytes()) == (Answer.NO, [], before)

        misfits = self._run(bench, command, _beside(at, 0.3, start))[1]
        assert misfits == [] and bench.runs(), "the place beside it is routed"
        assert _standing(bench.written) == _ALL
        if command in {"apply-moves", "board move"}:
            assert bench.pcb.read_bytes() != before


def test_board_move_of_a_part_in_no_block_goes_there_at_once_as_before(tmp_path: Path) -> None:
    """It judges no place, on a thermal via or anywhere else, and takes nothing off the board."""
    pcb, at = tmp_path / "b.kicad_pcb", _outermost()
    pcb.write_text(_hot(), encoding="utf-8")
    shift = _beside(at, -0.5, _R9)
    move = FootprintMove("R9", to=(_R9[0] + shift[0], _R9[1] + shift[1]))
    assert move_board_footprint(pcb, move=move).answer is Answer.YES
    text = pcb.read_text(encoding="utf-8")
    assert read_board(text).footprint("R9").position.x == pytest.approx(_R9[0] + shift[0])
    assert _standing(text) == _ALL


@_with_router
class TestABlockRoutedAgain:
    def test_the_router_is_given_the_thermal_vias_of_a_part_that_stays(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loose ground vias are taken off the cut-out, which a block may use the place of; these are not."""
        bench = moves_bench(tmp_path, monkeypatch)
        at = _outermost()
        bench.pcb.write_text(_hot(), encoding="utf-8")
        bench.apply(PartMove("R2", shift=_beside(at, 0.3, _R2)))
        assert bench.cut_outs(), "the premise"
        given = {(one.position.x, one.position.y) for one in read_board(bench.given(0)).vias}
        assert (at.x, at.y) in given

    @pytest.mark.parametrize("right", [0, 0.525], ids=["over one", "0.1 mm beside one"])
    def test_a_track_drawn_too_near_all_the_same_is_a_fault_and_takes_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, right: float
    ) -> None:
        """The stand-in keeps clear of nothing; a loose ground via under its track goes, as before."""
        at = _outermost()
        shift = _beside(at, 0.3, _R2)
        x, pad_x = at.x + right, _R2[0] - 1 + shift[0]
        over = [(9, 10, 9, 34), (9, 34, x, 34), (x, 34, x, at.y), (x, at.y, pad_x, at.y)]
        monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"A": over}))
        bench = moves_bench(tmp_path, monkeypatch)
        bench.pcb.write_text(_hot(ground_via(9, 32, "g")), encoding="utf-8")
        data = bench.apply(PartMove("R2", shift=shift))[1]
        assert data.kept and [bool(block.faults) for block in data.blocks] == [True]
        assert data.deleted_ground == [ClearedNet(net="GND", tracks=0, vias=1)]
        assert (_standing(bench.written), ident("g") in bench.written) == (_ALL, False)
