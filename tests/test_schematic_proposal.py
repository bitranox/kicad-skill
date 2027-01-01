"""The schematic proposal folder: its inputs hashed, written with its report last, read back as untrusted input.

The drawings are test_schematic_judge's stand-in generator's, judged by the real judge (``judge_sheet_changes``)
with the KiCad checks' stand-in: the approved drawing (no entry) and R2 moved two grid steps right. The PDFs go
through a stand-in drawer passed in at ``write_schematic_proposal``'s ``render`` seam, which records what it was
asked to draw; the real drawer, which needs kicad-cli, is in ``test_schematic_proposal_kicad.py``. Nothing of
kicad_skill is patched, and no test here needs KiCad.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tracemalloc
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from proposal_fixtures import RUN
from test_input_files import GrowsWhenRead
from test_schematic_judge import STAND_IN, TOP, Checks, attempt, change_list, move, workspace
from time_limits import HANG_GUARD

from kicad_skill.adapters.input_files import MAX_JSON_VALUES, InputError
from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT
from kicad_skill.adapters.kicad_files.sheet_changes import (
    MAX_SHEET_CHANGES,
    MAX_SHEET_CHANGES_BYTES,
    SHEET_CHANGES,
    MoveEntry,
    change_of,
    encode_sheet_changes,
    read_sheet_changes,
)
from kicad_skill.adapters.operations.llm_runner import (
    LOG_CHARS,
    MAX_CALLS,
    RESULT_CHARS,
    TARGET_CHARS,
    AgentCallData,
    AgentRunData,
)
from kicad_skill.adapters.operations.proposal_files import (
    MAX_INPUT_NAME,
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    REJUDGED_FOLDER,
    REJUDGED_RECORD,
    InputFile,
    proposal_folder,
    read_capped_json,
)
from kicad_skill.adapters.operations.schematic_judge import (
    MAX_ARGS,
    GeneratorRun,
    GeneratorSetup,
    SchematicJudged,
    SchematicKey,
    judge_sheet_changes,
)
from kicad_skill.adapters.operations.schematic_proposal import (
    JUDGED_FOLDER,
    MAX_INPUTS,
    MAX_REJUDGED_BYTES,
    MAX_REPORT_BYTES,
    MAX_SHEETS,
    MAX_STORED,
    PDF_AFTER,
    PDF_BEFORE,
    ReviewedDrawing,
    SchematicInputs,
    SchematicProposal,
    SchematicRejudged,
    SchematicRejudgedRecord,
    SchematicRender,
    SchematicReport,
    StoredFile,
    at_most,
    changed_schematic_inputs,
    drop_schematic_rejudged,
    encode_entries,
    entries_digest,
    judged_files,
    read_schematic_proposal,
    read_schematic_rejudged,
    schematic_inputs,
    write_schematic_proposal,
    write_schematic_rejudged,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from kicad_skill.adapters.kicad_files.sheet_changes import AnyEntry

pytestmark = pytest.mark.os_agnostic

NOW = datetime(2026, 12, 8, 11, 22, 33, tzinfo=timezone(timedelta(hours=1)))
PROJECT = "top.kicad_pro"
#: R2 two grid steps right: the list the review kept.
KEPT = (MoveEntry.model_validate(move(2)),)
#: R2 twelve steps right: another list.
OTHER = (MoveEntry.model_validate(move(12)),)


@dataclass(frozen=True)
class Drawn:
    """The approved drawing and the kept list's, each as the judge produced it."""

    before: SchematicJudged
    after: SchematicJudged
    again: SchematicJudged


def draw(base: Path) -> Drawn:
    """The stand-in's drawing judged with no entry, with :data:`KEPT` and with :data:`OTHER`, under ``base``."""
    setup = workspace(base).setup
    runs: list[SchematicJudged] = []
    for name, entries in (("before", ()), ("after", (move(2),)), ("again", (move(12),))):
        out = base / f"{name}-out"
        out.mkdir()
        listed = change_list(base / f"{name}.json", *entries)
        runs.append(judge_sheet_changes(setup, listed, out=out, checks=Checks()))
    return Drawn(*runs)


@pytest.fixture(scope="module")
def drawn(tmp_path_factory: pytest.TempPathFactory) -> Drawn:
    """:func:`draw`, once per module."""
    return draw(tmp_path_factory.mktemp("drawn"))


class _Drawer:
    """A stand-in for ``schematic_pdf``: records each root it is asked to draw, with the files beside it."""

    def __init__(self, *, fail: bool = False) -> None:
        self.drawn: list[tuple[Path, list[str]]] = []
        self.fail = fail

    def __call__(self, root: Path, out: Path, /) -> Path:
        if self.fail:
            raise RuntimeError("the drawer failed")
        self.drawn.append((root, sorted(p.name for p in root.parent.iterdir())))
        out.write_bytes(b"%PDF stand-in")
        return out


