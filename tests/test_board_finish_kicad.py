"""``board finish-tracks`` against KiCad on the real THT board: supply tracks widened, ground pours kept whole."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from board_fixtures import copy_real_board, needs_cli_and_footprints, needs_real_board, ring_board
from test_board_draw_kicad import NETS

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.board_finish import FinishData, KeepPourError, finish_board_tracks
from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items, lock_copper
from kicad_skill.domain.pcb.geometry import TrackView, read_board
from kicad_skill.domain.pcb.kept_blocks import kept_blocks
from kicad_skill.domain.pcb.zones import insert_items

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

    def test_a_blocks_centred_and_widened_tracks_stay_in_its_group_and_locked(self, tmp_path: Path) -> None:
        board = copy_real_board(tmp_path / "b")
        text = board.read_text(encoding="utf-8")
        held = [item.uuid for item in copper_items(text) if item.net in ("+5V", "SRC_V", "LED_MOSI")]
        group = render_group(BoardGroup("block:mcu", ident("group"), tuple(held)))
        before = insert_items(lock_copper(text, held), [group])
        board.write_text(before, encoding="utf-8")
        outcome = finish_board_tracks(board)
        data = _data(outcome)
        after = board.read_text(encoding="utf-8")
        assert (outcome.answer.value, data.centring_kept, data.not_written) == ("yes", True, "")
        assert {n.net for n in data.nets if n.kept} >= {"+5V"}
        assert kept_blocks(before, after, ()) == ()
        assert set(board_groups(after)[-1].members) == set(held)
        assert {item.uuid for item in copper_items(after) if item.locked} >= set(held)
        assert [entry.what for entry in outcome.skipped] == ["block groups"]


def _grouped_ring(path: Path, *members: str) -> Path:
    """The ring board with net S routed 0.3 mm wide, a stray track of net A, and ``members`` in block ``mcu``."""
    board = ring_board(path, nets=NETS)
    ends = (("in", 35.16, 22, 40, 22, "S"), ("down", 40, 22, 40, 40, "S"), ("not-a-uuid", 10, 45, 15, 45, "A"))
    copper = (
        f'\t(segment (start {a} {b}) (end {c} {d}) (width 0.3) (locked yes) (layer "F.Cu") (net "{net}")'
        f' (uuid "{name if "-" in name else ident(name)}"))\n'
        for name, a, b, c, d, net in ends
    )
    group = render_group(BoardGroup("block:mcu", ident("group"), members))
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [*copper, group]), encoding="utf-8")
    return board


class TestBlockGroups:
    pytestmark = needs_cli_and_footprints

    def test_a_block_kicads_save_takes_copper_from_is_not_written_and_the_answer_is_no(self, tmp_path: Path) -> None:
        # KiCad gives an item whose id is no UUID a new one, and the group then lists it no longer
        board = _grouped_ring(tmp_path / "p.kicad_pcb", ident("in"), ident("down"), "not-a-uuid")
        before = board.read_bytes()
        outcome = finish_board_tracks(board, nets=["S"])
        data = _data(outcome)
        assert {n.net: n.kept for n in data.nets} == {"S": False}, "it was as good, but no board holds it"
        assert "the board was not written" in data.nets[0].reason
        assert data.after is not None
        assert data.not_written == (
            "a routed block would not stay whole: block mcu: the track or via not-a-uuid of net A is gone"
        )
        assert (outcome.answer.value, data.write, board.read_bytes()) == ("no", None, before)
        assert [entry.what for entry in outcome.skipped] == ["block groups"]

    @pytest.mark.parametrize(
        ("rule", "kept"),
        [
            ("(rule thin (constraint track_width (min 0.31mm)) (condition \"A.NetName == 'S'\"))\n", False),
            ("", True),
        ],
        ids=["another-type", "same-type"],
    )
    def test_a_wide_track_may_break_a_rule_only_as_often_as_the_board_did(
        self, tmp_path: Path, rule: str, kept: bool
    ) -> None:
        board = _grouped_ring(tmp_path / "p.kicad_pcb", ident("in"), ident("down"))
        wide = "0.31" if rule else "0.1"
        shape = "disallow track" if rule else "track_width (max 0.1mm)"
        condition = f"A.NetName == 'S' && A.Width > {wide}mm"
        board.with_suffix(".kicad_dru").write_text(
            f'(version 1)\n{rule}(rule wide (constraint {shape}) (condition "{condition}"))\n', encoding="utf-8"
        )
        outcome = finish_board_tracks(board, nets=["S"])
        data = _data(outcome)
        (net,) = data.nets
        assert net.widened and net.kept is kept, net
        assert (outcome.answer.value, len(data.new_errors)) == (("yes", data.before.errors) if kept else ("no", 0))
        if not kept:
            assert "items_not_allowed errors, the board had 0)" in net.reason

    def test_a_board_with_nothing_to_finish_still_says_what_was_not_checked(self, tmp_path: Path) -> None:
        outcome = finish_board_tracks(_grouped_ring(tmp_path / "p.kicad_pcb", ident("in"), ident("down")))
        assert (outcome.answer.value, _data(outcome).write) == ("yes", None)
        assert [entry.what for entry in outcome.skipped] == ["block groups"]

    def test_a_broken_block_group_is_refused_before_anything_runs(self, tmp_path: Path) -> None:
        board = _grouped_ring(tmp_path / "p.kicad_pcb", ident("in"), ident("nothing"))
        before = board.read_bytes()
        with pytest.raises(InputError, match="broken block groups"):
            finish_board_tracks(board, nets=["S"])
        assert board.read_bytes() == before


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
