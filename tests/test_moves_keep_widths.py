"""A move routes a net no narrower than its tracks were, in a block routed again and outside, moved or not."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ident
from board_fixtures import needs_cli_and_footprints
from moves_bench import MovesBench, is_cut_out, moves_bench
from proposal_fixtures import proposal_of
from role_fixtures import netlist_file
from routed_block_fixtures import crowded_r2_board, group, track

from kicad_skill.adapters.operations.board_judge import judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput, RouteAgainInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

#: The tracks of the stand-in router: A in the block ``left``, which R2 leaves, and LINK between the blocks.
_TRACKS = {"A": [(9, 10, 9, 16)], "LINK": [(11, 10, 34, 10)]}
_WIDE = 0.4


def _bench(folder: Path, monkeypatch: pytest.MonkeyPatch, **tight: float) -> MovesBench:
    """The two-block board with 0.4 mm tracks, and a router that draws 0.25 mm unless it is told otherwise."""
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps(_TRACKS))
    monkeypatch.setenv("FAKE_KRT_TIGHT", json.dumps(tight))
    bench = moves_bench(folder, monkeypatch)
    text = crowded_r2_board()
    bench.pcb.write_text(text.replace("(width 0.25)", f"(width {_WIDE})"), encoding="utf-8")
    return bench


def _widths(text: str) -> dict[str, set[float]]:
    found: dict[str, set[float]] = {"A": set(), "LINK": set()}
    for one in read_board(text).tracks:
        if one.net in found:
            found[one.net].add(one.width)
    return found


def _told(outcome: Outcome) -> dict[str, str]:
    return {entry.what: entry.reason for entry in outcome.skipped if entry.what.startswith("width of net ")}


def _move_r2(bench: MovesBench, command: str, keep: Keep = Keep.ALWAYS, *, by: float = 1) -> Outcome:
    if command == "apply-moves":
        move = PartMove("R2", shift=(0, by))
        request = MovesRequest(moves=(move,), order=OrderRequest(), keep=keep)
        return apply_board_moves(bench.pcb, request, settings=bench.settings)
    names = netlist_file(bench.folder / "b.net", {"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    again = RouteAgainInput(keep=keep, netlist=str(names))
    return move_board_footprint(
        bench.pcb, move=FootprintMove("R2", to=(10, 15)), again=again, settings=lambda: bench.settings
    )


@pytest.mark.parametrize("command", ["apply-moves", "board move"])
def test_nets_routed_again_keep_their_width_inside_the_block_and_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    bench = _bench(tmp_path, monkeypatch)
    outcome = _move_r2(bench, command)
    assert bench.cut_outs(), "the premise: the block was routed again on its cut-out"
    assert _widths(bench.written) == {"A": {_WIDE}, "LINK": {_WIDE}}
    assert _told(outcome) == {}


def test_the_board_without_the_moves_is_routed_at_the_same_widths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The DRC error beside R2 goes only with R2, by two millimetres, so the move is held against the unmoved board."""
    bench = _bench(tmp_path, monkeypatch)
    data = _move_r2(bench, "apply-moves", Keep.BETTER, by=2).data
    assert isinstance(data, MovesData)
    assert data.unmoved is not None, data.not_written
    runs = [run for run in bench.runs() if "--max-ripup" in run]
    half = len(runs) // 2
    assert half >= 2, "the block and the nets that leave it"
    assert runs[:half] == runs[half:]
    assert all(str(_WIDE) in run for run in runs)


def test_a_net_that_does_not_pass_at_its_width_is_joined_narrower_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench(tmp_path, monkeypatch, A=0.3, LINK=0.3)
    outcome = _move_r2(bench, "apply-moves")
    assert _widths(bench.written) == {"A": {0.25}, "LINK": {0.25}}
    assert _told(outcome) == {
        "width of net A": "6 mm of it is 0.25 mm wide now; its tracks were 0.4 mm wide before",
        "width of net LINK": "23 mm of it is 0.25 mm wide now; its tracks were 0.4 mm wide before",
    }


#: 19 mm of LINK in the block ``right``, which stay, and the 4 mm from there to ``left``, which R2 has routed again.
_IN_RIGHT = ((15, 10), (34, 10))
_SHORT = {"A": _TRACKS["A"], "LINK": [(11, 10, 15, 10)]}


def _short_bench(folder: Path, monkeypatch: pytest.MonkeyPatch, **tight: float) -> MovesBench:
    """The bench with LINK 0.4 mm wide for 19 mm, its end of 4 mm loose, and a netlist for the review."""
    bench = _bench(folder, monkeypatch, **tight)
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps(_SHORT))
    held, whole = track("in-right", "LINK", *_IN_RIGHT, locked=True), track("link", "LINK", (11, 10), (34, 10))
    text = crowded_r2_board(held).replace(group("right", ident("b")), group("right", ident("b"), ident("in-right")))
    text = text.replace(whole, track("link", "LINK", (11, 10), _IN_RIGHT[0]))
    bench.pcb.write_text(text.replace("(width 0.25)", f"(width {_WIDE})"), encoding="utf-8")
    return bench


