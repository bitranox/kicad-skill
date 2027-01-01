"""``board apply-moves`` and ``board judge-moves`` with KiCad on a board with a routed block: it stays whole.

R1 and R3 are in no block and on net ``A``, all of whose copper the block ``mcu`` holds. The router is the stand-in,
which joins nothing and stops at no lock.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from ring_block_fixtures import HELD, held_ring, in_block, locked_copper, ring_track

from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.placement_review import judge_again, read_inputs
from kicad_skill.adapters.operations.proposal import ChangeCall
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput
from kicad_skill.domain.pcb.copper_lock import copper_items, lock_copper
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]


#: R3.2 on ``A`` too, so the net has two pads and is routed.
_JOINED = {"D": "A"}


def _request(keep: Keep = Keep.ALWAYS, *, shift: tuple[float, float] = (0.0, 2.0)) -> MovesRequest:
    return MovesRequest(moves=(PartMove("R1", shift=shift),), order=OrderRequest(), keep=keep)


def _data(outcome: Outcome) -> MovesData:
    assert isinstance(outcome.data, MovesData), outcome.data
    return outcome.data


def test_a_part_on_a_net_a_block_holds_is_routed_again_and_the_block_keeps_its_copper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loose = ident("loose")
    board = held_ring(
        tmp_path / "p.kicad_pcb", ring_track(loose, 47, locked=False), members=(HELD, loose), nets=_JOINED
    )
    members = in_block(board)
    log = tmp_path / "krt.log"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    outcome = apply_board_moves(board, _request(), settings=fake_build(tmp_path / "cache"))
    assert (outcome.answer, _data(outcome).kept, _data(outcome).not_written) == (Answer.YES, True, "")
    assert [entry.what for entry in outcome.skipped] == ["block groups"]
    assert in_block(board) == members
    assert {HELD, loose} <= locked_copper(board)
    calls = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert not [call for call in calls if "--undo" in call and "A" in call]
    assert [call for call in calls if "--undo" not in call and "A" in call]


def test_a_part_on_a_net_a_block_holds_moves_and_its_tracks_beside_the_block_go_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loose, users = ident("loose"), ident("users")
    beside = (ring_track(loose, 47, locked=False), ring_track(users, 43))
    board = held_ring(tmp_path / "p.kicad_pcb", *beside, nets=_JOINED)
    log = tmp_path / "krt.log"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    outcome = apply_board_moves(board, _request(), settings=fake_build(tmp_path / "cache"))
    assert (outcome.answer, _data(outcome).kept) == (Answer.YES, True)
    text = board.read_text(encoding="utf-8")
    assert {item.uuid for item in copper_items(text)} & {HELD, users, loose} == {HELD, users}
    told = [entry.reason for entry in outcome.skipped if entry.what == "net A"]
    assert told == ["a track or via of it is locked and stays at the old place"], "once, and not as the router says it"
    calls = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert ["A" in call for call in calls if "--undo" in call] == []
    assert [call for call in calls if "A" in call], "the net is routed"


@pytest.mark.parametrize("keep", list(Keep))
def test_a_result_that_lost_block_copper_is_not_written_whatever_keep_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep: Keep
) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb", nets=_JOINED)
    before = board.read_bytes()
    monkeypatch.setenv("FAKE_KRT_LOSE", HELD)
    outcome = apply_board_moves(board, _request(keep), settings=fake_build(tmp_path / "cache"))
    data = _data(outcome)
    assert data.after is not None
    assert data.not_written.startswith("a routed block would not stay whole: block mcu: ")
    assert (outcome.answer, data.kept, data.write, board.read_bytes()) == (Answer.NO, False, None, before)


def test_a_judged_copy_passes_on_what_was_not_checked_and_why_it_was_not_written(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    settings = fake_build(tmp_path / "cache")
    assert apply_board_moves(board, _request(), settings=settings).answer is Answer.YES
    outcome = judge_board_moves(board, _request(), settings=settings)
    assert isinstance(outcome.data, JudgeData)
    assert outcome.data.moves is not None
    assert outcome.data.moves.not_written.startswith("not better than the board as it was: ")
    assert (outcome.answer, [entry.what for entry in outcome.skipped]) == (Answer.NO, ["block groups"])


def test_parts_that_do_not_fit_are_named_as_the_reason(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    outcome = apply_board_moves(board, _request(shift=(-30.0, 0.0)), settings=fake_build(tmp_path / "cache"))
    data = _data(outcome)
    assert (outcome.answer, data.after, data.not_written) == (Answer.NO, None, "moved parts that do not fit: R1")


def _locked_net(folder: Path, *, locked: bool) -> Path:
    """The ring board with a track of ``A``, which R1 and R3 are on, in no block and locked by the user or not."""
    board = held_ring(folder / "p.kicad_pcb", members=(), nets=_JOINED)
    if not locked:
        board.write_text(board.read_text(encoding="utf-8").replace(" (locked yes)", ""), encoding="utf-8")
    return board


def _poured(board: Path, settings: KrtSettings, *, locked: bool) -> Path:
    """``board`` after one run, whose pours join the grounds, so the next is no better; ``A`` locked or not.

    The stand-in stops at no lock, so the track is locked after that run.
    """
    assert apply_board_moves(board, _request(), settings=settings).answer is Answer.YES
    text = board.read_text(encoding="utf-8")
    on_a = [item.uuid for item in copper_items(text) if item.net == "A"]
    assert on_a
    board.write_text(lock_copper(text, on_a) if locked else text, encoding="utf-8")
    return board


def _nets_told(outcome: Outcome) -> list[tuple[str, bool]]:
    told = [entry for entry in outcome.skipped if entry.what.startswith("net ")]
    return [(entry.what, "is locked and stays at the old place" in entry.reason) for entry in told]


@pytest.mark.parametrize("locked", [True, False], ids=["locked", "unlocked"])
@pytest.mark.parametrize("keep", list(Keep))
def test_a_net_the_user_locked_is_named_whether_the_moves_are_written_or_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep: Keep, *, locked: bool
) -> None:
    settings = fake_build(tmp_path / "cache")
    board = _poured(_locked_net(tmp_path, locked=False), settings, locked=locked)
    log = tmp_path / "krt.log"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    outcome = apply_board_moves(board, _request(keep), settings=settings)
    assert _data(outcome).after is not None
    assert _data(outcome).kept is (keep is Keep.ALWAYS)
    assert _nets_told(outcome) == ([("net A", True)] if locked else [])
    calls = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert [call for call in calls if "--undo" in call and "A" in call], "the undo is asked for as before"


@pytest.mark.parametrize("locked", [True, False], ids=["locked", "unlocked"])
def test_a_judged_copy_names_the_net_the_user_locked_too(tmp_path: Path, *, locked: bool) -> None:
    outcome = judge_board_moves(
        _locked_net(tmp_path, locked=locked), _request(), settings=fake_build(tmp_path / "cache")
    )
    assert _nets_told(outcome) == ([("net A", True)] if locked else [])


def test_the_reviews_judging_names_the_net_the_user_locked_of_a_call_it_did_not_keep(tmp_path: Path) -> None:
    settings = fake_build(tmp_path / "cache")
    given = read_inputs(_poured(_locked_net(tmp_path, locked=False), settings, locked=True))
    call = ChangeCall(moves=(PartMoveInput(reference="R1", shift=(0.0, 2.0)),))
    judged = judge_again(given, (call,), settings=settings)
    assert judged.calls == ()
    assert [entry.what for entry in judged.skipped if entry.what.startswith("net ")] == ["net A"]