def design(tmp_path: Path, drawn: Drawn, *, approved: bool = True) -> GeneratorSetup:
    """The real design as a user has it, and the setup a review stages for it.

    The approved drawing's root and project in ``real/``, the approved list beside them (an empty one), the board's
    netlist beside ``real/``, and the stand-in as the generator, run from ``tmp_path``.
    """
    real = tmp_path / "real"
    real.mkdir()
    for name in (TOP, PROJECT):
        shutil.copyfile(drawn.before.run.root.parent / name, real / name)
    (tmp_path / "board.net").write_text("(export)\n", encoding="utf-8")
    changes = str(change_list(real / SHEET_CHANGES)) if approved else None
    return GeneratorSetup(
        argv=(sys.executable, str(STAND_IN), str(real / TOP)),
        workdir=str(tmp_path),
        root=str(real / TOP),
        netlist="board.net",
        changes=changes,
        timeout=HANG_GUARD,
    )


def report_for(setup: GeneratorSetup, drawn: Drawn, **update: object) -> SchematicReport:
    """The report a review of ``setup`` that kept :data:`KEPT` writes, with ``update`` applied."""
    given = schematic_inputs(setup)
    fields: dict[str, object] = {
        "root": TOP,
        "setup": setup,
        "inputs": given.files,
        "netlist": given.netlist,
        "approved": given.approved,
        "before": drawn.before.key,
        "after": drawn.after.key,
        "judged": judged_files(drawn.after.run),
        "changes_sha256": entries_digest(KEPT),
        "run": RUN,
        "model": "opus",
        "created": NOW,
    }
    return SchematicReport.model_validate({**fields, **update})


def written(tmp_path: Path, drawn: Drawn, render: SchematicRender | None = None) -> SchematicProposal:
    """The proposal a review of the real design that kept :data:`KEPT` writes beside its root, drawn by ``render``
    (a :class:`_Drawer` when none is given)."""
    setup = design(tmp_path, drawn)
    folder = proposal_folder(Path(setup.root), NOW)
    drawing = ReviewedDrawing(before=drawn.before.run.root, after=drawn.after.run)
    report = report_for(setup, drawn)
    return write_schematic_proposal(folder, report=report, changes=KEPT, drawing=drawing, render=render or _Drawer())


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# -- writing and reading back ----------------------------------------------------------------------------------------


def test_a_written_proposal_reads_back_with_its_list_its_judged_files_and_both_pdfs(
    tmp_path: Path, drawn: Drawn
) -> None:
    drawer = _Drawer()
    proposal = written(tmp_path, drawn, drawer)
    folder = proposal.folder
    assert folder == tmp_path / "real" / "top.review-20261208-112233"
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [PROPOSAL_CHANGES, PROPOSAL_REPORT, JUDGED_FOLDER, PDF_BEFORE, PDF_AFTER]
    )
    run_folder = drawn.after.run.root.parent
    assert [p.name for p in sorted((folder / JUDGED_FOLDER).iterdir())] == sorted([TOP, PROJECT, RECEIPT])
    for name in (TOP, PROJECT, RECEIPT):
        assert (folder / JUDGED_FOLDER / name).read_bytes() == (run_folder / name).read_bytes()
    read = read_schematic_proposal(folder)
    assert read == proposal
    assert (read.changes, read.trimmed, read.root) == (KEPT, False, folder / JUDGED_FOLDER / TOP)
    assert [root for root, _ in drawer.drawn] == [drawn.before.run.root, folder / JUDGED_FOLDER / TOP]
    assert drawer.drawn[1][1] == sorted([TOP, PROJECT, RECEIPT]), "the judged sheet is drawn beside its project"


def test_the_change_list_is_written_in_the_shape_of_sheet_changes_so_it_can_go_beside_the_root(
    tmp_path: Path, drawn: Drawn
) -> None:
    folder = written(tmp_path, drawn).folder
    raw = (folder / PROPOSAL_CHANGES).read_bytes()
    changes = read_sheet_changes(folder / PROPOSAL_CHANGES)
    assert raw == encode_sheet_changes(changes) == encode_sheet_changes(tuple(change_of(e) for e in KEPT))
    assert hashlib.sha256(raw).hexdigest() == entries_digest(KEPT) == read_schematic_proposal(folder).changes_sha256


def test_the_report_records_the_keys_the_setup_and_the_judged_files_with_their_hashes(
    tmp_path: Path, drawn: Drawn
) -> None:
    report = written(tmp_path, drawn).report
    assert (report.kind, report.root, report.before, report.after) == (
        "schematic",
        TOP,
        drawn.before.key,
        drawn.after.key,
    )
    assert report.setup.argv[1] == str(STAND_IN)
    run_folder = drawn.after.run.root.parent
    assert report.judged == tuple(StoredFile(name=n, sha256=_sha(run_folder / n)) for n in (TOP, PROJECT, RECEIPT))


def test_a_report_naming_another_change_list_is_refused_before_anything_is_written(
    tmp_path: Path, drawn: Drawn
) -> None:
    setup = design(tmp_path, drawn)
    folder = proposal_folder(Path(setup.root), NOW)
    drawing = ReviewedDrawing(before=drawn.before.run.root, after=drawn.after.run)
    outcome = attempt(
        lambda: write_schematic_proposal(
            folder, report=report_for(setup, drawn), changes=OTHER, drawing=drawing, render=_Drawer()
        )
    )
    assert isinstance(outcome, ValueError), outcome
    assert "changes_sha256" in str(outcome)
    assert list(folder.iterdir()) == []