def _judged(bench: MovesBench, command: str) -> Outcome:
    """R2 moved as the commands that write no board judge it."""
    if command == "judge-moves":
        request = MovesRequest(moves=(PartMove("R2", shift=(0, 1)),), order=OrderRequest())
        return judge_board_moves(bench.pcb, request, settings=bench.settings)
    names = netlist_file(bench.folder / "b.net", BLOCKS)
    first = ChangeCall(moves=(PartMoveInput(reference="R4", shift=(0, 1)),))
    proposal = proposal_of(bench.pcb, (first,), netlist=names)
    edited = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(0, 1)),))
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes((edited,)))
    return apply_review(proposal.folder, settings=bench.settings)


@pytest.mark.parametrize("command", ["apply-moves", "board move", "judge-moves", "apply-review"])
def test_a_short_end_drawn_narrower_is_named_by_every_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """The rest of the net keeps its width, so only the run that drew the end tells it from a neck at a pad."""
    bench = _short_bench(tmp_path, monkeypatch, LINK=0.3)
    writes = command in ("apply-moves", "board move")
    outcome = _move_r2(bench, command) if writes else _judged(bench, command)
    if writes:
        assert _widths(bench.written) == {"A": {_WIDE}, "LINK": {_WIDE, 0.25}}
    assert _told(outcome) == {"width of net LINK": "4 mm of it is 0.25 mm wide now; its tracks were 0.4 mm wide before"}


def test_tracks_of_several_widths_below_the_old_one_are_all_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _short_bench(tmp_path, monkeypatch, LINK=0.3)
    held = "(start 34 10) (end 35 10) (width 0.3)"
    extra = track("thin", "LINK", (34, 10), (35, 10), locked=True).replace(
        "(start 34 10) (end 35 10) (width 0.25)", held
    )
    bench.pcb.write_text(insert_items(bench.written, [extra]), encoding="utf-8")
    assert _told(_move_r2(bench, "apply-moves")) == {
        "width of net LINK": "5 mm of it is 0.25 to 0.3 mm wide now; its tracks were 0.4 mm wide before"
    }


def test_a_short_track_drawn_narrower_inside_a_block_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user locked 19 mm of A, which stay, so what the block's own run drew is the short part of the net."""
    bench = _bench(tmp_path, monkeypatch, A=0.3)
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({**_TRACKS, "A": [(9, 10, 9, 14.5)]}))
    kept = track("kept", "A", (9, 10), (9, 1), locked=True) + "\n" + track("kept-on", "A", (9, 1), (19, 1), locked=True)
    bench.pcb.write_text(crowded_r2_board(kept).replace("(width 0.25)", f"(width {_WIDE})"), encoding="utf-8")
    outcome = _move_r2(bench, "apply-moves")
    assert bench.cut_outs() == [["A"], ["A"]], "the premise: the block's run was the one that drew it narrower"
    assert _widths(bench.written) == {"A": {_WIDE, 0.25}, "LINK": {_WIDE}}
    assert _told(outcome) == {"width of net A": "4.5 mm of it is 0.25 mm wide now; its tracks were 0.4 mm wide before"}


def test_a_ground_whose_second_try_was_narrower_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pour ends short of R4, and what joins the pad there passes at the supply width only."""
    bench = _bench(tmp_path, monkeypatch, GND=0.7)
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({**_TRACKS, "GND": [(30, 14, 34, 14)]}))
    wide = track("wide", "GND", (5, 30), (25, 30), locked=True).replace("(width 0.25)", "(width 1)")
    text = crowded_r2_board(wide).replace("(width 0.25)", f"(width {_WIDE})")
    assert text.count("49.5") == 4, "the premise: the right edge of two pours"
    drawn = text.replace("49.5", "32").replace(
        "kicad_skill:pour GND", "drawn by hand"
    )  # so the move leaves it as it is
    bench.pcb.write_text(drawn, encoding="utf-8")
    outcome = _move_r2(bench, "apply-moves")
    assert _told(outcome) == {"width of net GND": "4 mm of it is 0.6 mm wide now; its tracks were 1 mm wide before"}


def test_a_net_without_a_change_of_width_costs_no_further_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps(_TRACKS))
    monkeypatch.setenv("FAKE_KRT_TIGHT", json.dumps({"A": 0.1}))
    bench = moves_bench(tmp_path, monkeypatch)
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    project = {"net_settings": {"classes": [{"name": "Default", "track_width": 0.25}]}}
    bench.pcb.with_suffix(".kicad_pro").write_text(json.dumps(project), encoding="utf-8")
    _move_r2(bench, "apply-moves")
    on_cut_out = [run for at, run in enumerate(bench.runs()) if is_cut_out(bench.given(at))]
    assert len(on_cut_out) == 1
    assert not any("--power-nets" in run for run in bench.runs() if "A" in run)
