"""``board finish-tracks`` against KiCad on the real THT board: supply tracks widened, ground pours kept whole."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

import pytest
from board_fixtures import copy_real_board, needs_cli_and_footprints, needs_real_board, ring_board

from kicad_skill.adapters.operations.board_finish import FinishData, KeepPourError, finish_board_tracks
from kicad_skill.domain.pcb.geometry import TrackView, read_board

if TYPE_CHECKING:
    from pathlib import Path

SUPPLY = ("+5V", "VIN")
#: The power entry chain J1 -> F1 -> D1 -> VIN: passive pins, found by the walk, not by pin types.
CHAIN = ("VIN_FUSED", "VIN_RAW")


def _widths(board: Path) -> dict[str, list[float]]:
    found: dict[str, list[float]] = defaultdict(list)
    for one in read_board(board.read_text(encoding="utf-8")).tracks:
        found[one.net].append(one.width)
    return found


def _tracks(board: Path) -> tuple[TrackView, ...]:
    return read_board(board.read_text(encoding="utf-8")).tracks


def _data(outcome: object) -> FinishData:
    data = getattr(outcome, "data", None)
    assert isinstance(data, FinishData), data
    return data


class TestOnTheRealBoard:
    pytestmark = needs_real_board

    def test_supply_tracks_widen_while_signals_and_ground_keep_their_width(self, tmp_path: Path) -> None:
        board = copy_real_board(tmp_path / "b")
        before = _widths(board)
        outcome = finish_board_tracks(board)
        data = _data(outcome)
        after = _widths(board)
        assert (outcome.answer.value, data.not_written) == ("yes", "")
        assert data.write is not None and data.after is not None
        assert {n.net: n.kept for n in data.nets} == {"+5V": True, "VIN": True, "VIN_FUSED": True, "VIN_RAW": False}
        assert data.entry_nets == list(CHAIN)
        assert "VIN_RAW, VIN_FUSED: power entry chain from J1 through F1, D1 to VIN" in data.notes
        # Three pieces lie in gaps the pour cannot fill (0.55 mm: clearance 0.3 plus minimum width 0.25).
        assert (sorted(c.net for c in data.centred), data.centring_kept) == (["+5V", "LED_MOSI", "SRC_V"], True)
        written = {
            (round(t.start.x, 4), round(t.start.y, 4), round(t.end.x, 4), round(t.end.y, 4)) for t in _tracks(board)
        }
        assert not any((c.x0, c.y0, c.x1, c.y1) in written for c in data.centred)
        for net in SUPPLY:
            assert all(new >= old for old, new in zip(before[net], after[net], strict=True))
            assert sum(after[net]) > sum(before[net])
            assert max(after[net]) <= 3.0
        for net in CHAIN:
            assert all(new >= old for old, new in zip(before[net], after[net], strict=True))
        assert {net: w for net, w in after.items() if net not in SUPPLY + CHAIN} == {
            net: w for net, w in before.items() if net not in SUPPLY + CHAIN
        }
        assert (data.after.unconnected, data.after.errors) == (data.before.unconnected, data.before.errors)
        assert {g.net for g in data.grounds} == {"GNDA", "GNDD"}
        for ground in data.grounds:
            assert ground.pieces_after <= ground.pieces_before
            assert ground.area_after >= 0.95 * ground.area_before

    def test_a_net_named_by_pattern_is_tried_and_its_ceiling_holds(self, tmp_path: Path) -> None:
        board = copy_real_board(tmp_path / "b")
        before = _widths(board)
        outcome = finish_board_tracks(board, nets=["VIN_*"], max_width=[("VIN_*", 1.0), ("+5V", 2.4)])
        data = _data(outcome)
        after = _widths(board)
        tried = {n.net: n for n in data.nets}
        assert {"+5V", "VIN", "VIN_RAW", "VIN_FUSED"} == set(tried)
        assert (tried["VIN_RAW"].cap, tried["+5V"].cap, tried["VIN"].cap) == (1.0, 2.4, 3.0)
        # A piece routed wider than its ceiling keeps its width; every other piece stays within the ceiling.
        for net, widening in tried.items():
            for old, new in zip(before[net], after[net], strict=True):
                assert new == old or old < new <= widening.cap

    def test_a_pour_that_may_lose_nothing_refuses_every_widening_and_the_board_stays(self, tmp_path: Path) -> None:
        board = copy_real_board(tmp_path / "b")
        before = board.read_bytes()
        outcome = finish_board_tracks(board, keep_pour=1.0)
        data = _data(outcome)
        assert (outcome.answer.value, data.write, board.read_bytes()) == ("no", None, before)
        assert not any(n.kept for n in data.nets)
        assert all("pour keeps" in n.reason for n in data.nets if n.widened)
        assert [n.net for n in data.nets if not n.widened] == ["VIN_RAW"]
        assert data.not_written == "no change kept the board as good; centring_reason and each net's reason say why"

    def test_a_widening_that_breaks_a_rule_of_the_board_is_refused_and_named(self, tmp_path: Path) -> None:
        board = copy_real_board(tmp_path / "b")
        rules = board.with_suffix(".kicad_dru")
        rule = (
            '\n(rule "no wide tracks"\n  (condition "A.Type == \'Track\'")\n  (constraint track_width (max 2.5mm)))\n'
        )
        rules.write_text(rules.read_text(encoding="utf-8") + rule, encoding="utf-8")
        before = _widths(board)
        outcome = finish_board_tracks(board)
        data = _data(outcome)
        # +5V and VIN would grow past 2.5 mm and are refused; VIN_FUSED grows to 0.9 mm only and is kept.
        assert {n.net: n.kept for n in data.nets if n.widened} == {"+5V": False, "VIN": False, "VIN_FUSED": True}
        assert all(n.reason.startswith("it leaves 0 unconnected and ") for n in data.nets if n.widened and not n.kept)
        after = _widths(board)
        assert {k: v for k, v in after.items() if k != "VIN_FUSED"} == {
            k: v for k, v in before.items() if k != "VIN_FUSED"
        }
        assert (outcome.answer.value, data.centring_kept, max(after["VIN_FUSED"])) == ("yes", True, 2.0)

    def test_a_centring_that_takes_pour_beyond_the_share_is_refused_on_its_own(self, tmp_path: Path) -> None:
        # Ceilings of 0.1 mm leave nothing to widen, and no pour may lose anything: only the centring is judged.
        board = copy_real_board(tmp_path / "b")
        before = board.read_bytes()
        outcome = finish_board_tracks(board, keep_pour=1.0, max_width=[("*", 0.1)])
        data = _data(outcome)
        assert (outcome.answer.value, data.write, board.read_bytes()) == ("no", None, before)
        assert (bool(data.centred), data.centring_kept) == (True, False)
        assert "'s pour keeps " in data.centring_reason
        assert all(n.widened == 0 for n in data.nets)


class TestWithoutSupplyNets:
    pytestmark = needs_cli_and_footprints

    def test_a_board_with_no_supply_net_answers_yes_and_is_not_written(self, tmp_path: Path) -> None:
        board = ring_board(tmp_path / "p.kicad_pcb")
        before = board.read_bytes()
        outcome = finish_board_tracks(board)
        data = _data(outcome)
        assert (outcome.answer.value, data.nets, data.write) == ("yes", [], None)
        assert data.not_written == "no track to centre, and no supply net with tracks to widen"
        assert board.read_bytes() == before


@pytest.mark.parametrize("share", [-0.1, 1.5])
def test_a_pour_share_outside_zero_to_one_is_refused_before_anything_is_read(share: float) -> None:
    with pytest.raises(KeepPourError, match="between 0 and 1"):
        finish_board_tracks("missing.kicad_pcb", keep_pour=share)