def test_a_report_naming_other_judged_files_is_refused_before_anything_is_written(tmp_path: Path, drawn: Drawn) -> None:
    setup = design(tmp_path, drawn)
    folder = proposal_folder(Path(setup.root), NOW)
    drawing = ReviewedDrawing(before=drawn.before.run.root, after=drawn.after.run)
    report = report_for(setup, drawn, judged=judged_files(drawn.again.run))
    outcome = attempt(
        lambda: write_schematic_proposal(folder, report=report, changes=KEPT, drawing=drawing, render=_Drawer())
    )
    assert isinstance(outcome, ValueError), outcome
    assert "judged files" in str(outcome)
    assert list(folder.iterdir()) == []


def test_a_render_that_fails_leaves_no_report_so_the_folder_never_reads_as_a_proposal(
    tmp_path: Path, drawn: Drawn
) -> None:
    with pytest.raises(RuntimeError, match="the drawer failed"):
        written(tmp_path, drawn, _Drawer(fail=True))
    folder = tmp_path / "real" / "top.review-20261208-112233"
    assert not (folder / PROPOSAL_REPORT).exists()
    outcome = attempt(lambda: read_schematic_proposal(folder))
    assert isinstance(outcome, InputError), outcome
    assert "report.json is missing" in str(outcome)


def test_a_change_list_the_user_trimmed_reads_as_trimmed_and_one_saved_again_does_not(
    tmp_path: Path, drawn: Drawn
) -> None:
    folder = written(tmp_path, drawn).folder
    (folder / PROPOSAL_CHANGES).write_bytes(encode_entries(()))
    read = read_schematic_proposal(folder)
    assert (read.changes, read.trimmed) == ((), True)
    spaced = json.dumps({"changes": [move(2)]}, indent=4).encode("utf-8")
    (folder / PROPOSAL_CHANGES).write_bytes(spaced)
    again = read_schematic_proposal(folder)
    assert (again.changes, again.trimmed) == (KEPT, False)
    assert again.changes_sha256 == hashlib.sha256(spaced).hexdigest() != again.report.changes_sha256


# -- the inputs ------------------------------------------------------------------------------------------------------


def test_the_inputs_are_the_folder_s_sheets_the_project_the_lists_the_netlist_and_the_argv_s_files(
    tmp_path: Path, drawn: Drawn
) -> None:
    setup = design(tmp_path, drawn)
    real = Path(setup.root).parent
    for name in ("zz.kicad_sch", "child.kicad_sch", "mm.kicad_sch"):
        (real / name).write_text(f"({name})\n", encoding="utf-8")
    (real / "notes.txt").write_text("not read\n", encoding="utf-8")
    (real / "folder.kicad_sch").mkdir()
    setup = setup.model_copy(update={"argv": (*setup.argv, "smd", str(real), "")})
    given = attempt(lambda: schematic_inputs(setup))
    assert isinstance(given, SchematicInputs), given
    netlist, interpreter = tmp_path / "board.net", Path(sys.executable).resolve()
    expected = {
        "child.kicad_sch": real / "child.kicad_sch",
        "mm.kicad_sch": real / "mm.kicad_sch",
        TOP: real / TOP,
        "zz.kicad_sch": real / "zz.kicad_sch",
        PROJECT: real / PROJECT,
        SHEET_CHANGES: real / SHEET_CHANGES,
        str(interpreter): interpreter,
        str(STAND_IN.resolve()): STAND_IN,
        str(netlist.resolve()): netlist,
    }
    assert [entry.name for entry in given.files] == list(expected), "sheets sorted, then the rest, each once"
    assert [entry.sha256 for entry in given.files] == [_sha(path) for path in expected.values()]
    assert (given.netlist, given.approved) == (str(netlist.resolve()), SHEET_CHANGES)


def test_a_setup_without_an_approved_list_names_none_and_reads_no_list(tmp_path: Path, drawn: Drawn) -> None:
    setup = design(tmp_path, drawn, approved=False)
    given = schematic_inputs(setup)
    assert given.approved is None
    assert SHEET_CHANGES not in {entry.name for entry in given.files}
    report = attempt(lambda: report_for(setup, drawn))
    assert isinstance(report, SchematicReport), report
    assert report.approved is None


