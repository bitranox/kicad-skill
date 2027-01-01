"""The schematic review's judge runs the user's generator with a change list and keeps the list only when better.

The generator is ``stand_in_generator.py``, run by this Python as a real subprocess: it draws its chain with a
symbol of its own and writes it with kicad_skill, so the change list, the output folder and the receipt travel as
they do for a user's generator. The two checks that need KiCad (the netlist kicad-cli exports, its ERC) come in
through the judge's ``checks`` seam as a stand-in; test_schematic_judge_kicad runs the real ones. Nothing of
kicad_skill is patched, and no test here needs KiCad.

The chain's lint: R2 moved 12 grid steps right has 3 lint errors and a warning, 2 steps none, and 20 steps drags
its wire over the OUT wire, which the pass refuses (test_schematic_changes measures each).
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import select
import subprocess
import sys
import threading
import time
import tracemalloc
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import pytest
from stand_in_generator import FAILURE, OTHER_VERSION
from time_limits import HANG_GUARD

from kicad_skill import __init__conf__
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT
from kicad_skill.adapters.kicad_files.schematic_files import DESIGN_OUT_VARIABLE, SHEET_CHANGES_VARIABLE
from kicad_skill.adapters.kicad_files.sheet_changes import SHEET_CHANGES, MoveEntry
from kicad_skill.adapters.operations.llm_runner import PROPOSALS, JournalEnvelope, iter_journal
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.schematic_judge import (
    BEST_CHANGES,
    BEST_FOLDER,
    LOG_BYTES,
    LOG_LINES,
    SETUP,
    GeneratorFailedError,
    GeneratorRun,
    GeneratorSetup,
    GeneratorTimeoutError,
    JudgeBest,
    ProposalsWorkspaceError,
    RealFolderWrittenError,
    ReceiptMissingError,
    ReceiptProtocolError,
    SchematicJudgeData,
    SchematicKey,
    judge_calls,
    judge_changes,
    read_best,
    read_setup,
    run_generator,
    write_best,
)

if TYPE_CHECKING:
    from collections.abc import Callable

STAND_IN = Path(__file__).with_name("stand_in_generator.py")
HANG_STAND_IN = Path(__file__).with_name("stand_in_hang.py")
TOP = "top.kicad_sch"
R2_AT = [76.2, 50.8]
CLEAN = SchematicKey(refused=0, erc_errors=0, lint_errors=0, lint_warnings=0, crossings=0)
#: R2 moved 12 steps right: the lint the receipt counts.
CROWDED = SchematicKey(refused=0, erc_errors=0, lint_errors=3, lint_warnings=1, crossings=0)

#: The crossing drawing's lint with R2 moved 6 grid steps down: a warning and two crossings.
CROSSED = SchematicKey(refused=0, erc_errors=0, lint_errors=0, lint_warnings=1, crossings=2)

_T = TypeVar("_T")

pytestmark = pytest.mark.os_agnostic


def attempt(call: Callable[[], _T]) -> _T | Exception:
    """What ``call`` returns, or the exception it raised, so a wrong outcome fails an assertion rather than the run."""
    try:
        return call()
    except Exception as error:  # the caller asserts which outcome it was
        return error


def move(steps: int, down: int = 0) -> dict[str, Any]:
    """R2 moved ``steps`` grid steps right and ``down`` down, as a change list holds it."""
    dx, dy = round(steps * 1.27, 2), round(down * 1.27, 2)
    return {"kind": "move", "sheet": TOP, "ref": "R2", "unit": 1, "from": R2_AT, "dx": dx, "dy": dy}


def change_list(path: Path, *entries: dict[str, Any]) -> Path:
    path.write_text(json.dumps({"changes": list(entries)}), encoding="utf-8")
    return path


@dataclass
class Checks:
    """The KiCad checks' stand-in: the answers given, the roots asked about."""

    same: bool = True
    erc: int = 0
    roots: list[Path] = field(default_factory=list[Path])
    #: Netlist answers given first, one per check, before ``same`` answers the rest.
    answers: list[bool] = field(default_factory=list[bool])

    def netlist_same(self, netlist: Path, root: Path) -> bool:
        del netlist
        self.roots.append(root)
        return self.answers.pop(0) if self.answers else self.same

    def erc_errors(self, root: Path) -> int:
        self.roots.append(root)
        return self.erc


@dataclass(frozen=True)
class Workspace:
    """A review's workspace: the setup staged, the real root in a folder of its own."""

    folder: Path
    root: Path
    setup: GeneratorSetup


def workspace(
    tmp_path: Path,
    mode: str = "honest",
    *,
    approved: tuple[dict[str, Any], ...] | None = None,
    timeout: float = HANG_GUARD,
    extra: tuple[str, ...] = (),
    script: Path | None = None,
) -> Workspace:
    """A workspace whose setup runs ``script`` (the full stand-in by default) in ``mode``, ``approved`` its approved
    list (``None``: none)."""
    folder, real = tmp_path / "ws", tmp_path / "real"
    folder.mkdir(parents=True)
    real.mkdir()
    root = real / TOP
    changes = None if approved is None else str(change_list(real / SHEET_CHANGES, *approved))
    setup = GeneratorSetup(
        argv=(sys.executable, str(script or STAND_IN), str(root), mode, *extra),
        workdir=str(tmp_path),
        root=str(root),
        netlist=str(tmp_path / "board.net"),
        changes=changes,
        timeout=timeout,
    )
    (folder / SETUP).write_text(setup.model_dump_json(), encoding="utf-8")
    return Workspace(folder, root, setup)


