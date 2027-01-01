"""Every command that writes a board refuses to when the board on disk changed while it ran, and keeps the change.

The change comes from a program the command itself starts between its read and its write: the stand-in for kicad-cli
(which then runs the real one) or for the placer, and for a command that starts neither the ``git`` the write guard
asks. ``board route-blocks`` with its two clearing options is tested beside its own code (``test_route_blocks.py``,
``test_clear_loose.py``).
"""

from __future__ import annotations

import itertools
import json
import os
import shlex
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
import test_footprint_move
import test_net_rename
from board_fixtures import needs_cli_and_footprints, ring_board
from click.testing import CliRunner
from kicad_fixtures import KICAD_CLI, run_tool
from krt_fixtures import fake_build
from proposal_fixtures import FOUR, four_board, proposal_beside
from ring_block_fixtures import poured
from test_board_draw_kicad import NETS

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_draw import draw_board_routes
from kicad_skill.adapters.operations.board_finish import finish_board_tracks
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_labels import place_board_labels
from kicad_skill.adapters.operations.board_moves import MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.board_round import round_board_bends
from kicad_skill.adapters.operations.board_steer import steer_board_routes
from kicad_skill.adapters.operations.board_texts import TextsInput, place_board_texts
from kicad_skill.adapters.operations.ground_vias import GroundViasInput, place_ground_vias
from kicad_skill.adapters.operations.llm_repair import LlmRepairRequest
from kicad_skill.adapters.operations.llm_runner import AgentRunError, AgentSettings
from kicad_skill.adapters.operations.net_rename import rename_board_net
from kicad_skill.adapters.operations.place_auto import PlaceData, PlaceRequest, place_board_auto
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.results import Answer, RefusedData, WriteData
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.route_order import route_board_ordered
from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.adapters.operations.routing_inputs import DrawInput, Keep, SteerInput
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.adapters.operations.writes import refill_zones
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

#: The stand-ins are scripts with a ``#!`` line.
pytestmark = pytest.mark.os_posix

#: What a change leaves behind the board's own bytes.
_EDIT = b"\n"
BLOCKS = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
_LABELLED = (
    '(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))\n'
    '  (footprint "R" (layer "F.Cu") (at 8 10) (property "Reference" "R1" (at 0 0 0) (layer "F.SilkS"))\n'
    '    (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")))\n)\n'
)