@pytest.mark.parametrize("missing", ["netlist", "changes"])
def test_a_netlist_or_an_approved_list_that_is_not_a_file_is_refused(
    tmp_path: Path, drawn: Drawn, missing: str
) -> None:
    setup = design(tmp_path, drawn).model_copy(update={missing: str(tmp_path / "gone.json")})
    outcome = attempt(lambda: schematic_inputs(setup))
    assert isinstance(outcome, InputError), outcome
    assert f"{tmp_path / 'gone.json'} is not a file" in str(outcome)


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="a mode-000 file stops only non-root POSIX")
def test_an_argv_file_that_cannot_be_read_is_refused_not_skipped(tmp_path: Path, drawn: Drawn) -> None:
    script = tmp_path / "generator.py"
    script.write_text("print()\n", encoding="utf-8")
    setup = design(tmp_path, drawn).model_copy(update={"argv": (sys.executable, str(script))})
    script.chmod(0o000)
    try:
        outcome = attempt(lambda: schematic_inputs(setup))
    finally:
        script.chmod(0o600)
    assert isinstance(outcome, InputError), outcome
    assert f"cannot read the input {script}" in str(outcome)


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="a mode-000 folder stops only non-root POSIX")
def test_an_argv_file_in_a_folder_that_cannot_be_searched_is_refused_not_skipped(tmp_path: Path, drawn: Drawn) -> None:
    shut = tmp_path / "shut"
    shut.mkdir()
    (shut / "generator.py").write_text("print()\n", encoding="utf-8")
    setup = design(tmp_path, drawn).model_copy(update={"argv": (sys.executable, str(shut / "generator.py"))})
    shut.chmod(0o000)
    try:
        outcome = attempt(lambda: schematic_inputs(setup))
    finally:
        shut.chmod(0o700)
    assert isinstance(outcome, InputError), outcome
    assert "cannot read the input" in str(outcome)


def test_a_root_folder_with_more_sheets_than_a_review_reads_is_refused(tmp_path: Path, drawn: Drawn) -> None:
    setup = design(tmp_path, drawn)
    real = Path(setup.root).parent
    for index in range(MAX_SHEETS):
        (real / f"s{index:03}.kicad_sch").write_text("", encoding="utf-8")
    outcome = attempt(lambda: schematic_inputs(setup))
    assert isinstance(outcome, InputError), outcome
    assert f"more than {MAX_SHEETS} sheets in {real}" in str(outcome)
    (real / "s000.kicad_sch").unlink()
    assert len(schematic_inputs(setup).files) == MAX_SHEETS + 5, "the bound itself is read"


def test_a_capped_listing_stops_reading_one_item_past_its_cap() -> None:
    read: list[int] = []

    def counting() -> Iterator[int]:
        for index in range(1_000_000):
            read.append(index)
            yield index

    outcome = attempt(lambda: at_most(counting(), 10, what="items"))
    assert isinstance(outcome, InputError), outcome
    assert str(outcome) == "more than 10 items"
    assert len(read) == 11
    assert at_most(iter(range(10)), 10, what="items") == list(range(10))


def _peak(call: Callable[[], object]) -> int:
    tracemalloc.start()
    try:
        call()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_an_input_is_hashed_a_piece_at_a_time_whatever_its_size(tmp_path: Path, drawn: Drawn) -> None:
    setup = design(tmp_path, drawn)
    big = Path(setup.root).parent / "big.kicad_sch"
    peaks: list[int] = []
    for size in (8 << 20, 80 << 20):
        with big.open("wb") as stream:
            stream.truncate(size)
        peaks.append(_peak(lambda: schematic_inputs(setup)))
    assert peaks[1] < peaks[0] * 1.1 + (1 << 20), peaks
    assert peaks[1] < 4 << 20, peaks


def test_the_inputs_hold_one_name_and_hash_a_sheet(tmp_path: Path, drawn: Drawn) -> None:
    setup = design(tmp_path, drawn)
    real = Path(setup.root).parent
    peaks: list[int] = []
    for count in (16, 128):
        for index in range(count):
            (real / f"s{index:03}.kicad_sch").write_text("", encoding="utf-8")
        peaks.append(_peak(lambda: schematic_inputs(setup)))
    assert (peaks[1] - peaks[0]) / (128 - 16) < 4096, peaks


def test_the_inputs_that_changed_since_the_review_are_named_then_those_added(tmp_path: Path, drawn: Drawn) -> None:
    proposal = written(tmp_path, drawn)
    real = tmp_path / "real"
    assert changed_schematic_inputs(proposal) == []
    (real / TOP).write_text("(kicad_sch changed)\n", encoding="utf-8")
    (real / PROJECT).unlink()
    (tmp_path / "board.net").write_text("(export changed)\n", encoding="utf-8")
    (real / "added.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    assert changed_schematic_inputs(proposal) == [
        TOP,
        PROJECT,
        str((tmp_path / "board.net").resolve()),
        "added.kicad_sch",
    ]


@pytest.mark.parametrize("added", [PROJECT, SHEET_CHANGES])
def test_a_project_or_a_list_created_beside_the_root_since_the_review_is_named(
    tmp_path: Path, drawn: Drawn, added: str
) -> None:
    setup = design(tmp_path, drawn, approved=False)
    real = Path(setup.root).parent
    (real / PROJECT).unlink()
    folder = proposal_folder(Path(setup.root), NOW)
    drawing = ReviewedDrawing(before=drawn.before.run.root, after=drawn.after.run)
    report = report_for(setup, drawn)
    proposal = write_schematic_proposal(folder, report=report, changes=KEPT, drawing=drawing, render=_Drawer())
    (real / added).write_text("{}\n", encoding="utf-8")
    assert changed_schematic_inputs(proposal) == [added]


# -- reading untrusted files -----------------------------------------------------------------------------------------


