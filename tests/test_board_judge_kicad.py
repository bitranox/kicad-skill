"""``board judge-moves`` on a routed copy: handed to ``board apply-moves``, its result nested, never the git guard.

The router is the stand-in (``fake_krt_route.py``, one dangling segment per net it is asked to route), so the moved
part's net stays open and the routed result is worse than the board before; kicad-cli judges both sides.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from role_fixtures import board, pad, part, track

from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
    pytest.mark.skipif(shutil.which("git") is None, reason="git missing"),
]


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo).returncode == 0


def test_a_routed_copy_is_judged_as_apply_moves_judges_it_and_kept_only_when_better(tmp_path: Path) -> None:
    """R1 and R2 joined by one track on net A; R2 moved 5 mm down is routed again by the stand-in, which leaves A open.

    The copy sits in a repository with uncommitted changes, which ``board apply-moves`` refuses without ``force``,
    and the request asks to keep any result, which judge-moves never does.
    """
    copy = tmp_path / "copy.kicad_pcb"
    copy.write_text(
        board(
            part("R1", 10, 10, pad("1", 1, 0, "A")),
            part("R2", 30, 10, pad("1", -1, 0, "A")),
            track("A", (11, 10), (29, 10)),
        ),
        encoding="utf-8",
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "--", copy.name)
    _git(tmp_path, "commit", "-q", "-m", "init")
    copy.write_text(copy.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    before = copy.read_bytes()
    request = MovesRequest(moves=(PartMove("R2", shift=(0, 5)),), order=OrderRequest(), keep=Keep.ALWAYS)
    outcome = judge_board_moves(copy, request, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, JudgeData), data
    assert isinstance(data.moves, MovesData)
    assert data.moves.before.unconnected == 0, "the fixture's premise: the board before is fully connected"
    assert data.moves.after is not None, "the moved part was routed again"
    assert data.moves.after.key() > data.moves.before.key()
    assert (data.routed, data.before, data.after, data.moved, data.misfits) == (True, None, None, ["R2"], [])
    assert data.requested == [PartMoveInput(reference="R2", shift=(0.0, 5.0))]
    assert (outcome.command, outcome.answer.value) == ("board judge-moves", "no")
    assert (data.kept, data.moves.kept) == (False, False)
    assert copy.read_bytes() == before