def judged(ws: Workspace, *entries: dict[str, Any], checks: Checks | None = None) -> SchematicJudgeData:
    candidate = change_list(ws.folder / f"candidate-{len(list(ws.folder.iterdir()))}.json", *entries)
    outcome = judge_changes(candidate, workspace=ws.folder, checks=checks or Checks())
    assert isinstance(outcome.data, SchematicJudgeData)
    assert outcome.answer is (Answer.YES if outcome.data.kept else Answer.NO)
    return outcome.data


def hashes(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


def test_each_part_of_the_key_outranks_every_later_one() -> None:
    key = SchematicKey(refused=1, erc_errors=2, lint_errors=3, lint_warnings=4, crossings=5)
    assert key.key() == (1, 2, 3, 4, 5)


def test_an_erc_error_outranks_lint_errors(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    write_best(ws.folder, JudgeBest(key=CROWDED))
    data = judged(ws, move(2), checks=Checks(erc=1))
    assert (data.after.erc_errors, data.after.lint_errors, data.kept) == (1, 0, False)


def test_a_better_list_is_kept_with_its_sheets_and_its_key(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    data = judged(ws, move(2))
    assert (data.before, data.after, data.kept, data.applied) == (CROWDED, CLEAN, True, 1)
    proposals = ws.folder / PROPOSALS
    kept = json.loads((proposals / BEST_CHANGES).read_text(encoding="utf-8"))
    assert kept["changes"] == [{**move(2), "dy": 0.0}]
    assert data.best == str(proposals / BEST_CHANGES)
    assert sorted(p.name for p in (proposals / BEST_FOLDER).iterdir()) == [RECEIPT, "top.kicad_pro", TOP]
    assert "(at 78.74 50.8" in (proposals / BEST_FOLDER / TOP).read_text(encoding="utf-8")
    sha = hashlib.sha256((proposals / BEST_CHANGES).read_bytes()).hexdigest()
    assert read_best(ws.folder) == JudgeBest(key=CLEAN, changes_sha256=sha)


#: The IN label one grid step left: an approved entry a candidate that only moves R2 does not name.
IN_LEFT: dict[str, Any] = {"kind": "label", "sheet": TOP, "net": "IN", "from": [38.1, 50.8], "dx": -1.27, "dy": 0}


def test_a_candidate_is_judged_merged_with_the_approved_entries_it_does_not_replace(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12), IN_LEFT))
    data = judged(ws, move(2))
    merged = [{**IN_LEFT, "dy": 0.0}, {**move(2), "dy": 0.0}]
    assert [entry.model_dump(mode="json", by_alias=True) for entry in data.changes] == merged
    assert [entry.model_dump(mode="json", by_alias=True) for entry in data.restored] == merged[:1]
    assert (data.applied, data.kept) == (2, True)
    kept = json.loads((ws.folder / PROPOSALS / BEST_CHANGES).read_text(encoding="utf-8"))
    assert kept["changes"] == merged


def test_a_candidate_naming_every_approved_entry_is_judged_as_it_is(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12), IN_LEFT))
    data = judged(ws, {**IN_LEFT, "dx": -2.54}, move(2))
    dumped = [entry.model_dump(mode="json", by_alias=True) for entry in data.changes]
    assert (dumped, data.restored) == ([{**IN_LEFT, "dx": -2.54}, {**move(2), "dy": 0.0}], ())