def _replace(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


def _edit_report(folder: Path, **update: object) -> None:
    report = json.loads((folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    _replace(folder, PROPOSAL_REPORT, json.dumps({**report, **update}))


def _setup_json(folder: Path) -> dict[str, object]:
    report = json.loads((folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    setup: dict[str, object] = report["setup"]
    return setup


def _judged_json(folder: Path) -> list[dict[str, str]]:
    report = json.loads((folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    judged: list[dict[str, str]] = report["judged"]
    return judged


#: Each damage done to a written proposal, and the words its refusal must carry.
DAMAGES: list[tuple[Callable[[Path], object], str]] = [
    (lambda f: (f / PROPOSAL_REPORT).unlink(), "report.json is missing"),
    (lambda f: _replace(f, PROPOSAL_REPORT, "{"), "report.json is not JSON"),
    (lambda f: _edit_report(f, kind="placement"), "kind: Input should be 'schematic'"),
    (lambda f: _edit_report(f, extra=1), "extra: Extra inputs are not permitted"),
    (lambda f: _edit_report(f, root="../top.kicad_sch"), "root: Value error"),
    (lambda f: _edit_report(f, root="other.kicad_sch"), "the first judged file must be the root sheet"),
    (lambda f: _edit_report(f, judged=_judged_json(f)[::-1]), f"the first judged file must be the root sheet {TOP}"),
    (
        lambda f: _edit_report(f, setup={**_setup_json(f), "root": str(f / "other.kicad_sch")}),
        "root must be the file name of the setup's root",
    ),
    (
        lambda f: _edit_report(f, judged=[*_judged_json(f), _judged_json(f)[0]]),
        "the judged files' names must not repeat",
    ),
    (
        lambda f: _edit_report(f, judged=[{**_judged_json(f)[0], "name": "../top.kicad_sch"}]),
        "judged.0.name: Value error, must be a bare file name",
    ),
    (lambda f: _edit_report(f, judged=[{**_judged_json(f)[0], "name": ".."}]), "must be a bare file name"),
    (lambda f: _edit_report(f, netlist="other.net"), "other.net must be among the inputs"),
    (lambda f: _edit_report(f, approved="other.json"), "other.json must be among the inputs"),
    (lambda f: _edit_report(f, changes_sha256="x"), "changes_sha256: String should match pattern"),
    (lambda f: _edit_report(f, before={"refused": 0}), "before.erc_errors: Field required"),
    (lambda f: _edit_report(f, setup={"argv": []}), "setup.argv: Tuple should have at least 1 item"),
    (lambda f: (f / PROPOSAL_CHANGES).unlink(), "changes.json is missing"),
    (lambda f: _replace(f, PROPOSAL_CHANGES, "[{"), "changes.json is not JSON"),
    (lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps({"changes": [{"kind": "jump"}]})), "changes.0"),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps({"changes": [move(2)] * (MAX_SHEET_CHANGES + 1)})),
        f"at most {MAX_SHEET_CHANGES} entries",
    ),
    (lambda f: (f / JUDGED_FOLDER / PROJECT).unlink(), f"holds no readable {PROJECT}"),
    (lambda f: _replace(f / JUDGED_FOLDER, TOP, "(kicad_sch)"), f"{TOP} changed since it was stored"),
]


@pytest.mark.parametrize(("damage", "message"), DAMAGES)
def test_a_damaged_proposal_is_refused_naming_what_is_wrong(
    tmp_path: Path, drawn: Drawn, damage: Callable[[Path], object], message: str
) -> None:
    folder = written(tmp_path, drawn).folder
    damage(folder)
    outcome = attempt(lambda: read_schematic_proposal(folder))
    assert isinstance(outcome, InputError), outcome
    assert message in str(outcome)


def test_a_folder_that_is_not_there_is_refused(tmp_path: Path) -> None:
    outcome = attempt(lambda: read_schematic_proposal(tmp_path / "top.review-20261208-112233"))
    assert isinstance(outcome, InputError), outcome
    assert "is not a folder" in str(outcome)


def _oversized(path: Path, size: int) -> None:
    """A file of ``size`` bytes that takes no disk: a hole."""
    with path.open("wb") as stream:
        stream.truncate(size)


def _peaks(read: Callable[[], object], path: Path, sizes: Sequence[int], message: str) -> list[int]:
    """The peak memory of ``read`` refusing ``path`` grown to each of ``sizes``."""
    peaks: list[int] = []
    for size in sizes:
        _oversized(path, size)
        tracemalloc.start()
        try:
            outcome = attempt(read)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
        assert isinstance(outcome, InputError), outcome
        assert message in str(outcome)
    return peaks


@pytest.mark.parametrize(("name", "cap"), [(PROPOSAL_REPORT, MAX_REPORT_BYTES), (PROPOSAL_CHANGES, None)])
def test_a_file_over_its_cap_is_refused_after_reading_no_more_than_the_cap_whatever_its_size(
    tmp_path: Path, drawn: Drawn, name: str, cap: int | None
) -> None:
    folder = written(tmp_path, drawn).folder
    limit = MAX_SHEET_CHANGES_BYTES if cap is None else cap
    peaks = _peaks(lambda: read_schematic_proposal(folder), folder / name, (64 << 20, 640 << 20), "is larger than")
    assert peaks[1] < peaks[0] * 1.1 + (1 << 20), peaks
    assert peaks[1] < 2 * limit + (4 << 20), "never more than the cap is read"


@pytest.mark.skipif(not Path("/proc/self/status").is_file(), reason="a file holding more than its size is procfs")
def test_a_file_holding_more_than_its_size_says_is_refused_not_read_cut() -> None:
    """procfs gives its files the size 0: a read sized from the file alone would cut the text at one byte."""
    outcome = attempt(lambda: read_capped_json(Path("/proc/self/status"), 1 << 20))
    assert isinstance(outcome, InputError), outcome
    assert "status grew while it was read" in str(outcome)


@dataclass(frozen=True)
class _GrowingFile:
    """``read_capped_json``'s path: a real file another writer appends to after its size was taken."""

    path: Path

    def is_file(self) -> bool:
        return self.path.is_file()

    def open(self, mode: str) -> GrowsWhenRead:
        assert mode == "rb"
        return GrowsWhenRead(self.path)

    def __str__(self) -> str:
        return str(self.path)


@pytest.mark.parametrize("grows", [True, False], ids=["grows", "stays"])
def test_a_file_that_grows_while_it_is_read_is_refused_not_read_cut(tmp_path: Path, grows: bool) -> None:
    path = tmp_path / "report.json"
    path.write_bytes(b'{"a": 1}')
    source = cast("Path", _GrowingFile(path)) if grows else path
    outcome = attempt(lambda: read_capped_json(source, 1 << 20))
    if grows:
        assert isinstance(outcome, InputError), outcome
        assert str(outcome) == f"{path} grew while it was read"
    else:
        assert not isinstance(outcome, Exception), outcome
        assert (outcome.raw, outcome.value) == (b'{"a": 1}', {"a": 1})


def test_a_change_list_of_many_small_values_is_refused_before_it_is_parsed(tmp_path: Path, drawn: Drawn) -> None:
    folder = written(tmp_path, drawn).folder
    _replace(folder, PROPOSAL_CHANGES, "[" + "{}," * (MAX_JSON_VALUES + 1) + " not JSON")
    outcome = attempt(lambda: read_schematic_proposal(folder))
    assert isinstance(outcome, InputError), outcome
    assert f"{PROPOSAL_CHANGES} holds more than {MAX_JSON_VALUES} JSON values" in str(outcome)


#: A character JSON writes as six bytes (``\\u0001``): the most any kept character can cost.
_WIDE = "\x01"

#: The widest character a file name or a generator's word may hold (a control character may not): four bytes of UTF-8.
_FAT = "\U0001f600"


def _wide_name(index: int, length: int, char: str = _WIDE) -> str:
    return char * (length - len(str(index))) + str(index)


def _longest_report(drawn: Drawn) -> SchematicReport:
    """A report with every bounded field at its bound, of the character that costs most."""
    call = AgentCallData(tool=_WIDE * 64, target=_WIDE * TARGET_CHARS, failed=None)
    run = RUN.model_copy(
        update={
            "subtype": _WIDE * 64,
            "calls": [call] * MAX_CALLS,
            "denials": [_WIDE * TARGET_CHARS] * MAX_CALLS,
            "result": _WIDE * RESULT_CHARS,
            "log": _WIDE * LOG_CHARS,
        }
    )
    root = _FAT * 245 + ".kicad_sch"
    path = _WIDE * (MAX_INPUT_NAME - len(root) - 1) + "/" + root
    setup = GeneratorSetup(
        argv=tuple(_wide_name(i, MAX_INPUT_NAME, _FAT) for i in range(MAX_ARGS)),  # a word holds no control character
        workdir=_WIDE * MAX_INPUT_NAME,
        root=path,
        netlist=_WIDE * MAX_INPUT_NAME,
        changes=_WIDE * MAX_INPUT_NAME,
    )
    names = [_wide_name(i, MAX_INPUT_NAME) for i in range(MAX_INPUTS)]
    stored = [root, *(_wide_name(i, 255, _FAT) for i in range(MAX_STORED - 1))]
    return SchematicReport(
        root=root,
        setup=setup,
        inputs=tuple(InputFile(name=name, sha256="0" * 64) for name in names),
        netlist=names[0],
        approved=names[1],
        before=drawn.before.key,
        after=drawn.after.key,
        judged=tuple(StoredFile(name=name, sha256="0" * 64) for name in stored),
        changes_sha256="0" * 64,
        run=AgentRunData.model_validate(run.model_dump()),
        model=_WIDE * 64,
        created=NOW,
    )


def test_the_longest_report_a_review_can_write_reads_back_under_its_cap(tmp_path: Path, drawn: Drawn) -> None:
    proposal = written(tmp_path, drawn)
    longest = _longest_report(drawn)
    encoded = longest.model_dump_json(indent=2).encode("utf-8") + b"\n"
    assert len(encoded) <= MAX_REPORT_BYTES
    (proposal.folder / PROPOSAL_REPORT).write_bytes(encoded)
    (proposal.folder / JUDGED_FOLDER).rename(proposal.folder / "kept")
    outcome = attempt(lambda: read_schematic_proposal(proposal.folder))
    assert isinstance(outcome, InputError), outcome
    assert f"holds no readable {longest.root}" in str(outcome), "the report itself was read and validated"


def test_the_report_cap_is_sized_from_the_longest_report_not_far_above_it(drawn: Drawn) -> None:
    longest = len(_longest_report(drawn).model_dump_json(indent=2).encode("utf-8")) + 1
    assert 1.1 * longest > MAX_REPORT_BYTES, (MAX_REPORT_BYTES, longest)


# -- the stored re-judge of a trimmed list ---------------------------------------------------------------------------


def _record(run: GeneratorRun, **update: object) -> SchematicRejudgedRecord:
    fields: dict[str, object] = {
        "changes_sha256": entries_digest(()),
        "inputs": (InputFile(name=TOP, sha256="0" * 64),),
        "after": SchematicKey(refused=0, erc_errors=0, lint_errors=0, lint_warnings=0, crossings=0),
        "judged": judged_files(run),
    }
    return SchematicRejudgedRecord.model_validate({**fields, **update})


def test_a_stored_re_judge_reads_back_as_stored_and_none_is_read_where_none_is_stored(
    tmp_path: Path, drawn: Drawn
) -> None:
    proposal = written(tmp_path, drawn)
    assert attempt(lambda: read_schematic_rejudged(proposal)) is None
    stored = write_schematic_rejudged(proposal, _record(drawn.before.run), drawn.before.run)
    assert stored.folder == proposal.folder / REJUDGED_FOLDER
    assert stored.root == stored.folder / TOP
    assert stored.root.read_bytes() == drawn.before.run.root.read_bytes()
    assert sorted(p.name for p in stored.folder.iterdir()) == sorted([TOP, PROJECT, RECEIPT, REJUDGED_RECORD])
    assert read_schematic_rejudged(proposal) == stored
    assert read_schematic_proposal(proposal.folder) == proposal, "the subfolder is no part of the proposal as reviewed"


def test_a_second_re_judge_replaces_the_first_and_dropping_it_leaves_none(tmp_path: Path, drawn: Drawn) -> None:
    proposal = written(tmp_path, drawn)
    write_schematic_rejudged(proposal, _record(drawn.before.run), drawn.before.run)
    (proposal.folder / REJUDGED_FOLDER / "left.txt").write_text("x", encoding="utf-8")
    again = attempt(lambda: write_schematic_rejudged(proposal, _record(drawn.again.run), drawn.again.run))
    assert isinstance(again, SchematicRejudged), again
    assert sorted(p.name for p in again.folder.iterdir()) == sorted([TOP, PROJECT, RECEIPT, REJUDGED_RECORD])
    assert again.root.read_bytes() == drawn.again.run.root.read_bytes()
    assert read_schematic_rejudged(proposal) == again
    drop_schematic_rejudged(proposal)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    drop_schematic_rejudged(proposal)


def test_a_record_naming_another_run_s_files_is_refused_and_the_stored_re_judge_kept(
    tmp_path: Path, drawn: Drawn
) -> None:
    proposal = written(tmp_path, drawn)
    stored = write_schematic_rejudged(proposal, _record(drawn.before.run), drawn.before.run)
    outcome = attempt(lambda: write_schematic_rejudged(proposal, _record(drawn.before.run), drawn.again.run))
    assert isinstance(outcome, ValueError), outcome
    assert "judged files" in str(outcome)
    assert read_schematic_rejudged(proposal) == stored


def _other_root(tmp_path: Path, drawn: Drawn) -> GeneratorRun:
    """The before run's files under another root name, as a generator of another design would write them."""
    folder = tmp_path / "other-out"
    folder.mkdir()
    shutil.copyfile(drawn.before.run.root, folder / "other.kicad_sch")
    receipt = drawn.before.run.receipt.model_copy(update={"written": ("other.kicad_sch",)})
    (folder / RECEIPT).write_text(receipt.model_dump_json(), encoding="utf-8")
    return GeneratorRun(receipt=receipt, root=folder / "other.kicad_sch", log="", seconds=0.0)


def test_a_re_judge_of_another_root_is_refused_before_anything_is_removed(tmp_path: Path, drawn: Drawn) -> None:
    proposal = written(tmp_path, drawn)
    stored = write_schematic_rejudged(proposal, _record(drawn.before.run), drawn.before.run)
    other = _other_root(tmp_path, drawn)
    outcome = attempt(lambda: write_schematic_rejudged(proposal, _record(other), other))
    assert isinstance(outcome, ValueError), outcome
    assert f"the first judged file must be the root sheet {TOP}" in str(outcome)
    assert read_schematic_rejudged(proposal) == stored


def test_a_subfolder_without_its_record_holds_nothing_stored(tmp_path: Path, drawn: Drawn) -> None:
    """The record is written last: a store cut off before it is no re-judge, so nothing can be accepted from it."""
    proposal = written(tmp_path, drawn)
    (proposal.folder / REJUDGED_FOLDER).mkdir()
    shutil.copyfile(drawn.before.run.root, proposal.folder / REJUDGED_FOLDER / TOP)
    assert attempt(lambda: read_schematic_rejudged(proposal)) is None


def _edit_record(folder: Path, **update: object) -> None:
    record = json.loads((folder / REJUDGED_RECORD).read_text(encoding="utf-8"))
    _replace(folder, REJUDGED_RECORD, json.dumps({**record, **update}))


def _record_judged(folder: Path) -> list[dict[str, str]]:
    record = json.loads((folder / REJUDGED_RECORD).read_text(encoding="utf-8"))
    judged: list[dict[str, str]] = record["judged"]
    return judged


REJUDGE_DAMAGES: list[tuple[Callable[[Path], object], str]] = [
    (lambda f: (f / TOP).unlink(), f"holds no readable {TOP}"),
    (lambda f: _replace(f, TOP, "(kicad_sch)"), f"{TOP} changed since it was stored"),
    (lambda f: _replace(f, REJUDGED_RECORD, "{"), "rejudged.json is not JSON"),
    (lambda f: _edit_record(f, extra=1), "extra: Extra inputs are not permitted"),
    (lambda f: _edit_record(f, judged=_record_judged(f)[1:]), f"the first judged file must be the root sheet {TOP}"),
    (lambda f: _edit_record(f, judged=_record_judged(f)[::-1]), f"the first judged file must be the root sheet {TOP}"),
    (
        lambda f: _edit_record(f, judged=[*_record_judged(f), _record_judged(f)[0]]),
        "the judged files' names must not repeat",
    ),
    (lambda f: _edit_record(f, after={"refused": -1}), "after.refused"),
]


@pytest.mark.parametrize(("damage", "message"), REJUDGE_DAMAGES)
def test_a_damaged_re_judge_is_refused_naming_what_is_wrong(
    tmp_path: Path, drawn: Drawn, damage: Callable[[Path], object], message: str
) -> None:
    proposal = written(tmp_path, drawn)
    write_schematic_rejudged(proposal, _record(drawn.before.run), drawn.before.run)
    damage(proposal.folder / REJUDGED_FOLDER)
    outcome = attempt(lambda: read_schematic_rejudged(proposal))
    assert isinstance(outcome, InputError), outcome
    assert message in str(outcome)


def test_a_record_over_its_cap_is_refused_after_reading_no_more_than_the_cap(tmp_path: Path, drawn: Drawn) -> None:
    proposal = written(tmp_path, drawn)
    write_schematic_rejudged(proposal, _record(drawn.before.run), drawn.before.run)
    record = proposal.folder / REJUDGED_FOLDER / REJUDGED_RECORD
    peaks = _peaks(lambda: read_schematic_rejudged(proposal), record, (64 << 20, 640 << 20), "is larger than")
    assert peaks[1] < peaks[0] * 1.1 + (1 << 20), peaks


def test_the_longest_record_reads_back_under_its_cap(drawn: Drawn) -> None:
    longest = _longest_report(drawn)
    record = SchematicRejudgedRecord(
        changes_sha256="0" * 64, inputs=longest.inputs, after=longest.after, judged=longest.judged
    )
    size = len(record.model_dump_json(indent=2).encode("utf-8")) + 1
    assert size <= MAX_REJUDGED_BYTES < 1.1 * size, (size, MAX_REJUDGED_BYTES)


def test_the_stored_files_of_a_run_are_its_sheets_root_first_its_project_and_its_receipt(drawn: Drawn) -> None:
    run = drawn.after.run
    files = judged_files(run)
    assert [file.name for file in files] == [TOP, PROJECT, RECEIPT]
    assert [file.sha256 for file in files] == [_sha(run.root.parent / f.name) for f in files]


def test_a_run_without_a_project_stores_its_sheets_and_receipt_only(tmp_path: Path, drawn: Drawn) -> None:
    folder = tmp_path / "no-project"
    shutil.copytree(drawn.after.run.root.parent, folder)
    (folder / PROJECT).unlink()
    run = GeneratorRun(receipt=drawn.after.run.receipt, root=folder / TOP, log="", seconds=0.0)
    files = attempt(lambda: judged_files(run))
    assert isinstance(files, tuple), files
    assert [file.name for file in files] == [TOP, RECEIPT]


def test_a_run_of_more_sheets_than_a_proposal_stores_is_refused_before_any_is_read(drawn: Drawn) -> None:
    written = (TOP, *(f"s{index:03}.kicad_sch" for index in range(MAX_SHEETS)))
    receipt = drawn.after.run.receipt.model_copy(update={"written": written})
    run = GeneratorRun(receipt=receipt, root=drawn.after.run.root, log="", seconds=0.0)
    outcome = attempt(lambda: judged_files(run))
    assert isinstance(outcome, ValueError), outcome
    assert f"the run wrote {MAX_SHEETS + 1} sheets, more than the {MAX_SHEETS}" in str(outcome)


def test_the_change_list_bytes_are_those_of_sheet_changes_for_the_same_entries() -> None:
    entries: tuple[AnyEntry, ...] = (*KEPT, *OTHER)
    assert encode_entries(entries) == encode_sheet_changes(tuple(change_of(e) for e in entries))
    assert re.fullmatch(r"[0-9a-f]{64}", entries_digest(entries))