def _program(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _append(board: Path) -> str:
    """The shell command that changes ``board``."""
    return f"echo >> {shlex.quote(str(board))}"


def _git_that(folder: Path, change: str, monkeypatch: pytest.MonkeyPatch, *, from_call: int) -> None:
    """Put a ``git`` on PATH that runs the shell command ``change`` once, at its call number ``from_call``."""
    count = shlex.quote(str(folder / "calls"))
    script = (
        f'#!/bin/sh\necho >> {count}\nif [ "$(wc -l < {count})" -eq {from_call} ]; then {change}; fi\n'
        f'exec {shlex.quote(shutil.which("git") or "")} "$@"\n'
    )
    _program(folder / "git", script)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def _kicad_that(folder: Path, change: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Name a kicad-cli that runs the shell command ``change`` once, then is the real one."""
    done = shlex.quote(str(folder / "changed"))
    script = f'#!/bin/sh\n[ -e {done} ] || {{ : > {done}; {change}; }}\nexec {shlex.quote(KICAD_CLI)} "$@"\n'
    monkeypatch.setenv("KICAD_CLI", str(_program(folder / "kicad-cli", script)))


def _written(folder: Path, text: str) -> Path:
    board = folder / "p" / "b.kicad_pcb"
    board.parent.mkdir()
    board.write_text(text, encoding="utf-8")
    return board


def _windows_line_ends(board: Path) -> None:
    board.write_bytes(board.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))


def _assert_kept(outcome: Outcome, board: Path, changed: bytes, *, reports: bool) -> None:
    """The change stands, no backup was made, and the answer says so and what to do.

    ``reports``: the command had run the router, KiCad or the placer, or judged a copy, so its report stands beside
    the refused write and says of nothing that it is on the board; else the refusal is all there is.
    """
    assert board.read_bytes() == changed
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData) is not reports, outcome.data
    data = outcome.data.model_dump()
    write = WriteData.model_validate(data["write"])
    if reports:
        assert data["not_written"] == write.reason
        assert data.get("chosen") is None
        assert 'kept":true' not in outcome.data.model_dump_json(), "nor centring_kept, nor a net's"
    assert write.bytes_after is None
    assert write.verdict is Verdict.REFUSE_CHANGED
    assert write.reason.startswith(f"{board.name} was changed since it was read; nothing was written, run the command")
    assert not list(board.parent.glob("*.bak"))


# --- commands that start no program but git ----------------------------------------------------


@dataclass(frozen=True)
class _Quiet:
    """A command that starts only git: its board's text and how to run it, forced or not."""

    text: str
    run: Callable[[Path, bool], Outcome]


def _judge(board: Path, force: bool) -> Outcome:
    del force  # judge-moves has no such option: its board is a copy, which it always may overwrite
    request = MovesRequest(moves=(PartMove("R2", shift=(-20.0, 0.0)),), order=OrderRequest(), keep=Keep.BETTER)
    return judge_board_moves(board, request, settings=KrtSettings(repository=""))


_TEXTS = TextsInput.model_validate({"parts": [{"ref": "R1", "text": "IN", "side": "front"}]})
QUIET = {
    "move": _Quiet(
        test_footprint_move.BOARD,
        lambda board, force: move_board_footprint(board, move=FootprintMove("R1", rotate=90), force=force),
    ),
    "rename-net": _Quiet(
        test_net_rename.BOARD,
        lambda board, force: rename_board_net(board, old="RESET", new="NRST", force=force),
    ),
    "place-labels": _Quiet(_LABELLED, lambda board, force: place_board_labels(board, force=force)),
    "place-texts": _Quiet(_LABELLED, lambda board, force: place_board_texts(board, _TEXTS, force=force)),
    "judge-moves": _Quiet(FOUR, _judge),
}


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("name", QUIET)
def test_a_command_that_starts_only_git_keeps_a_change_made_during_its_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, force: bool
) -> None:
    quiet = QUIET[name]
    board = _written(tmp_path, quiet.text)
    before = board.read_bytes()
    _git_that(tmp_path / "bin", _append(board), monkeypatch, from_call=2)  # the first call is the check before the read
    _assert_kept(quiet.run(board, force), board, before + _EDIT, reports=name == "judge-moves")


@pytest.mark.parametrize("name", QUIET)
def test_a_command_that_starts_only_git_takes_windows_line_ends_for_no_change(tmp_path: Path, name: str) -> None:
    quiet = QUIET[name]
    board = _written(tmp_path, quiet.text)
    _windows_line_ends(board)
    outcome = quiet.run(board, False)
    assert outcome.answer is Answer.YES, outcome.data
    assert board.with_name("b.kicad_pcb.bak").exists()


def test_apply_review_keeps_a_change_made_while_it_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    board = four_board(tmp_path / "p")
    proposal = proposal_beside(board)
    before = board.read_bytes()
    _git_that(tmp_path / "bin", _append(board), monkeypatch, from_call=1)  # it asks the guard only when it writes
    outcome = apply_review(proposal.folder, settings=KrtSettings(repository=""), force=True)
    _assert_kept(outcome, board, before + _EDIT, reports=False)


#: ``board apply-review`` with a change of the board (the second argument) the moment the stored board (the third) is
#: opened once the board's own hash was taken: Python reports every file it opens to an audit hook.
_CHANGED_AFTER_THE_HASH = """
import os, sys
board, stored = sys.argv[1:3]
seen = []
def opened(event, args):
    if event != "open" or not isinstance(args[0], (str, os.PathLike)) or "changed" in seen:
        return
    path = os.fspath(args[0])
    if path == stored and board in seen:
        seen.append("changed")
        with open(board, "ab") as stream:
            stream.write(b"\\n")
    elif path == board:
        seen.append(board)
sys.addaudithook(opened)
from kicad_skill.adapters.cli.main import main
from kicad_skill.composition import build_production
raise SystemExit(main(sys.argv[3:], services_factory=build_production))
"""


def test_apply_review_hashes_the_board_it_read_once_more(tmp_path: Path) -> None:
    board = four_board(tmp_path / "p")
    proposal = proposal_beside(board)
    before = board.read_bytes()
    words = ["board", "apply-review", str(proposal.folder), "--force", "--json"]
    done = run_tool([sys.executable, "-c", _CHANGED_AFTER_THE_HASH, str(board), str(proposal.board), *words])
    assert board.read_bytes() == before + _EDIT, done.stdout + done.stderr
    data = json.loads(done.stdout)["data"]
    assert (done.returncode, data["step"], data["changed"]) == (1, "inputs-changed", [board.name])


def test_apply_review_takes_a_board_with_windows_line_ends(tmp_path: Path) -> None:
    board = four_board(tmp_path / "p")
    _windows_line_ends(board)
    outcome = apply_review(proposal_beside(board).folder, settings=KrtSettings(repository=""))
    assert isinstance(outcome.data, ApplyReviewData)
    assert (outcome.answer, outcome.data.step) == (Answer.YES, ApplyStep.WRITTEN)


# --- the placer -------------------------------------------------------------------------------

#: One stand-in for every script of the placer: each writes the file the next one reads, the placer its seed 0.
_PLACER = """import json, subprocess, sys
from pathlib import Path
name, args = Path(sys.argv[0]).name, sys.argv[1:]
if name == "make_unplaced.py":
    Path(args[1]).write_bytes(Path(args[0]).read_bytes())
elif name == "check_floorplan.py":
    Path(args[args.index("--emit-intent") + 1]).write_text("{}")
elif name == "place_simple.py":
    Path(args[1].format(seed=0)).write_bytes(Path(args[0]).read_bytes())
    subprocess.run(CHANGE, shell=True, check=True)
"""


def _placer_that(cache: Path, change: str) -> KrtSettings:
    """A router build whose placer leaves every part where it is and runs the shell command ``change``."""
    settings = fake_build(cache)
    (route,) = cache.glob("*/src/py_router/route.py")
    src = route.parents[1]
    scripts = src / ".claude" / "skills" / "plan-pcb-placement" / "scripts"
    tools = src / "py_tools"
    for path in (
        scripts / "make_unplaced.py",
        tools / "check_floorplan.py",
        tools / "check_groups.py",
        src / "py_placer" / "place_simple.py",
    ):
        _program(path, _PLACER.replace("CHANGE", json.dumps(change)))
    return settings


def _placed(board: Path, settings: KrtSettings) -> Outcome:
    request = PlaceRequest(order=OrderRequest(given=BLOCKS), seeds="0", jobs=1, place_only=True)
    return place_board_auto(board, request=request, settings=settings, force=True)


def test_place_auto_keeps_a_change_made_while_the_placer_runs(tmp_path: Path) -> None:
    board = _written(tmp_path, FOUR)
    before = board.read_bytes()
    outcome = _placed(board, _placer_that(tmp_path / "cache", _append(board)))
    _assert_kept(outcome, board, before + _EDIT, reports=True)
    assert isinstance(outcome.data, PlaceData)
    assert [seed.seed for seed in outcome.data.seeds] == [0] and len(outcome.data.steps) == 4


def _logged_out(tmp_path: Path) -> LlmRepairRequest:
    """An LLM repair whose agent, a stand-in, says that it is not logged in."""
    script = _program(tmp_path / "agent.py", "import sys\nsys.stderr.write('Not logged in')\nsys.exit(1)\n")
    return LlmRepairRequest(roles_file=None, settings=AgentSettings(agent=(sys.executable, str(script))))


class TestAFailedRepair:
    pytestmark = needs_cli_and_footprints

    def _run(self, tmp_path: Path, change: str) -> Outcome:
        request = PlaceRequest(
            order=OrderRequest(given=BLOCKS), seeds="0", jobs=1, place_only=True, llm=_logged_out(tmp_path)
        )
        settings = _placer_that(tmp_path / "cache", change)
        return place_board_auto(_written(tmp_path, FOUR), request=request, settings=settings, force=True)

    def test_beside_a_refused_write_it_stays_in_the_report_and_nothing_says_the_seed_was_written(
        self, tmp_path: Path
    ) -> None:
        board = tmp_path / "p" / "b.kicad_pcb"
        outcome = self._run(tmp_path, _append(board))
        _assert_kept(outcome, board, FOUR.encode("utf-8") + _EDIT, reports=True)
        assert isinstance(outcome.data, PlaceData) and outcome.data.llm is not None
        assert "Not logged in" in outcome.data.llm.failed

    def test_beside_a_write_it_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(AgentRunError, match=r"Not logged in.*seed 0 was written"):
            self._run(tmp_path, ":")


def test_place_auto_takes_windows_line_ends_for_no_change(tmp_path: Path) -> None:
    board = _written(tmp_path, FOUR)
    _windows_line_ends(board)
    data = _placed(board, _placer_that(tmp_path / "cache", ":")).data
    assert isinstance(data, PlaceData) and data.write is not None


# --- commands that start KiCad ----------------------------------------------------------------

#: From R2.2 to R4.1 of the ring board, with a square corner.
_CORNER = [(35.16, 22.0), (40.0, 22.0), (40.0, 40.0)]
_ONE_PASS = {"passes": [{"nets": ["S"], "reroute": True}], "keep": "always"}
_ONE_ROUTE = {"net": "A", "width": 0.3, "legs": [{"layer": "F.Cu", "points": [(10, 47), (15, 47)]}]}
_ROUTE_S = RouteRequest(action=RouteAction.ROUTE, scope=RouteScope(kind=ScopeKind.NETS, names=("S",)))
_UNDO_S = RouteRequest(action=RouteAction.UNDO, scope=RouteScope(kind=ScopeKind.NETS, names=("S",)))
_MOVE_R1 = (PartMove("R1", shift=(0.0, 2.0)),)

#: What each command does to the ring board with net ``S`` drawn, every one of them so that it writes the board.
WITH_KICAD: dict[str, Callable[[Path, KrtSettings], Outcome]] = {
    "draw-routes": lambda board, _: draw_board_routes(
        board, DrawInput.model_validate({"routes": [_ONE_ROUTE], "keep": "always"}), force=True
    ),
    "steer-routes": lambda board, krt: steer_board_routes(
        board, SteerInput.model_validate(_ONE_PASS), settings=krt, force=True
    ),
    "apply-moves": lambda board, krt: apply_board_moves(
        board, MovesRequest(moves=_MOVE_R1, order=OrderRequest(), keep=Keep.ALWAYS), settings=krt, force=True
    ),
    "finish-tracks": lambda board, _: finish_board_tracks(board, nets=["S"], force=True),
    "round-bends": lambda board, _: round_board_bends(board, force=True),
    "ground-vias": lambda board, _: place_ground_vias(board, GroundViasInput(spacing=8.0), force=True),
    "drc-refill": lambda board, _: refill_zones(board, force=True),
    "route": lambda board, krt: route_board(board, request=_ROUTE_S, settings=krt, force=True, keep_partial=True),
    "route-undo": lambda board, krt: route_board(board, request=_UNDO_S, settings=krt, force=True),
    "route-all": lambda board, krt: route_board_ordered(
        board, order=OrderRequest(), settings=krt, force=True, keep_partial=True
    ),
}


def _routed_ring(folder: Path) -> Path:
    board = ring_board(folder / "p" / "b.kicad_pcb", nets=NETS)
    corners = itertools.pairwise(_CORNER)
    tracks = [
        f'\t(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.3) (layer "F.Cu") (net "S"))\n'
        for (x0, y0), (x1, y1) in corners
    ]
    board.write_text(insert_items(board.read_text(encoding="utf-8"), tracks), encoding="utf-8")
    return board


def _board_for(name: str, folder: Path) -> Path:
    """The routed ring board; for the command that lays ground vias with a pour of ``GND`` on both sides."""
    board = _routed_ring(folder)
    return poured(board) if name == "ground-vias" else board


class TestWithKicad:
    pytestmark = needs_cli_and_footprints

    @pytest.mark.parametrize("name", WITH_KICAD)
    def test_a_change_made_while_kicad_runs_is_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        board = _board_for(name, tmp_path)
        before = board.read_bytes()
        _kicad_that(tmp_path / "bin", _append(board), monkeypatch)
        outcome = WITH_KICAD[name](board, fake_build(tmp_path / "cache"))
        _assert_kept(outcome, board, before + _EDIT, reports=name != "drc-refill")
        report = outcome.data.model_dump()
        shown = [report.get(field) for field in ("after", "drc", "runs")]
        assert name == "drc-refill" or any(shown), "what the run found stays"

    @pytest.mark.parametrize("name", WITH_KICAD)
    def test_windows_line_ends_are_no_change(self, tmp_path: Path, name: str) -> None:
        board = _board_for(name, tmp_path)
        _windows_line_ends(board)
        outcome = WITH_KICAD[name](board, fake_build(tmp_path / "cache"))
        assert not isinstance(outcome.data, RefusedData), outcome.data.write.reason
        assert board.with_name("b.kicad_pcb.bak").exists()

    def test_the_text_output_shows_the_report_and_the_reason_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        board = _routed_ring(tmp_path)
        _kicad_that(tmp_path / "bin", _append(board), monkeypatch)
        fake_build(tmp_path / "cache")
        words = ["--set", f"krt.cache_dir={tmp_path / 'cache'}", "route", "undo", str(board), "S", "--force"]
        done = CliRunner().invoke(cli, words, obj=build_testing)
        assert done.exit_code == 1
        assert done.stdout.count("was changed since it was read") == 1
        assert "net(s) changed" in done.stdout and "DRC: " in done.stdout

    def test_a_routed_copy_judged_better_keeps_a_change_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A track 0.1 mm beside the first pad of R1 is a DRC error the move ends, so the copy is judged better."""
        board = _routed_ring(tmp_path)
        beside = (
            '\t(segment (start 9.7 8.975) (end 10.3 8.975) (width 0.25) (locked yes) (layer "F.Cu") (net "BESIDE"))\n'
        )
        board.write_text(insert_items(board.read_text(encoding="utf-8"), [beside]), encoding="utf-8")
        before = board.read_bytes()
        _kicad_that(tmp_path / "bin", _append(board), monkeypatch)
        moves = MovesRequest(moves=_MOVE_R1, order=OrderRequest(), keep=Keep.BETTER)
        outcome = judge_board_moves(board, moves, settings=fake_build(tmp_path / "cache"))
        _assert_kept(outcome, board, before + _EDIT, reports=True)
        assert isinstance(outcome.data, JudgeData) and outcome.data.moves is not None
        moves = outcome.data.moves
        assert (moves.kept, moves.write, moves.not_written) == (False, outcome.data.write, outcome.data.not_written)
        assert moves.after is not None

    def test_of_a_route_and_a_move_at_once_the_move_that_finishes_first_stands(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The real ``board move`` runs from start to end while the route, which has read the board, is in its DRC."""
        board, alone = _routed_ring(tmp_path), _routed_ring(tmp_path / "alone")
        turn = FootprintMove("R1", rotate=90)
        assert move_board_footprint(alone, move=turn).answer is Answer.YES
        words = [sys.executable, "-m", "kicad_skill", "board", "move", str(board), "R1", "--rotate", "90"]
        said = tmp_path / "move.log"
        change = f"{shlex.join(words)} > {shlex.quote(str(said))} 2>&1"
        _kicad_that(tmp_path / "bin", change, monkeypatch)
        settings = fake_build(tmp_path / "cache")
        routed = route_board(board, request=_ROUTE_S, settings=settings, keep_partial=True)
        assert board.read_bytes() == alone.read_bytes(), said.read_text(encoding="utf-8")
        assert routed.answer is Answer.NO and isinstance(routed.data, RouteData)
        assert routed.data.write is not None and routed.data.runs and routed.data.drc is not None
        assert routed.data.write.verdict is Verdict.REFUSE_CHANGED
        again = route_board(board, request=_ROUTE_S, settings=settings, keep_partial=True)
        assert isinstance(again.data, RouteData) and again.data.write is not None and again.data.write.written, (
            "run again as the refusal says"
        )