def test_a_candidate_with_two_entries_for_one_thing_is_refused_naming_it(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    candidate = change_list(ws.folder / "twice.json", move(2), move(4))
    error = attempt(lambda: judge_changes(candidate, workspace=ws.folder, checks=Checks()))
    assert isinstance(error, InputError), error
    assert f"{candidate} holds two entries for the move of R2 unit 1 on {TOP} (entries 0 and 1)" in str(error)


def test_a_list_only_as_good_as_the_best_is_not_kept(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    assert judged(ws, move(2)).kept
    best = read_best(ws.folder)
    again = judged(ws, move(2))
    assert (again.before, again.after, again.kept, again.best) == (CLEAN, CLEAN, False, None)
    assert read_best(ws.folder) == best


def test_a_worse_list_is_not_kept_and_leaves_the_best_alone(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    data = judged(ws, move(20))
    assert (data.after.refused, data.kept) == (1, False)
    assert [(e.index, e.reason.value if e.reason else None) for e in data.refused] == [(0, "wire-overlap")]
    assert not (ws.folder / PROPOSALS).exists()
    assert read_best(ws.folder) == JudgeBest(key=CROWDED)


def test_a_stale_entry_counts_as_refused(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    data = judged(ws, move(2), {**move(2), "ref": "R9"})
    assert (data.after.refused, [e.index for e in data.stale], data.kept) == (1, [1], False)


def test_a_staged_best_key_is_the_one_to_beat_and_no_extra_run_is_made(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    staged = SchematicKey(refused=0, erc_errors=0, lint_errors=0, lint_warnings=0, crossings=1)
    write_best(ws.folder, JudgeBest(key=staged))
    checks = Checks()
    data = judged(ws, move(2), checks=checks)
    assert (data.before, data.kept) == (staged, True)
    assert len(checks.roots) == 2  # the candidate's two checks only: the approved list was not judged again


def test_without_a_best_key_the_approved_list_is_judged_first_and_stored(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    checks = Checks()
    data = judged(ws, move(12), checks=checks)
    assert (data.before, data.after, data.kept) == (CROWDED, CROWDED, False)
    assert read_best(ws.folder) == JudgeBest(key=CROWDED)
    assert len(checks.roots) == 4 and checks.roots[0] != checks.roots[2]


def test_without_an_approved_list_the_generator_s_own_drawing_is_the_one_to_beat(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    data = judged(ws, move(12))
    assert (data.before, data.after, data.kept) == (CLEAN, CROWDED, False)


def test_the_crossings_after_the_list_enter_the_key(tmp_path: Path) -> None:
    ws = workspace(tmp_path, "crossing")
    data = judged(ws, move(0, 6))
    assert (data.before, data.after, data.kept) == (CLEAN, CROSSED, False)


def test_the_netlist_mismatch_and_the_erc_errors_enter_the_key(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    write_best(ws.folder, JudgeBest(key=CLEAN))
    data = judged(ws, move(2), checks=Checks(same=False, erc=2))
    assert (data.after.refused, data.after.erc_errors, data.netlist_same, data.kept) == (1, 2, False, False)


def test_a_list_whose_sheets_join_other_pins_is_never_kept_however_low_its_key(tmp_path: Path) -> None:
    """The best key so far counts two refusals; a list with none that breaks the netlist counts one."""
    ws = workspace(tmp_path, approved=(move(12),))
    staged = JudgeBest(key=SchematicKey(refused=2, erc_errors=0, lint_errors=0, lint_warnings=0, crossings=0))
    write_best(ws.folder, staged)
    data = judged(ws, move(2), checks=Checks(same=False))
    assert (data.before.refused, data.after.refused, data.netlist_same) == (2, 1, False)
    assert (data.kept, data.best) == (False, None)
    assert not (ws.folder / PROPOSALS).exists()
    assert read_best(ws.folder) == staged


def test_a_later_better_list_replaces_the_kept_sheets_whole(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    assert judged(ws, move(2), checks=Checks(erc=2)).kept
    planted = ws.folder / PROPOSALS / BEST_FOLDER / "planted.txt"
    planted.write_text("left behind", encoding="utf-8")
    data = judged(ws, move(4), checks=Checks(erc=1))
    assert (data.before.erc_errors, data.after.erc_errors, data.kept) == (2, 1, True)
    assert not planted.exists()
    kept = json.loads((ws.folder / PROPOSALS / BEST_CHANGES).read_text(encoding="utf-8"))
    assert kept["changes"][0]["dx"] == 5.08


@pytest.mark.skipif(sys.platform == "win32", reason="a symbolic link needs a privilege on Windows")
def test_a_link_planted_where_the_kept_list_goes_is_replaced_never_followed(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    outside = tmp_path / "outside.json"
    outside.write_text("untouched", encoding="utf-8")
    nowhere = tmp_path / "nowhere.json"
    (ws.folder / PROPOSALS).mkdir()
    (ws.folder / PROPOSALS / BEST_CHANGES).symlink_to(nowhere)
    (ws.folder / PROPOSALS / BEST_FOLDER).symlink_to(tmp_path, target_is_directory=True)
    candidate = change_list(ws.folder / "candidate.json", move(2))
    outcome = attempt(lambda: judge_changes(candidate, workspace=ws.folder, checks=Checks()))
    assert not nowhere.exists()
    assert outside.read_text(encoding="utf-8") == "untouched"
    assert (tmp_path / "real").is_dir()
    assert isinstance(outcome, Outcome), outcome
    assert outcome.answer is Answer.YES
    assert not (ws.folder / PROPOSALS / BEST_CHANGES).is_symlink()
    assert not (ws.folder / PROPOSALS / BEST_FOLDER).is_symlink()


def test_the_program_and_the_setup_s_paths_run_from_its_working_folder(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    setup = ws.setup.model_copy(
        update={"argv": (sys.executable, STAND_IN.name, "real-root.kicad_sch"), "workdir": str(tmp_path / "gen")}
    )
    (tmp_path / "gen").mkdir()
    (tmp_path / "gen" / STAND_IN.name).write_bytes(STAND_IN.read_bytes())
    setup = setup.model_copy(update={"root": "real-root.kicad_sch"})
    out = tmp_path / "out"
    out.mkdir()
    run = attempt(lambda: run_generator(setup, changes=change_list(tmp_path / "list.json"), out=out))
    assert isinstance(run, GeneratorRun), run
    assert run.root == out.resolve() / "real-root.kicad_sch"
    assert run.root.is_file()


def test_the_data_holds_the_list_as_judged_in_the_file_s_shape(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    r1 = {**move(4), "ref": "R1", "from": [50.8, 50.8]}
    data = judged(ws, move(2), r1)
    assert [e.model_dump(mode="json") for e in data.changes] == [move(2), r1]


def test_a_malformed_candidate_is_refused_before_the_generator_runs(tmp_path: Path) -> None:
    ws = workspace(tmp_path, "fails")
    write_best(ws.folder, JudgeBest(key=CLEAN))
    candidate = change_list(ws.folder / "candidate.json", {**move(2), "dx": 1.0})
    with pytest.raises(InputError, match="grid"):
        judge_changes(candidate, workspace=ws.folder, checks=Checks())


def test_a_workspace_without_a_setup_is_refused(tmp_path: Path) -> None:
    candidate = change_list(tmp_path / "candidate.json", move(2))
    with pytest.raises(InputError, match="schematic setup"):
        judge_changes(candidate, workspace=tmp_path, checks=Checks())


def _planted_workspace(ws: Workspace, folder: Path, ran: Path) -> Path:
    """A workspace the agent set up in ``folder``: a setup whose generator would record that it ran in ``ran``."""
    folder.mkdir(parents=True, exist_ok=True)
    argv = (sys.executable, "-c", f"open({str(ran)!r}, 'w').close()")
    (folder / SETUP).write_text(ws.setup.model_copy(update={"argv": argv}).model_dump_json(), encoding="utf-8")
    return change_list(folder / "candidate.json", move(2))


@pytest.mark.parametrize("below", [(), ("a", "b")], ids=["in-proposals", "nested-below-proposals"])
def test_a_workspace_at_or_under_the_proposals_folder_of_a_setup_is_refused_before_anything_runs(
    tmp_path: Path, below: tuple[str, ...]
) -> None:
    ws = workspace(tmp_path)
    folder, ran = Path(ws.folder, PROPOSALS, *below), tmp_path / "ran"
    candidate = _planted_workspace(ws, folder, ran)
    error = attempt(lambda: judge_changes(candidate, workspace=folder, checks=Checks()))
    assert type(error) is ProposalsWorkspaceError, error
    assert (error.path, str(folder.resolve()) in str(error)) == (folder.resolve(), True)
    assert not ran.exists()


def test_a_workspace_is_refused_before_its_setup_or_its_candidate_is_read(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    folder = ws.folder / PROPOSALS
    folder.mkdir()
    (folder / SETUP).write_text("not json", encoding="utf-8")
    candidate = folder / "candidate.json"
    candidate.write_text("not json either", encoding="utf-8")
    error = attempt(lambda: judge_changes(candidate, workspace=folder, checks=Checks()))
    assert type(error) is ProposalsWorkspaceError, error


def test_a_folder_named_proposals_with_no_setup_above_it_is_a_workspace_like_any_other(tmp_path: Path) -> None:
    ws = workspace(tmp_path / PROPOSALS)
    write_best(ws.folder, JudgeBest(key=CROWDED))
    assert judged(ws, move(2)).kept


@pytest.mark.parametrize(
    ("update", "problem"),
    [
        ({"argv": []}, "argv"),
        ({"timeout": 3601}, "timeout"),
        ({"timeout": 0}, "timeout"),
        ({"root": "a\x00b.kicad_sch"}, "NUL"),
        ({"shell": True}, "shell"),
    ],
    ids=["empty-argv", "timeout-over-an-hour", "no-timeout", "nul-in-a-path", "unknown-key"],
)
def test_a_malformed_setup_is_refused(tmp_path: Path, update: dict[str, Any], problem: str) -> None:
    ws = workspace(tmp_path)
    held = {**json.loads((ws.folder / SETUP).read_text(encoding="utf-8")), **update}
    (ws.folder / SETUP).write_text(json.dumps(held), encoding="utf-8")
    with pytest.raises(InputError, match=problem):
        read_setup(ws.folder / SETUP)


def _run(ws: Workspace, base: Path, *entries: dict[str, Any]) -> Path:
    """Run the generator once with ``entries`` into a fresh folder under ``base``; return the folder."""
    out = base / "out"
    out.mkdir(parents=True)
    run_generator(ws.setup, changes=change_list(base / "list.json", *entries), out=out)
    return out


def test_the_generator_writes_into_the_output_folder_and_the_variables_stay_in_its_environment(
    tmp_path: Path,
) -> None:
    ws = workspace(tmp_path)
    out = _run(ws, tmp_path, move(2))
    assert sorted(p.name for p in out.iterdir()) == [RECEIPT, "top.kicad_pro", TOP]
    assert list(ws.root.parent.iterdir()) == []
    assert DESIGN_OUT_VARIABLE not in os.environ
    assert SHEET_CHANGES_VARIABLE not in os.environ


@pytest.mark.skipif(sys.prefix == sys.base_prefix, reason="the suite runs outside a venv: no environment to skip")
def test_the_generator_runs_with_kicad_skill_s_own_environment_taken_off_its_path(tmp_path: Path) -> None:
    own = Path(sys.prefix, "Scripts" if sys.platform == "win32" else "bin")
    later = tmp_path / "later"
    shows_path = "import os, sys; print('PATH=' + os.environ['PATH']); sys.exit(3)"
    setup = workspace(tmp_path).setup.model_copy(update={"argv": (sys.executable, "-c", shows_path)})
    env = {**os.environ, "PATH": os.pathsep.join((str(own), str(later)))}
    out = tmp_path / "out"
    out.mkdir()
    error = attempt(lambda: run_generator(setup, changes=change_list(tmp_path / "l.json"), out=out, env=env))
    assert isinstance(error, GeneratorFailedError), error
    assert f"PATH={later}" in error.log.splitlines()


@pytest.mark.parametrize(
    ("mode", "before", "files"),
    [
        ("ignores-out", None, ("top.kicad_pro", TOP)),
        ("ignores-out", TOP, ("top.kicad_pro", TOP)),
        ("cleans-real", "old.kicad_sch", ("old.kicad_sch",)),
    ],
    ids=["added", "changed", "removed"],
)
def test_a_generator_that_writes_the_real_folder_is_refused_naming_the_files(
    tmp_path: Path, mode: str, before: str | None, files: tuple[str, ...]
) -> None:
    ws = workspace(tmp_path, mode)
    if before is not None:
        (ws.root.parent / before).write_text("(kicad_sch an older drawing)", encoding="utf-8")
    (ws.root.parent / "notes.txt").write_text("a file no design write touches", encoding="utf-8")
    error = attempt(lambda: _run(ws, tmp_path, move(2)))
    assert isinstance(error, RealFolderWrittenError), error
    assert "KICAD_SKILL_DESIGN_OUT" in str(error)
    assert "the generator writes with Sheet.write" in str(error)
    assert error.files == files


def test_a_generator_that_ignores_the_folder_but_changes_nothing_is_refused_by_its_missing_receipt(
    tmp_path: Path,
) -> None:
    ws = workspace(tmp_path, "ignores-out")
    first = attempt(lambda: _run(ws, tmp_path / "first"))
    assert isinstance(first, RealFolderWrittenError), first
    # The real folder now holds the generator's own drawing: writing it again changes no byte.
    error = attempt(lambda: _run(ws, tmp_path, move(2)))
    assert isinstance(error, ReceiptMissingError), error
    assert "does not apply a change list" in str(error)
    assert "the generator writes with Sheet.write" in str(error)


def test_a_generator_that_writes_with_sheet_write_is_refused_naming_it_and_the_real_sheet_is_unchanged(
    tmp_path: Path,
) -> None:
    ws = workspace(tmp_path, "sheet-write")
    ws.root.write_text("(kicad_sch the user's drawing)", encoding="utf-8")
    before = hashes(ws.root.parent)
    error = attempt(lambda: _run(ws, tmp_path, move(2)))
    assert isinstance(error, GeneratorFailedError), error
    assert "a schematic review needs a design written with Schematic.write" in error.log
    assert f"Sheet.write refuses {ws.root}" in error.log
    assert hashes(ws.root.parent) == before


@pytest.mark.parametrize("variable", [DESIGN_OUT_VARIABLE, SHEET_CHANGES_VARIABLE])
def test_sheet_write_refuses_while_either_review_variable_is_set(tmp_path: Path, variable: str) -> None:
    root = tmp_path / TOP
    env = {**os.environ, variable: str(tmp_path)}
    ran = subprocess.run(  # noqa: S603 - this Python running the stand-in
        [sys.executable, str(STAND_IN), str(root), "sheet-write"], env=env, capture_output=True, check=False
    )
    stderr = ran.stderr.decode("utf-8", errors="replace")
    assert ran.returncode != 0
    assert f"SheetWriteInReviewError: Sheet.write refuses {root}: {variable} is set" in stderr
    assert not root.exists()


#: How long a generator held back waits for its ``go``: past every wait of the test that holds it, so it never goes on
#: by itself while the other call still runs. It fails when the time is up, as going on would draw out of turn.
HOLD_GUARD = 3 * HANG_GUARD

#: The judge's own time limit for such a generator, so that it does not kill one that is still held back.
HELD_RUN_TIMEOUT = HOLD_GUARD + HANG_GUARD

#: An honest generator that writes ``started`` and waits for ``go`` before it draws: argv ``root mode started go``.
GATED_GENERATOR = """\
import runpy, sys, time
from pathlib import Path

root, mode, started, go = sys.argv[1:5]
Path(started).write_text("started", encoding="utf-8")
deadline = time.monotonic() + {hold}
while not Path(go).exists():
    if time.monotonic() > deadline:
        sys.exit("held back, and no go came")
    time.sleep(0.02)
sys.argv = [{stand_in!r}, root, mode]
runpy.run_path({stand_in!r}, run_name="__main__")
"""


def _write_once_started(started: Path, sheet: Path, go: Path) -> None:
    """Once ``started`` exists, write ``sheet`` as another program saving it would, then ``go``."""
    deadline = time.monotonic() + HANG_GUARD
    while not started.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    sheet.write_text("(kicad_sch saved by another program)", encoding="utf-8")
    go.write_text("go", encoding="utf-8")


#: An honest generator during whose run KiCad, open on the real root, writes its autosave copy beside it.
AUTOSAVED_GENERATOR = """\
import runpy, sys
from pathlib import Path

root = Path(sys.argv[1])
(root.parent / ("_autosave-" + root.name)).write_text("(kicad_sch autosaved)", encoding="utf-8")
sys.argv = [{stand_in!r}, str(root)]
runpy.run_path({stand_in!r}, run_name="__main__")
"""


def test_an_autosave_kicad_writes_beside_the_real_root_during_a_run_is_not_a_real_sheet_written(
    tmp_path: Path,
) -> None:
    script = tmp_path / "autosaved.py"
    script.write_text(AUTOSAVED_GENERATOR.format(stand_in=str(STAND_IN)), encoding="utf-8")
    ws = workspace(tmp_path, script=script)
    out = _run(ws, tmp_path, move(2))
    assert (out / RECEIPT).is_file()
    assert (ws.root.parent / f"_autosave-{TOP}").is_file(), "the autosave was written during the run"


def test_a_real_sheet_another_process_writes_during_an_honest_run_is_refused_naming_both_causes(
    tmp_path: Path,
) -> None:
    script = tmp_path / "gated.py"
    script.write_text(GATED_GENERATOR.format(stand_in=str(STAND_IN), hold=HOLD_GUARD), encoding="utf-8")
    started, go = tmp_path / "started", tmp_path / "go"
    ws = workspace(tmp_path, script=script, extra=(str(started), str(go)), timeout=HELD_RUN_TIMEOUT)
    # This test's process is the other process: it saves the real root while the generator, a child, waits.
    writer = threading.Thread(target=_write_once_started, args=(started, ws.root, go))
    writer.start()
    try:
        error = attempt(lambda: _run(ws, tmp_path, move(2)))
    finally:
        writer.join(timeout=HANG_GUARD)
    assert isinstance(error, RealFolderWrittenError), error
    assert error.files == (TOP,)
    message = str(error)
    assert "ignores KICAD_SKILL_DESIGN_OUT" in message, "the generator's kicad_skill is one cause"
    assert "another process" in message, "a write by another process while the generator ran is the other"


#: The honest stand-in, held back in a call whose process sets RACE_GATE ("started" and "go" joined by os.pathsep):
#: it writes ``started`` and waits for ``go`` before it draws. argv ``root mode``.
RACE_GENERATOR = """\
import os, runpy, sys, time
from pathlib import Path

gate = os.environ.get("RACE_GATE")
if gate:
    started, go = gate.split(os.pathsep)
    Path(started).write_text("started", encoding="utf-8")
    deadline = time.monotonic() + {hold}
    while not Path(go).exists():
        if time.monotonic() > deadline:
            sys.exit("held back, and no go came")
        time.sleep(0.02)
sys.argv = [{stand_in!r}, *sys.argv[1:3]]
runpy.run_path({stand_in!r}, run_name="__main__")
"""

#: The exit code of a judge process whose call answered no; yes exits 0, an error 1.
ANSWERED_NO = 3


def _judge_in_a_process(changes: str, workspace: str, gate: str) -> None:
    """One ``judge_changes`` call in a process of its own, its generator held back when ``gate`` is not empty."""
    if gate:
        os.environ["RACE_GATE"] = gate
    outcome = judge_changes(changes, workspace=Path(workspace), checks=Checks())
    raise SystemExit(0 if outcome.answer is Answer.YES else ANSWERED_NO)


def _wait_for(path: Path, *, seconds: float = HANG_GUARD) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists(), f"{path} did not appear within {seconds:.0f} s"


def test_of_two_overlapping_calls_the_worse_list_judged_last_does_not_replace_the_better_one(tmp_path: Path) -> None:
    script = tmp_path / "race.py"
    script.write_text(RACE_GENERATOR.format(stand_in=str(STAND_IN), hold=HOLD_GUARD), encoding="utf-8")
    ws = workspace(tmp_path, script=script, timeout=HELD_RUN_TIMEOUT)
    write_best(ws.folder, JudgeBest(key=CROWDED))
    better, worse = change_list(tmp_path / "better.json", move(2)), change_list(tmp_path / "worse.json", move(8))
    started, go = tmp_path / "started", tmp_path / "go"
    spawn = multiprocessing.get_context("spawn")
    # The worse call reads the best key (CROWDED) and is held back in its generator while the better one runs
    # through and keeps its list; then it goes on and compares. Two processes, as an agent's parallel calls are.
    held = spawn.Process(target=_judge_in_a_process, args=(str(worse), str(ws.folder), f"{started}{os.pathsep}{go}"))
    held.start()
    try:
        _wait_for(started)
        through = spawn.Process(target=_judge_in_a_process, args=(str(better), str(ws.folder), ""))
        through.start()
        through.join(HANG_GUARD)
        assert through.exitcode == 0, "the better list is kept"
    finally:
        go.write_text("go", encoding="utf-8")
        held.join(HANG_GUARD)
    assert held.exitcode == ANSWERED_NO, "the worse list must beat the key kept meanwhile, and does not"
    assert read_best(ws.folder) == JudgeBest(
        key=CLEAN, changes_sha256=hashlib.sha256((ws.folder / PROPOSALS / BEST_CHANGES).read_bytes()).hexdigest()
    )
    kept = json.loads((ws.folder / PROPOSALS / BEST_CHANGES).read_text(encoding="utf-8"))
    assert kept["changes"] == [{**move(2), "dy": 0.0}]


def test_a_missing_receipt_is_refused(tmp_path: Path) -> None:
    error = attempt(lambda: _run(workspace(tmp_path, "no-receipt"), tmp_path))
    assert isinstance(error, ReceiptMissingError), error
    assert RECEIPT in str(error)


def test_a_receipt_of_another_protocol_is_refused(tmp_path: Path) -> None:
    error = attempt(lambda: _run(workspace(tmp_path, "protocol-2"), tmp_path))
    assert isinstance(error, ReceiptProtocolError), error
    assert "protocol 2, this kicad_skill reads 1" in str(error)
    assert "written by kicad_skill" not in str(error), "one version on both sides names none"


def test_a_receipt_of_another_protocol_from_another_version_names_both_versions(tmp_path: Path) -> None:
    error = attempt(lambda: _run(workspace(tmp_path, "old-protocol"), tmp_path))
    assert isinstance(error, ReceiptProtocolError), error
    expected = f"written by kicad_skill {OTHER_VERSION}, this judge runs kicad_skill {__init__conf__.version}"
    assert expected in str(error)


def test_a_receipt_of_another_shape_from_another_version_names_both_versions(tmp_path: Path) -> None:
    error = attempt(lambda: _run(workspace(tmp_path, "old-shape"), tmp_path))
    assert isinstance(error, InputError), error
    assert "moved_by" in str(error)
    expected = f"written by kicad_skill {OTHER_VERSION}, this judge runs kicad_skill {__init__conf__.version}"
    assert expected in str(error)


def test_a_root_the_generator_does_not_write_is_refused(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    setup = ws.setup.model_copy(update={"root": str(ws.root.with_name("other.kicad_sch"))})
    error = attempt(lambda: _run(Workspace(ws.folder, ws.root, setup), tmp_path))
    assert isinstance(error, GeneratorFailedError), error
    assert "root is top.kicad_sch, not other.kicad_sch" in str(error)


def test_a_failing_generator_s_error_carries_the_end_of_its_output(tmp_path: Path) -> None:
    ws = workspace(tmp_path, "fails", extra=("--noise", "50"))
    error = attempt(lambda: _run(ws, tmp_path))
    assert isinstance(error, GeneratorFailedError), error
    assert "exited with 3" in str(error)
    assert f"this judge runs kicad_skill {__init__conf__.version}" in str(error)
    lines = error.log.splitlines()
    assert lines[-1] == FAILURE
    assert lines[0] == "noise line 31"
    assert len(lines) == LOG_LINES
    assert str(error).endswith(FAILURE)


def test_a_generator_that_cannot_start_is_a_typed_error(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    setup = ws.setup.model_copy(update={"argv": (str(tmp_path / "no-such-program"),)})
    error = attempt(lambda: _run(Workspace(ws.folder, ws.root, setup), tmp_path))
    assert isinstance(error, GeneratorFailedError), error
    assert "cannot start" in str(error)


def test_the_output_folder_must_exist_and_be_empty(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    out = tmp_path / "out"
    missing = attempt(lambda: run_generator(ws.setup, changes=change_list(tmp_path / "list.json"), out=out))
    assert isinstance(missing, InputError), missing
    assert "does not exist" in str(missing)
    out.mkdir()
    (out / RECEIPT).write_text("{}", encoding="utf-8")
    full = attempt(lambda: run_generator(ws.setup, changes=change_list(tmp_path / "list.json"), out=out))
    assert isinstance(full, InputError), full
    assert "not empty" in str(full)


#: How long the children test waits for the killed grandchild's exit event at most. It bounds a hang only: the wait
#: returns the moment the process ends. A SIGKILLed process ends only once it is scheduled out of the page fault or
#: reclaim it sits in, which on a host under memory pressure took longer than a fixed 5 s once; the grandchild of a
#: generator whose kill missed it sleeps 600 s, far past this.
EXIT_GUARD = 60.0


def _exited(pid: int) -> bool:
    """Whether ``pid`` ends within :data:`EXIT_GUARD`, read from its own exit event rather than by sampling its state.

    Linux reads a pidfd (readable once the process has ended, before it is reaped), macOS a kqueue exit note; another
    POSIX system samples ``kill(pid, 0)``. A process that ended before the wait starts counts as ended.
    """
    if sys.platform == "linux":
        try:
            handle = os.pidfd_open(pid)
        except ProcessLookupError:
            return True
        try:
            poller = select.poll()
            poller.register(handle, select.POLLIN)
            return bool(poller.poll(int(EXIT_GUARD * 1000)))
        finally:
            os.close(handle)
    if sys.platform == "darwin":
        queue = select.kqueue()
        note = select.kevent(
            pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT, fflags=select.KQ_NOTE_EXIT
        )
        try:
            return bool(queue.control([note], 1, EXIT_GUARD))
        except ProcessLookupError:
            return True
        finally:
            queue.close()
    deadline = time.monotonic() + EXIT_GUARD
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_a_hanging_generator_is_killed_within_its_timeout(tmp_path: Path) -> None:
    pid_file = tmp_path / "sleeper.pid"
    ws = workspace(tmp_path, "hangs", timeout=3, extra=("--pid-file", str(pid_file)), script=HANG_STAND_IN)
    started = time.monotonic()
    error = attempt(lambda: _run(ws, tmp_path))
    elapsed = time.monotonic() - started
    assert isinstance(error, GeneratorTimeoutError), error
    assert "longer than 3 s" in str(error)
    assert 3 <= elapsed < 13


@pytest.mark.skipif(sys.platform == "win32", reason="the grandchild's end is read through POSIX signals")
def test_a_hanging_generator_s_children_are_killed_with_it(tmp_path: Path) -> None:
    pid_file = tmp_path / "sleeper.pid"
    ws = workspace(tmp_path, "hangs", timeout=3, extra=("--pid-file", str(pid_file)), script=HANG_STAND_IN)
    error = attempt(lambda: _run(ws, tmp_path))
    assert isinstance(error, GeneratorTimeoutError), error
    sleeper = int(pid_file.read_text(encoding="utf-8"))
    assert _exited(sleeper)


def _peak(tmp_path: Path, noise: int) -> int:
    """The traced peak of a run of the failing stand-in that prints ``noise`` lines first."""
    ws = workspace(tmp_path, "fails", extra=("--noise", str(noise)))
    tracemalloc.start()
    try:
        error = attempt(lambda: _run(ws, tmp_path))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert isinstance(error, GeneratorFailedError), error
    assert len(error.log) <= LOG_BYTES
    return peak


def test_the_memory_a_run_holds_does_not_grow_with_the_generator_s_output(tmp_path: Path) -> None:
    small, large = _peak(tmp_path / "small", 100), _peak(tmp_path / "large", 100_000)
    assert large - small < 64 << 10


def test_the_journal_s_calls_give_the_best_kept_list_and_count_every_kept_one(tmp_path: Path) -> None:
    ws = workspace(tmp_path, approved=(move(12),))
    outcomes = [
        judge_changes(change_list(ws.folder / f"c{i}.json", *entries), workspace=ws.folder, checks=Checks(erc=erc))
        for i, (entries, erc) in enumerate([((move(2),), 2), ((move(20),), 0), ((move(4),), 1)])
    ]
    elsewhere = outcomes[0].data.model_copy(update={"workspace": str(tmp_path / "elsewhere")})
    other = Outcome(command="schematic judge-changes", answer=Answer.YES, data=elsewhere)
    failed = {"command": "schematic judge-changes", "error": {"type": "GeneratorTimeoutError", "message": "killed"}}
    said_no = Outcome(command="schematic judge-changes", answer=Answer.NO, data=outcomes[0].data)
    envelopes = [
        *(JournalEnvelope.model_validate(json.loads(json.dumps(o.envelope()))) for o in (*outcomes, other, said_no)),
        JournalEnvelope.model_validate(failed),
    ]
    calls = judge_calls(iter(envelopes), ws.folder.resolve())
    assert (calls.judged, calls.errored, calls.first_error) == (5, 1, "GeneratorTimeoutError: killed")
    assert ([[e.dx for e in held.changes if isinstance(e, MoveEntry)] for held in calls.kept], calls.kept_count) == (
        [[5.08]],
        2,
    )
    first = outcomes[0].data
    assert isinstance(first, SchematicJudgeData)
    first_only = judge_calls(iter(envelopes), ws.folder.resolve(), accepts=lambda kept: kept == first.changes)
    assert [[e.dx for e in held.changes if isinstance(e, MoveEntry)] for held in first_only.kept] == [[2.54]]


def _journal_of(path: Path, data: SchematicJudgeData, calls: int) -> Path:
    """A journal of ``calls`` kept judge calls, each carrying ``data``'s list."""
    line = json.dumps(Outcome(command="schematic judge-changes", answer=Answer.YES, data=data).envelope())
    path.write_text((line + "\n") * calls, encoding="utf-8")
    return path


def test_reading_the_judge_calls_holds_no_more_for_many_calls_than_for_few(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    write_best(ws.folder, JudgeBest(key=CROWDED))
    listed = change_list(ws.folder / "long.json", *({**move(2), "ref": f"R{100 + i}"} for i in range(200)))
    outcome = judge_changes(listed, workspace=ws.folder, checks=Checks())
    assert isinstance(outcome.data, SchematicJudgeData)
    peaks: list[int] = []
    for calls in (4, 32):
        journal = _journal_of(
            tmp_path / f"journal-{calls}.jsonl", outcome.data.model_copy(update={"kept": True}), calls
        )
        tracemalloc.start()
        try:
            read = judge_calls(iter_journal(journal, commands=("schematic judge-changes",)), ws.folder.resolve())
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
        assert (read.kept_count, len(read.kept)) == (calls, 1)
    assert peaks[1] - peaks[0] < 512 << 10, peaks  # each envelope's list of 200 entries parses to about 1 MB


def _judge_peak(tmp_path: Path, entries: int) -> int:
    """The traced peak of judging a list of ``entries`` stale moves (parts the drawing lacks)."""
    ws = workspace(tmp_path)
    write_best(ws.folder, JudgeBest(key=CLEAN))
    listed = change_list(ws.folder / "candidate.json", *({**move(2), "ref": f"R{100 + i}"} for i in range(entries)))
    tracemalloc.start()
    try:
        outcome = judge_changes(listed, workspace=ws.folder, checks=Checks())
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert isinstance(outcome.data, SchematicJudgeData)
    assert len(outcome.data.stale) == entries
    return peak


def test_the_memory_a_judge_holds_grows_by_at_most_8_kb_per_entry(tmp_path: Path) -> None:
    small, large = _judge_peak(tmp_path / "small", 8), _judge_peak(tmp_path / "large", 64)
    assert (large - small) / (64 - 8) < 8 << 10
