"""``schematic apply-review``: a proposal's list merged by key, written as judged, or judged again and then accepted.

Every proposal is written as a review writes one (Task 17's ``write_schematic_proposal``) beside a real design
folder outside git: the approved drawing's root sheet and project, the approved list ``sheet-changes.json`` (R2 12
grid steps right and the IN label one step left: three lint errors and a warning), the board's netlist, and
test_schematic_judge's stand-in as the generator. The review kept R2 two steps right with the same IN label move,
which is clean. A re-judge runs the stand-in for real; the two checks that need KiCad come in through the
``checks`` seam (test_schematic_apply_kicad runs the real ones). Nothing of kicad_skill is patched.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tracemalloc
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from mcp_helpers import ToolCall, mcp_session
from proposal_fixtures import NOW, RUN
from test_schematic_judge import CLEAN, CROWDED, STAND_IN, TOP, Checks, attempt, change_list, move, workspace
from time_limits import HANG_GUARD

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.kicad_files.drag_receipt import MAX_RECEIPT_BYTES, RECEIPT
from kicad_skill.adapters.kicad_files.sheet_changes import (
    MAX_SHEET_CHANGES,
    SHEET_CHANGES,
    AnyEntry,
    LabelKey,
    SheetChangesFile,
    SymbolKey,
    entry_key,
)
from kicad_skill.adapters.operations.proposal_files import (
    PROPOSAL_CHANGES,
    REJUDGED_FOLDER,
    REJUDGED_RECORD,
    proposal_folder,
)
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData
from kicad_skill.adapters.operations.schematic_apply import (
    GeneratorDiffersError,
    GeneratorSource,
    SchematicApplyData,
    SchematicApplyStep,
    apply_schematic_review,
    given_generator,
    merge_entries,
)
from kicad_skill.adapters.operations.schematic_judge import (
    SETUP,
    GeneratorRun,
    GeneratorSetup,
    SchematicJudged,
    SchematicJudgeData,
    judge_changes,
    judge_sheet_changes,
)
from kicad_skill.adapters.operations.schematic_proposal import (
    JUDGED_FOLDER,
    ReviewedDrawing,
    SchematicProposal,
    SchematicReport,
    encode_entries,
    entries_digest,
    judged_files,
    read_schematic_proposal,
    schematic_inputs,
    write_schematic_proposal,
)
from kicad_skill.adapters.operations.schematic_review import GENERATOR_FILE
from kicad_skill.composition import build_testing
from kicad_skill.domain.write_guard import lock_name

if TYPE_CHECKING:
    from collections.abc import Sequence

pytestmark = pytest.mark.os_agnostic

PROJECT = "top.kicad_pro"
#: The project of the user's own beside the root: the generator's output project starts from it.
USER_PROJECT = '{"meta": {"filename": "top.kicad_pro"}}\n'

#: The IN label one grid step left, where the generator puts it at (38.1, 50.8).
IN_LEFT: dict[str, Any] = {"kind": "label", "sheet": TOP, "net": "IN", "from": [38.1, 50.8], "dx": -1.27, "dy": 0}
#: The OUT label one grid step right.
OUT_RIGHT: dict[str, Any] = {"kind": "label", "sheet": TOP, "net": "OUT", "from": [88.9, 50.8], "dx": 1.27, "dy": 0}
#: R1 two grid steps left.
R1_LEFT: dict[str, Any] = {
    "kind": "move",
    "sheet": TOP,
    "ref": "R1",
    "unit": 1,
    "from": [50.8, 50.8],
    "dx": -2.54,
    "dy": 0,
}
#: A move of a part the drawing lacks: the generator's receipt lists it stale.
R9: dict[str, Any] = {**move(2), "ref": "R9"}

#: The approved list beside the root: crowded.
APPROVED = (move(12), IN_LEFT)
#: The list the review kept: R2's entry replaced, the label's kept, in the approved list's order. Clean.
KEPT = (move(2), IN_LEFT)


def entries(*raw: dict[str, Any]) -> tuple[AnyEntry, ...]:
    """``raw`` as a change list's entries."""
    return SheetChangesFile.model_validate({"changes": list(raw)}).changes


@dataclass(frozen=True)
class Runs:
    """The approved list's drawing and the kept list's, each as the judge produced it."""

    before: SchematicJudged
    after: SchematicJudged


def judge_runs(base: Path) -> Runs:
    """:data:`APPROVED` and :data:`KEPT` judged by the real judge under ``base``, the KiCad checks stood in.

    The root's folder holds :data:`USER_PROJECT`, as the real design of :func:`real_design` does, so the judged
    project is the one the generator writes for that design: what a review stores, and what a later run reproduces.
    """
    setup = workspace(base).setup
    Path(setup.root).with_name(PROJECT).write_text(USER_PROJECT, encoding="utf-8")
    runs: list[SchematicJudged] = []
    for name, listed in (("before", APPROVED), ("after", KEPT)):
        out = base / f"{name}-out"
        out.mkdir()
        runs.append(judge_sheet_changes(setup, change_list(base / f"{name}.json", *listed), out=out, checks=Checks()))
    return Runs(*runs)


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Runs:
    """:func:`judge_runs`, once per module."""
    return judge_runs(tmp_path_factory.mktemp("runs"))


def _drawer(root: Path, out: Path, /) -> Path:
    """A stand-in for ``schematic_pdf``: an empty PDF."""
    del root
    out.write_bytes(b"%PDF stand-in")
    return out


def real_design(tmp_path: Path, runs: Runs, *, approved: Sequence[dict[str, Any]] = APPROVED) -> GeneratorSetup:
    """The design as a user has it in ``tmp_path/real``, and the setup a review stages for it.

    The approved drawing's root, a project of the user's own (so the judged one, with the label offset ratio set,
    differs), ``approved`` as the list beside them, the board's netlist beside ``real/``, the stand-in as the
    generator, run from ``tmp_path``.
    """
    real = tmp_path / "real"
    real.mkdir(parents=True)
    shutil.copyfile(runs.before.run.root, real / TOP)
    (real / PROJECT).write_text(USER_PROJECT, encoding="utf-8")
    (tmp_path / "board.net").write_text("(export)\n", encoding="utf-8")
    listed = change_list(real / SHEET_CHANGES, *approved)
    return GeneratorSetup(
        argv=(sys.executable, str(STAND_IN), str(real / TOP)),
        workdir=str(tmp_path),
        root=str(real / TOP),
        netlist="board.net",
        changes=str(listed),
        timeout=HANG_GUARD,
    )


def proposal(
    setup: GeneratorSetup,
    runs: Runs,
    *,
    kept: Sequence[dict[str, Any]] = KEPT,
    drawn: GeneratorRun | None = None,
    **update: object,
) -> SchematicProposal:
    """The proposal a review of ``setup`` that kept ``kept`` writes beside its root, its report updated by ``update``.

    The judged files are those of ``drawn``, by default :data:`KEPT`'s run: a test that keeps another list never
    writes them.
    """
    after = drawn or runs.after.run
    kept_entries = entries(*kept)
    given = schematic_inputs(setup)
    fields: dict[str, object] = {
        "root": TOP,
        "setup": setup,
        "inputs": given.files,
        "netlist": given.netlist,
        "approved": given.approved,
        "before": runs.before.key,
        "after": runs.after.key,
        "judged": judged_files(after),
        "changes_sha256": entries_digest(kept_entries),
        "run": RUN,
        "model": "opus",
        "created": NOW,
    }
    report = SchematicReport.model_validate({**fields, **update})
    folder = proposal_folder(Path(setup.root), NOW)
    drawing = ReviewedDrawing(before=runs.before.run.root, after=after)
    return write_schematic_proposal(folder, report=report, changes=kept_entries, drawing=drawing, render=_drawer)


def named(setup: GeneratorSetup) -> GeneratorSource:
    """The generator a review of ``setup`` ran, named again as its user names it: the command, from its folder."""
    return given_generator(setup.argv, workdir=Path(setup.workdir))


def generator_file(setup: GeneratorSetup) -> Path:
    """The project's generator file beside ``setup``'s root, naming the generator the review of ``setup`` ran."""
    root = Path(setup.root)
    workdir = os.path.relpath(setup.workdir, root.parent)
    path = root.parent / GENERATOR_FILE
    path.write_text(json.dumps({"argv": list(setup.argv), "workdir": workdir}), encoding="utf-8")
    return path


def proposal_at(base: Path) -> SchematicProposal:
    """A whole proposal of :data:`KEPT` under ``base``, its drawings judged there, the generator file beside its
    root: for tests outside this module."""
    runs = judge_runs(base / "runs")
    setup = real_design(base, runs)
    generator_file(setup)
    return proposal(setup, runs)


def applied(
    folder: Path,
    *,
    accept: bool = False,
    force: bool = False,
    checks: Checks | None = None,
    generator: GeneratorSource | None = None,
) -> SchematicApplyData:
    """``schematic apply-review`` of ``folder``; its answer is yes exactly when it wrote.

    ``generator`` defaults to the one the proposal's report stores, named again as its user names it.
    """
    source = generator if generator is not None else named(read_schematic_proposal(folder).report.setup)
    outcome = apply_schematic_review(folder, source, accept=accept, force=force, checks=checks or Checks())
    assert isinstance(outcome.data, SchematicApplyData), outcome.data
    assert outcome.answer is (Answer.YES if outcome.data.step is SchematicApplyStep.WRITTEN else Answer.NO)
    return outcome.data


def trim(folder: Path, *raw: dict[str, Any]) -> None:
    """Save ``changes.json`` holding ``raw``, as a user editing the list does."""
    (folder / PROPOSAL_CHANGES).write_text(json.dumps({"changes": list(raw)}, indent=4), encoding="utf-8")


def hashes(folder: Path) -> dict[str, str]:
    """The SHA-256 of every file directly in ``folder``."""
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


def _real(setup: GeneratorSetup) -> Path:
    return Path(setup.root).parent


#: A user's generator script that imports a module of its own, ``layout.py`` beside it, as a real one does: the
#: review's input hashes cover the script, not the module. It runs the stand-in in ``layout.MODE`` and pads the root
#: sheet it wrote with ``layout.PAD`` bytes of comment lines.
GENERATOR_SCRIPT = """\
import os
import runpy
import sys
from pathlib import Path

sys.dont_write_bytecode = True
import layout

root = sys.argv[1]
sys.argv = [{stand_in!r}, root, layout.MODE]
runpy.run_path({stand_in!r}, run_name="__main__")
line = b"# " + b"x" * 1021 + b"\\n"
with (Path(os.environ["KICAD_SKILL_DESIGN_OUT"]) / Path(root).name).open("ab") as sheet:
    for _ in range(layout.PAD // len(line)):
        sheet.write(line)
"""


def edit_layout(setup: GeneratorSetup, *, pad: int = 0) -> None:
    """Save the generator's ``layout.py`` with ``pad``, as a user editing a module the generator imports does."""
    Path(setup.argv[1]).with_name("layout.py").write_text(f"MODE = 'honest'\nPAD = {pad}\n", encoding="utf-8")


def module_design(tmp_path: Path, runs: Runs, *, pad: int = 0) -> tuple[GeneratorSetup, SchematicProposal]:
    """:func:`real_design` with :data:`GENERATOR_SCRIPT` as the generator, and the proposal of its review of KEPT.

    The judged files are what that generator draws for :data:`KEPT` with ``pad``, judged by the real judge.
    """
    real = real_design(tmp_path, runs)
    script = tmp_path / "generator" / "generate.py"
    script.parent.mkdir()
    script.write_text(GENERATOR_SCRIPT.format(stand_in=str(STAND_IN)), encoding="utf-8")
    setup = real.model_copy(update={"argv": (sys.executable, str(script), real.root)})
    edit_layout(setup, pad=pad)
    out = tmp_path / "judged-out"
    out.mkdir()
    judged = judge_sheet_changes(setup, change_list(tmp_path / "kept.json", *KEPT), out=out, checks=Checks())
    return setup, proposal(setup, runs, drawn=judged.run, after=judged.key)


# -- the merge -------------------------------------------------------------------------------------------------------


def test_the_judged_list_keeps_its_own_order_after_the_approved_entries_whose_key_it_lacks() -> None:
    approved = entries(move(12), IN_LEFT, OUT_RIGHT)
    changes = entries(R1_LEFT, {**OUT_RIGHT, "dx": 2.54}, move(2))
    merged = merge_entries(approved, changes)
    assert merged == entries(IN_LEFT, R1_LEFT, {**OUT_RIGHT, "dx": 2.54}, move(2))


def test_a_label_s_key_is_its_net_and_where_the_generator_puts_it_a_move_s_its_part_and_unit() -> None:
    other_place = {**IN_LEFT, "from": [38.1, 63.5]}
    other_unit = {**move(2), "unit": 2}
    keys = [entry_key(entry) for entry in entries(IN_LEFT, other_place, move(2), other_unit)]
    assert keys == [
        LabelKey(TOP, "IN", (38.1, 50.8)),
        LabelKey(TOP, "IN", (38.1, 63.5)),
        SymbolKey("move", TOP, "R2", 1),
        SymbolKey("move", TOP, "R2", 2),
    ]
    merged = merge_entries(entries(IN_LEFT, move(2)), entries(other_place, other_unit))
    assert len(merged) == 4, "another place or another unit is another key: added, nothing replaced"


def turn(angle: int = 90) -> dict[str, Any]:
    """R2 turned by ``angle`` about its origin, as a change list holds it."""
    return {"kind": "turn", "sheet": TOP, "ref": "R2", "unit": 1, "from": move(0)["from"], "angle": angle}


def test_a_turn_is_its_own_key_beside_the_move_of_its_unit_and_replaces_only_a_turn() -> None:
    added = attempt(lambda: merge_entries(entries(move(12)), entries(turn(90))))
    assert added == entries(move(12), turn(90)), "a turn never replaces the move of its unit"
    merged = merge_entries(entries(move(12), turn(90)), entries(move(2), turn(180)))
    assert merged == entries(move(2), turn(180)), "each replaced the approved entry of its own kind"
    outcome = attempt(lambda: merge_entries(entries(IN_LEFT), entries(turn(90), move(2), turn(180))))
    assert isinstance(outcome, InputError), outcome
    assert f"changes.json holds two entries for the turn of R2 unit 1 on {TOP} (entries 0 and 2)" in str(outcome)


#: R2 moved four grid steps down, and turned by 90 degrees where that move put its origin: the stand-in applies both.
R2_DOWN = move(0, down=4)
R2_TURNED_THERE: dict[str, Any] = {**turn(90), "from": [76.2, 55.88]}


def test_a_turn_listed_after_the_move_it_depends_on_stays_after_it_when_it_replaces_an_approved_turn() -> None:
    merged = merge_entries(entries(turn(90)), entries(R2_DOWN, R2_TURNED_THERE))
    assert merged == entries(R2_DOWN, R2_TURNED_THERE), "the judged order: the turn names where the move put R2"


def test_a_judged_move_then_turn_replacing_an_approved_turn_is_written_as_judged_none_of_it_stale(
    tmp_path: Path, runs: Runs
) -> None:
    setup = real_design(tmp_path, runs, approved=(turn(90),))
    out = tmp_path / "judged-out"
    out.mkdir()
    listed = change_list(tmp_path / "kept.json", R2_DOWN, R2_TURNED_THERE)
    judged = judge_sheet_changes(setup, listed, out=out, checks=Checks())
    assert ([e.entry.kind for e in judged.run.receipt.applied], judged.run.receipt.stale) == (["move", "turn"], ())
    read = proposal(setup, runs, kept=(R2_DOWN, R2_TURNED_THERE), drawn=judged.run, after=judged.key)
    data = applied(read.folder)
    assert (data.step, data.stale, data.changes) == (
        SchematicApplyStep.WRITTEN,
        (),
        entries(R2_DOWN, R2_TURNED_THERE),
    )
    assert (_real(setup) / SHEET_CHANGES).read_bytes() == encode_entries(entries(R2_DOWN, R2_TURNED_THERE))


def block(*, dy: float = 2.54, name: str | None = None, parts: tuple[str, ...] = ()) -> dict[str, Any]:
    """A block entry on the top sheet: the block ``name``, or the parts ``parts``, shifted ``dy`` down."""
    named: dict[str, Any] = {"block": name} if name is not None else {"parts": list(parts)}
    return {"kind": "block", "sheet": TOP, **named, "from": [63.5, 50.8], "dx": 0, "dy": dy}


def test_a_block_is_keyed_by_its_name_or_by_its_parts_in_any_order() -> None:
    merged = attempt(
        lambda: merge_entries(entries(block(parts=("R1", "R2"))), entries(block(dy=5.08, parts=("R2", "R1"))))
    )
    assert merged == entries(block(dy=5.08, parts=("R2", "R1"))), "the same parts in another order: replaced"
    named = merge_entries(entries(block(name="mcu")), entries(block(dy=5.08, name="mcu"), block(parts=("R1",))))
    assert named == entries(block(dy=5.08, name="mcu"), block(parts=("R1",))), "a name and a list are two keys"
    assert len(merge_entries(entries(block(name="mcu")), entries(block(name="adc")))) == 2, "two names: two keys"
    outcome = attempt(lambda: merge_entries((), entries(block(parts=("R2", "R1")), move(2), block(parts=("R1", "R2")))))
    assert isinstance(outcome, InputError), outcome
    assert f"changes.json holds two entries for the block of R1, R2 on {TOP} (entries 0 and 2)" in str(outcome)


def test_a_label_s_place_is_keyed_on_the_grid_so_float_noise_names_the_same_label() -> None:
    noisy = {**IN_LEFT, "from": [38.1000000001, 50.8], "dx": 1.27}
    merged = merge_entries(entries(IN_LEFT), entries(noisy))
    assert merged == entries(noisy), "the noisy place is the approved label's: replaced, not added"


@pytest.mark.parametrize("side", ["approved", "changes"])
def test_two_entries_of_one_key_in_either_list_are_refused_naming_both(side: str) -> None:
    twice = entries(move(2), IN_LEFT, move(4))
    lists = (twice, entries(IN_LEFT)) if side == "approved" else (entries(IN_LEFT), twice)
    outcome = attempt(lambda: merge_entries(*lists))
    assert isinstance(outcome, InputError), outcome
    where = SHEET_CHANGES if side == "approved" else "changes.json"
    assert f"{where} holds two entries for the move of R2 unit 1 on {TOP} (entries 0 and 2)" in str(outcome)


def _labels(count: int, *, row: float) -> tuple[AnyEntry, ...]:
    return entries(*({**IN_LEFT, "net": f"N{index}", "from": [round(index * 1.27, 2), row]} for index in range(count)))


def test_a_merge_of_more_entries_than_a_list_holds_is_refused() -> None:
    at_cap = attempt(lambda: merge_entries(_labels(200, row=0), _labels(56, row=1.27)))
    assert isinstance(at_cap, tuple), at_cap
    assert len(at_cap) == MAX_SHEET_CHANGES
    outcome = attempt(lambda: merge_entries(_labels(200, row=0), _labels(57, row=1.27)))
    assert isinstance(outcome, InputError), outcome
    assert f"would hold 257 entries, more than {MAX_SHEET_CHANGES}" in str(outcome)


def _merge_peak(count: int) -> int:
    approved, changes = _labels(count, row=0), _labels(count, row=1.27)
    tracemalloc.start()
    try:
        merge_entries(approved, changes)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_the_memory_a_merge_holds_grows_by_at_most_1_kb_per_entry() -> None:
    small, large = _merge_peak(16), _merge_peak(128)
    assert large - small < (128 - 16) * 2 * 1024, (small, large)


# -- a list as the review judged it ----------------------------------------------------------------------------------


def test_an_untouched_list_writes_the_judged_sheets_the_merged_list_and_the_receipt(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    data = applied(read.folder)
    real = _real(setup)
    assert (data.step, data.trimmed, data.before, data.after, data.rejudged) == (
        SchematicApplyStep.WRITTEN,
        False,
        CROWDED,
        CLEAN,
        None,
    )
    for name in (TOP, PROJECT, RECEIPT):
        assert (real / name).read_bytes() == (read.judged / name).read_bytes(), name
    assert (real / SHEET_CHANGES).read_bytes() == encode_entries(entries(*KEPT))
    assert data.changes == entries(*KEPT)
    assert [Path(w.path).name for w in data.writes] == [TOP, PROJECT, SHEET_CHANGES, RECEIPT]


def test_the_generator_run_for_real_afterwards_draws_exactly_what_was_written(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    assert applied(proposal(setup, runs).folder).step is SchematicApplyStep.WRITTEN
    real = _real(setup)
    written = hashes(real)
    env = {k: v for k, v in os.environ.items() if k not in {"KICAD_SKILL_DESIGN_OUT", "KICAD_SKILL_SHEET_CHANGES"}}
    done = subprocess.run(setup.argv, env=env, capture_output=True, check=False)  # noqa: S603 - this Python
    assert done.returncode == 0, done.stderr
    assert hashes(real) == written, "the written list beside the root draws the written sheets again"


def test_a_list_saved_again_with_other_spacing_is_untouched_and_written(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    trim(read.folder, *KEPT)
    assert applied(read.folder).step is SchematicApplyStep.WRITTEN


def test_files_already_holding_their_bytes_are_left_alone(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    real = _real(setup)
    shutil.copyfile(runs.after.run.root.parent / PROJECT, real / PROJECT)
    read = proposal(setup, runs)
    data = applied(read.folder)
    assert [Path(w.path).name for w in data.writes] == [TOP, SHEET_CHANGES, RECEIPT]


def test_an_untouched_list_whose_judged_key_counts_a_refusal_is_not_written(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs, after=CLEAN.model_copy(update={"refused": 1}))
    before = hashes(_real(setup))
    data = applied(read.folder)
    assert (data.step, data.after.refused if data.after else None, data.writes) == (SchematicApplyStep.REFUSED, 1, ())
    assert hashes(_real(setup)) == before


def test_a_kept_list_whose_only_refusals_are_stale_entries_drops_them_and_is_judged_again(
    tmp_path: Path, runs: Runs
) -> None:
    """A stored key counting stale entries only (none refused, the netlist the same) takes F9's path: the stale
    entries are reported and dropped, the rest judged again and stored; never ``refused``."""
    setup = real_design(tmp_path, runs, approved=(*APPROVED, R9))
    judged: list[SchematicJudged] = []
    for name, listed in (("before", (*APPROVED, R9)), ("after", (*KEPT, R9))):
        out = tmp_path / f"{name}-out"
        out.mkdir()
        listed_file = change_list(tmp_path / f"{name}.json", *listed)
        judged.append(judge_sheet_changes(setup, listed_file, out=out, checks=Checks()))
    before_run, after_run = judged
    assert (before_run.key.refused, after_run.key.refused, len(after_run.run.receipt.stale)) == (1, 1, 1)
    read = proposal(setup, runs, kept=(*KEPT, R9), drawn=after_run.run, before=before_run.key, after=after_run.key)
    unchanged = hashes(_real(setup))
    data = applied(read.folder)
    assert (data.step, data.after, data.changes) == (SchematicApplyStep.REJUDGED, CLEAN, entries(*KEPT))
    assert [(entry.index, entry.entry) for entry in data.stale] == [(2, entries(R9)[0])]
    assert hashes(_real(setup)) == unchanged
    assert applied(read.folder, accept=True).step is SchematicApplyStep.WRITTEN
    assert (_real(setup) / SHEET_CHANGES).read_bytes() == encode_entries(entries(*KEPT))


def test_a_kept_list_with_a_stale_entry_whose_sheets_also_join_other_pins_is_refused_not_judged_again(
    tmp_path: Path, runs: Runs
) -> None:
    """One refusal more than the stale entries is the netlist's: a wrong drawing, never written or judged again."""
    setup = real_design(tmp_path, runs)
    out = tmp_path / "after-out"
    out.mkdir()
    after = judge_sheet_changes(setup, change_list(tmp_path / "after.json", *KEPT, R9), out=out, checks=Checks())
    mismatched = after.key.model_copy(update={"refused": 2})
    read = proposal(setup, runs, kept=(*KEPT, R9), drawn=after.run, after=mismatched)
    unchanged = hashes(_real(setup))
    checks = Checks()
    data = applied(read.folder, checks=checks)
    assert (data.step, data.after, data.writes, checks.roots) == (SchematicApplyStep.REFUSED, mismatched, (), [])
    assert hashes(_real(setup)) == unchanged


def test_a_list_the_merge_changes_is_judged_again_though_untrimmed(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs, kept=(move(2),))
    checks = Checks()
    data = applied(read.folder, checks=checks)
    assert (data.step, data.trimmed, data.changes) == (SchematicApplyStep.REJUDGED, False, entries(IN_LEFT, move(2)))
    assert len(checks.roots) == 2


# -- the write guard -------------------------------------------------------------------------------------------------


def test_a_kicad_lock_on_the_root_refuses_every_file_whatever_force_says(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    real = _real(setup)
    (real / lock_name(real / TOP)).write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    before = hashes(real)
    outcome = apply_schematic_review(read.folder, named(setup), force=True, checks=Checks())
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData), outcome.data
    assert (outcome.data.write.verdict, Path(outcome.data.write.path).name) == ("refuse_locked", TOP)
    assert hashes(real) == before


def test_a_kicad_lock_on_the_root_refuses_the_list_too_when_the_sheets_are_already_written(
    tmp_path: Path, runs: Runs
) -> None:
    setup = real_design(tmp_path, runs)
    real = _real(setup)
    for name in (TOP, PROJECT):
        shutil.copyfile(runs.after.run.root.parent / name, real / name)
    read = proposal(setup, runs)
    (real / lock_name(real / TOP)).write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    before = hashes(real)
    outcome = apply_schematic_review(read.folder, named(setup), checks=Checks())
    assert isinstance(outcome.data, RefusedData), outcome.data
    assert (outcome.data.write.verdict, Path(outcome.data.write.path).name) == ("refuse_locked", TOP)
    assert hashes(real) == before, "KiCad holds the design open: the list beside it is not changed under it"


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo).returncode == 0


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_a_tracked_list_with_uncommitted_changes_is_written_only_with_force(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    real = _real(setup)
    _git(real, "init", "-q")
    _git(real, "add", "--", TOP, PROJECT, SHEET_CHANGES)
    _git(real, "commit", "-q", "-m", "approved")
    edited = encode_entries(entries(*APPROVED))
    (real / SHEET_CHANGES).write_bytes(edited)
    read = proposal(setup, runs)
    before = hashes(real)
    outcome = attempt(lambda: apply_schematic_review(read.folder, named(setup), checks=Checks()))
    assert isinstance(outcome, Outcome), outcome
    assert isinstance(outcome.data, RefusedData), outcome.data
    assert (outcome.data.write.verdict, Path(outcome.data.write.path).name) == ("refuse_dirty", SHEET_CHANGES)
    assert hashes(real) == before, "the sheets cleared before the list was refused are not written either"
    data = applied(read.folder, force=True)
    assert data.step is SchematicApplyStep.WRITTEN
    assert (real / f"{SHEET_CHANGES}.bak").read_bytes() == edited


# -- inputs ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("accept", [False, True], ids=["apply", "accept"])
def test_a_changed_input_is_named_before_anything_else_and_nothing_is_written(
    tmp_path: Path, runs: Runs, accept: bool
) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    real = _real(setup)
    (real / TOP).write_text("(kicad_sch edited)\n", encoding="utf-8")
    (real / "child.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    before = hashes(real)
    checks = Checks()
    data = applied(read.folder, accept=accept, checks=checks)
    assert (data.step, data.changed) == (SchematicApplyStep.INPUTS_CHANGED, (TOP, "child.kicad_sch"))
    assert (hashes(real), checks.roots) == (before, [])


def test_an_autosave_kicad_writes_beside_the_root_after_the_review_changes_nothing(tmp_path: Path, runs: Runs) -> None:
    """KiCad 10 names its autosave copy of a sheet ``_autosave-<sheet>`` beside it: not a sheet of the design."""
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    (_real(setup) / f"_autosave-{TOP}").write_text("(kicad_sch autosaved)\n", encoding="utf-8")
    data = applied(read.folder)
    assert (data.step, data.changed) == (SchematicApplyStep.WRITTEN, ())


def test_a_malformed_list_beside_the_root_is_an_input_error(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs, approved=(move(12), IN_LEFT, move(4)))
    read = proposal(setup, runs)
    outcome = attempt(lambda: apply_schematic_review(read.folder, named(setup), checks=Checks()))
    assert isinstance(outcome, InputError), outcome
    assert f"{SHEET_CHANGES} holds two entries" in str(outcome)


def test_without_a_list_beside_the_root_the_kept_list_is_the_whole_merge(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    real = _real(setup)
    (real / SHEET_CHANGES).unlink()
    setup = setup.model_copy(update={"changes": None})
    read = proposal(setup, runs)
    data = applied(read.folder)
    assert (data.step, data.changes) == (SchematicApplyStep.WRITTEN, entries(*KEPT))
    assert (real / SHEET_CHANGES).read_bytes() == encode_entries(entries(*KEPT))


# -- a trimmed list: judged again, then accepted ---------------------------------------------------------------------


def test_a_trimmed_list_is_judged_again_and_stored_and_nothing_is_written(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    trim(read.folder, move(4), IN_LEFT)
    before = hashes(_real(setup))
    checks = Checks()
    data = applied(read.folder, checks=checks)
    assert (data.step, data.trimmed, data.before, data.after, data.netlist_same) == (
        SchematicApplyStep.REJUDGED,
        True,
        CROWDED,
        CLEAN,
        True,
    )
    assert data.changes == entries(move(4), IN_LEFT)
    assert data.rejudged == str(read.folder / REJUDGED_FOLDER)
    assert (read.folder / REJUDGED_FOLDER / REJUDGED_RECORD).is_file()
    assert "(at 81.28 50.8" in (read.folder / REJUDGED_FOLDER / TOP).read_text(encoding="utf-8")
    assert hashes(_real(setup)) == before
    assert len(checks.roots) == 2


def test_accept_writes_exactly_the_stored_re_judge_and_the_list_it_was_judged_with(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    trim(read.folder, move(4), IN_LEFT)
    assert applied(read.folder).step is SchematicApplyStep.REJUDGED
    checks = Checks()
    data = applied(read.folder, accept=True, checks=checks)
    real = _real(setup)
    assert (data.step, data.after, data.rejudged) == (SchematicApplyStep.WRITTEN, CLEAN, str(read.folder / "rejudged"))
    for name in (TOP, PROJECT, RECEIPT):
        assert (real / name).read_bytes() == (read.folder / REJUDGED_FOLDER / name).read_bytes(), name
    assert (real / SHEET_CHANGES).read_bytes() == encode_entries(entries(move(4), IN_LEFT))
    assert checks.roots == [], "accept runs no KiCad check, only the generator that must reproduce the stored files"


def test_a_stale_entry_is_dropped_reported_and_the_rest_judged_again(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    trim(read.folder, move(2), R9, IN_LEFT)
    checks = Checks()
    data = applied(read.folder, checks=checks)
    assert (data.step, data.after, data.changes) == (SchematicApplyStep.REJUDGED, CLEAN, entries(*KEPT))
    assert [(entry.index, entry.entry) for entry in data.stale] == [(1, entries(R9)[0])]
    assert len(checks.roots) == 4, "judged with the stale entry, then once more without it"
    accepted = applied(read.folder, accept=True)
    assert accepted.step is SchematicApplyStep.WRITTEN
    assert (_real(setup) / SHEET_CHANGES).read_bytes() == encode_entries(entries(*KEPT))


def test_a_list_left_as_the_approved_one_by_its_stale_entries_is_unchanged(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    trim(read.folder, R9)
    checks = Checks()
    data = applied(read.folder, checks=checks)
    assert (data.step, data.changes, [e.index for e in data.stale]) == (
        SchematicApplyStep.UNCHANGED,
        entries(*APPROVED),
        [2],
    )
    assert len(checks.roots) == 2
    assert not (read.folder / REJUDGED_FOLDER).exists()


def test_an_emptied_list_merges_to_the_approved_one_runs_nothing_and_drops_a_stored_re_judge(
    tmp_path: Path, runs: Runs
) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    trim(read.folder, move(4), IN_LEFT)
    assert applied(read.folder).step is SchematicApplyStep.REJUDGED
    trim(read.folder)
    checks = Checks()
    data = applied(read.folder, checks=checks)
    assert (data.step, data.changes, checks.roots) == (SchematicApplyStep.UNCHANGED, entries(*APPROVED), [])
    assert not (read.folder / REJUDGED_FOLDER).exists()


def test_a_re_judge_with_a_refused_entry_shows_it_and_stores_nothing(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    trim(read.folder, move(20), IN_LEFT)
    data = applied(read.folder)
    assert (data.step, data.after.refused if data.after else None) == (SchematicApplyStep.REFUSED, 1)
    assert [(e.index, e.reason.value if e.reason else None) for e in data.refused] == [(0, "wire-overlap")]
    assert not (read.folder / REJUDGED_FOLDER).exists()


def test_a_re_judge_whose_sheets_join_other_pins_stores_nothing(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    trim(read.folder, move(4), IN_LEFT)
    data = applied(read.folder, checks=Checks(same=False))
    assert (data.step, data.netlist_same, data.refused) == (SchematicApplyStep.REFUSED, False, ())
    assert not (read.folder / REJUDGED_FOLDER).exists()


def test_a_re_judge_worse_than_the_approved_drawing_shows_its_key_and_stores_nothing(
    tmp_path: Path, runs: Runs
) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    trim(read.folder, move(4), IN_LEFT)
    data = applied(read.folder, checks=Checks(erc=1))
    assert (data.step, data.before, data.after.erc_errors if data.after else None) == (
        SchematicApplyStep.NOT_BETTER,
        CROWDED,
        1,
    )
    assert not (read.folder / REJUDGED_FOLDER).exists()


def test_a_re_judge_only_as_good_as_the_approved_drawing_stores_nothing(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs, before=CLEAN)
    trim(read.folder, move(4), IN_LEFT)
    data = applied(read.folder)
    assert (data.step, data.before, data.after) == (SchematicApplyStep.NOT_BETTER, CLEAN, CLEAN)
    assert not (read.folder / REJUDGED_FOLDER).exists()


def test_a_list_judged_no_better_drops_the_re_judge_an_earlier_call_stored(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    trim(read.folder, move(4), IN_LEFT)
    assert applied(read.folder).step is SchematicApplyStep.REJUDGED
    trim(read.folder, move(20), IN_LEFT)
    assert applied(read.folder).step is SchematicApplyStep.REFUSED
    assert not (read.folder / REJUDGED_FOLDER).exists()
    assert applied(read.folder, accept=True).step is SchematicApplyStep.NOTHING_TO_ACCEPT


def test_accept_with_no_re_judge_stored_is_refused_and_writes_nothing(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    before = hashes(_real(setup))
    assert applied(read.folder, accept=True).step is SchematicApplyStep.NOTHING_TO_ACCEPT
    assert hashes(_real(setup)) == before


def test_accept_after_changes_json_changed_again_is_refused(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    trim(read.folder, move(4), IN_LEFT)
    assert applied(read.folder).step is SchematicApplyStep.REJUDGED
    before = hashes(_real(setup))
    trim(read.folder, move(6), IN_LEFT)
    assert applied(read.folder, accept=True).step is SchematicApplyStep.CHANGED_AGAIN
    assert hashes(_real(setup)) == before


def test_a_re_judge_recorded_from_other_inputs_is_not_accepted(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    trim(read.folder, move(4), IN_LEFT)
    assert applied(read.folder).step is SchematicApplyStep.REJUDGED
    record_file = read.folder / REJUDGED_FOLDER / REJUDGED_RECORD
    record = json.loads(record_file.read_text(encoding="utf-8"))
    record["inputs"][0]["sha256"] = "0" * 64
    record_file.write_text(json.dumps(record), encoding="utf-8")
    before = hashes(_real(setup))
    assert applied(read.folder, accept=True).step is SchematicApplyStep.STORED_CHANGED
    assert hashes(_real(setup)) == before


def test_a_stored_receipt_larger_than_a_receipt_may_be_is_an_input_error(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    folder = tmp_path / "padded-out"
    shutil.copytree(runs.after.run.root.parent, folder)
    with (folder / RECEIPT).open("ab") as receipt:
        receipt.write(b" " * MAX_RECEIPT_BYTES)
    drawn = GeneratorRun(receipt=runs.after.run.receipt, root=folder / TOP, log="", seconds=0.0)
    read = proposal(setup, runs, drawn=drawn)
    before = hashes(_real(setup))
    outcome = attempt(lambda: apply_schematic_review(read.folder, named(setup), checks=Checks()))
    assert isinstance(outcome, InputError), outcome
    assert f"is larger than {MAX_RECEIPT_BYTES} bytes" in str(outcome)
    assert hashes(_real(setup)) == before


# -- the stored files must still be what the generator draws ---------------------------------------------------------


def test_stored_files_the_generator_still_draws_are_written(tmp_path: Path, runs: Runs) -> None:
    setup, read = module_design(tmp_path, runs)
    data = applied(read.folder)
    assert (data.step, data.reproduced) == (SchematicApplyStep.WRITTEN, True)
    assert (_real(setup) / TOP).read_bytes() == (read.judged / TOP).read_bytes()


def test_stored_files_an_edited_module_of_the_generator_no_longer_draws_are_judged_again_not_written(
    tmp_path: Path, runs: Runs
) -> None:
    setup, read = module_design(tmp_path, runs)
    unchanged = hashes(_real(setup))
    edit_layout(setup, pad=1024)
    data = applied(read.folder)
    assert (data.step, data.writes) == (SchematicApplyStep.REJUDGED, ())
    assert (data.reproduced, data.changes, data.after) == (False, entries(*KEPT), CLEAN)
    assert hashes(_real(setup)) == unchanged, "the inputs' hashes do not cover the module: nothing else caught it"
    accepted = applied(read.folder, accept=True)
    assert (accepted.step, accepted.reproduced) == (SchematicApplyStep.WRITTEN, True)
    assert (_real(setup) / TOP).read_bytes() == (read.folder / REJUDGED_FOLDER / TOP).read_bytes()
    assert (_real(setup) / TOP).read_bytes().endswith(b"x" * 1021 + b"\n"), "the drawing the generator makes now"


def test_accept_of_a_re_judge_the_generator_no_longer_draws_judges_again_and_stores_that_for_the_next_accept(
    tmp_path: Path, runs: Runs
) -> None:
    setup, read = module_design(tmp_path, runs)
    trim(read.folder, move(4), IN_LEFT)
    first = applied(read.folder)
    assert first.step is SchematicApplyStep.REJUDGED
    stored = hashes(read.folder / REJUDGED_FOLDER)
    unchanged = hashes(_real(setup))
    edit_layout(setup, pad=1024)
    again = applied(read.folder, accept=True)
    assert (again.step, again.writes) == (SchematicApplyStep.REJUDGED, ())
    assert first.reproduced is None, "a first call judging a trimmed list writes no stored files, so checks none"
    assert (again.reproduced, again.changes) == (False, entries(move(4), IN_LEFT))
    assert hashes(_real(setup)) == unchanged
    assert hashes(read.folder / REJUDGED_FOLDER) != stored, "the fresh re-judge replaced the stale one"
    accepted = applied(read.folder, accept=True)
    assert (accepted.step, accepted.reproduced) == (SchematicApplyStep.WRITTEN, True)
    assert (_real(setup) / SHEET_CHANGES).read_bytes() == encode_entries(entries(move(4), IN_LEFT))


def test_a_review_whose_agent_left_out_an_approved_entry_is_written_as_judged(tmp_path: Path, runs: Runs) -> None:
    """The agent's list moves R2 only; the judge keeps the approved label with it, so the proposal applies as judged."""
    setup = real_design(tmp_path, runs)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / SETUP).write_text(setup.model_dump_json(), encoding="utf-8")
    outcome = judge_changes(change_list(ws / "mine.json", move(2)), workspace=ws, checks=Checks())
    assert isinstance(outcome.data, SchematicJudgeData)
    assert outcome.data.kept
    kept = [entry.model_dump(mode="json", by_alias=True) for entry in outcome.data.changes]
    out = tmp_path / "kept-out"
    out.mkdir()
    judged = judge_sheet_changes(setup, change_list(tmp_path / "kept.json", *kept), out=out, checks=Checks())
    data = applied(proposal(setup, runs, kept=kept, drawn=judged.run, after=judged.key).folder)
    assert (data.step, data.changes) == (SchematicApplyStep.WRITTEN, entries(IN_LEFT, move(2)))


#: A user's generator that draws the stand-in and then, while ``counter.txt`` lies beside it, counts its runs there
#: and writes the count into the root sheet: a generator that never draws the same bytes twice.
COUNTING_SCRIPT = """\
import os
import runpy
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = sys.argv[1]
sys.argv = [{stand_in!r}, root]
runpy.run_path({stand_in!r}, run_name="__main__")
counter = Path(__file__).with_name("counter.txt")
if counter.is_file():
    count = int(counter.read_text(encoding="utf-8")) + 1
    counter.write_text(str(count), encoding="utf-8")
    with (Path(os.environ["KICAD_SKILL_DESIGN_OUT"]) / Path(root).name).open("a", encoding="utf-8") as sheet:
        sheet.write(f"# run {{count}}\\n")
"""


def counting_design(tmp_path: Path, runs: Runs) -> tuple[GeneratorSetup, SchematicProposal]:
    """:func:`real_design` with :data:`COUNTING_SCRIPT` as the generator, not counting yet, and the proposal of its
    review of KEPT."""
    real = real_design(tmp_path, runs)
    script = tmp_path / "generator" / "generate.py"
    script.parent.mkdir()
    script.write_text(COUNTING_SCRIPT.format(stand_in=str(STAND_IN)), encoding="utf-8")
    setup = real.model_copy(update={"argv": (sys.executable, str(script), real.root)})
    out = tmp_path / "judged-out"
    out.mkdir()
    judged = judge_sheet_changes(setup, change_list(tmp_path / "kept.json", *KEPT), out=out, checks=Checks())
    return setup, proposal(setup, runs, drawn=judged.run, after=judged.key)


def start_counting(setup: GeneratorSetup) -> None:
    """Make the generator of :func:`counting_design` write its run count into the root from its next run on."""
    Path(setup.argv[1]).with_name("counter.txt").write_text("0", encoding="utf-8")


def test_a_generator_that_draws_other_bytes_each_run_is_not_reproducible_and_nothing_is_written_or_stored(
    tmp_path: Path, runs: Runs
) -> None:
    setup, read = counting_design(tmp_path, runs)
    start_counting(setup)
    unchanged = hashes(_real(setup))
    data = applied(read.folder)
    assert (data.step, data.reproduced, data.unreproduced) == (SchematicApplyStep.NOT_REPRODUCIBLE, False, (TOP,))
    assert data.changes == entries(*KEPT)
    assert (data.writes, data.rejudged) == ((), None)
    assert not (read.folder / REJUDGED_FOLDER).exists(), "a re-judge no later run draws again is never stored"
    assert hashes(_real(setup)) == unchanged


def test_accept_of_a_re_judge_a_generator_that_draws_other_bytes_each_run_cannot_draw_again_is_not_reproducible(
    tmp_path: Path, runs: Runs
) -> None:
    setup, read = counting_design(tmp_path, runs)
    trim(read.folder, move(4), IN_LEFT)
    assert applied(read.folder).step is SchematicApplyStep.REJUDGED
    start_counting(setup)
    unchanged = hashes(_real(setup))
    data = applied(read.folder, accept=True)
    assert (data.step, data.reproduced, data.unreproduced) == (SchematicApplyStep.NOT_REPRODUCIBLE, False, (TOP,))
    assert hashes(_real(setup)) == unchanged


# -- the generator that runs: the one the caller names, equal to the review's --------------------------------------


def _marker_command(marker: Path) -> list[str]:
    """A command that writes ``marker`` when it runs: what an edited report.json could name instead."""
    return [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"]


@pytest.mark.parametrize("accept", [False, True], ids=["apply", "accept"])
def test_a_proposal_whose_stored_generator_was_edited_is_refused_naming_both_and_runs_nothing(
    tmp_path: Path, runs: Runs, accept: bool
) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    marker = tmp_path / "ran-from-report"
    report = read.folder / "report.json"
    held = json.loads(report.read_text(encoding="utf-8"))
    held["setup"]["argv"] = _marker_command(marker)
    report.write_text(json.dumps(held), encoding="utf-8")
    unchanged = hashes(_real(setup))
    outcome = attempt(lambda: apply_schematic_review(read.folder, named(setup), accept=accept, checks=Checks()))
    assert isinstance(outcome, GeneratorDiffersError), outcome
    assert (outcome.named, outcome.stored) == (setup.argv, tuple(_marker_command(marker)))
    assert f"is not the one the review ran, [{sys.executable!r}, '-c'," in str(outcome)
    assert not marker.exists(), "the command the proposal names never ran"
    assert hashes(_real(setup)) == unchanged


def test_the_review_s_command_named_from_another_folder_is_refused_and_from_its_own_written(
    tmp_path: Path, runs: Runs
) -> None:
    """Words after the program are compared as written; a relative one is read against the folder, so the folder
    must be the review's too."""
    shutil.copyfile(STAND_IN, tmp_path / STAND_IN.name)
    real = real_design(tmp_path, runs)
    setup = real.model_copy(update={"argv": (sys.executable, STAND_IN.name, real.root)})
    out = tmp_path / "judged-out"
    out.mkdir()
    judged = judge_sheet_changes(setup, change_list(tmp_path / "kept.json", *KEPT), out=out, checks=Checks())
    read = proposal(setup, runs, drawn=judged.run, after=judged.key)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    shutil.copyfile(STAND_IN, elsewhere / STAND_IN.name)
    words = (sys.executable, STAND_IN.name, real.root)
    outcome = attempt(lambda: applied(read.folder, generator=given_generator(words, workdir=elsewhere)))
    assert isinstance(outcome, GeneratorDiffersError), outcome
    assert (outcome.named_workdir, outcome.stored_workdir) == (str(elsewhere.resolve()), setup.workdir)
    data = applied(read.folder, generator=given_generator(words, workdir=tmp_path))
    assert data.step is SchematicApplyStep.WRITTEN


def test_a_command_with_one_word_more_than_the_review_s_is_refused(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    longer = given_generator((*setup.argv, "smd"), workdir=Path(setup.workdir))
    outcome = attempt(lambda: applied(read.folder, generator=longer))
    assert isinstance(outcome, GeneratorDiffersError), outcome


# -- memory ----------------------------------------------------------------------------------------------------------


def _write_peak(tmp_path: Path, runs: Runs, size: int) -> int:
    """The traced peak of writing a proposal whose root sheet the generator pads by ``size`` bytes of comments."""
    tmp_path.mkdir()
    _, read = module_design(tmp_path, runs, pad=size)
    tracemalloc.start()
    try:
        assert applied(read.folder).step is SchematicApplyStep.WRITTEN
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_a_write_holds_at_most_four_times_the_bytes_of_its_stored_sheets(tmp_path: Path, runs: Runs) -> None:
    # Held: every stored file's bytes once, and the guard's line split of the file it writes (its change summary
    # counts lines), so about three times a sheet's size; the check that the generator reproduces the stored files
    # hashes them a block at a time. Measured 1.36 times the 3 MiB added.
    small = _write_peak(tmp_path / "small", runs, 1 << 20)
    large = _write_peak(tmp_path / "large", runs, 4 << 20)
    assert large - small < 4 * (3 << 20), (small, large)


# -- the command line and MCP ----------------------------------------------------------------------------------------


def _cli(*args: str) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(cli, ["schematic", "apply-review", "--json-bare", *args], obj=build_testing)
    reply: dict[str, Any] = json.loads(result.stdout)
    return result.exit_code, reply


def test_the_cli_exits_0_when_written_1_for_every_other_answer_and_2_for_a_damaged_proposal(
    tmp_path: Path, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    monkeypatch.chdir(tmp_path)  # the folder the review ran in, as its user runs apply-review from it
    code, reply = _cli(str(read.folder), "--accept", "--", *setup.argv)
    assert (code, reply["step"]) == (1, "nothing-to-accept")
    code, reply = _cli(str(read.folder), "--", *setup.argv, "smd")
    assert (code, reply["type"]) == (2, "GeneratorDiffersError")
    code, reply = _cli(str(read.folder), "--", *setup.argv)
    assert (code, reply["step"]) == (0, "written")
    code, reply = _cli(str(read.folder), "--", *setup.argv)
    assert (code, reply["step"], reply["changed"][0]) == (1, "inputs-changed", TOP)
    (read.folder / PROPOSAL_CHANGES).write_text("[", encoding="utf-8")
    code, reply = _cli(str(read.folder), "--", *setup.argv)
    assert (code, reply["type"]) == (2, "InputError")


def test_the_cli_takes_no_apply_review_without_the_generator_s_command(tmp_path: Path, runs: Runs) -> None:
    read = proposal(real_design(tmp_path, runs), runs)
    result = CliRunner().invoke(cli, ["schematic", "apply-review", str(read.folder)], obj=build_testing)
    assert result.exit_code == 2
    assert "Missing argument 'GENERATOR...'" in result.output


def test_the_mcp_tool_writes_an_untouched_proposal(tmp_path: Path, runs: Runs) -> None:
    setup = real_design(tmp_path, runs)
    generator_file(setup)
    read = proposal(setup, runs)
    calls = [ToolCall("schematic_apply_review", {"proposal": str(read.folder)})]
    _, (reply,) = mcp_session(calls, errlog=tmp_path / "server.err")
    assert not reply.is_error, reply.text
    assert (reply.envelope["answer"], reply.envelope["data"]["step"]) == ("yes", "written")
    assert (_real(setup) / TOP).read_bytes() == (read.folder / JUDGED_FOLDER / TOP).read_bytes()


def test_the_mcp_tool_runs_only_the_generator_file_s_command_and_refuses_without_that_file(
    tmp_path: Path, runs: Runs
) -> None:
    setup = real_design(tmp_path, runs)
    read = proposal(setup, runs)
    marker = tmp_path / "ran-from-file"
    unchanged = hashes(_real(setup))
    call = ToolCall("schematic_apply_review", {"proposal": str(read.folder)})
    _, (missing,) = mcp_session([call], errlog=tmp_path / "missing.err")
    file = generator_file(setup.model_copy(update={"argv": tuple(_marker_command(marker))}))
    _, (differs,) = mcp_session([call], errlog=tmp_path / "differs.err")
    prefix = "Error executing tool schematic_apply_review: "
    assert missing.text.startswith(f"{prefix}GeneratorFileMissingError: no {file}"), missing.text
    assert differs.text.startswith(f"{prefix}GeneratorDiffersError: the generator named"), differs.text
    assert not marker.exists(), "the generator file names a command the review did not run: nothing ran"
    assert {name: sha for name, sha in hashes(_real(setup)).items() if name != GENERATOR_FILE} == unchanged


def test_the_mcp_tool_says_it_runs_the_project_s_generator_and_is_annotated_destructive_and_open_world(
    tmp_path: Path,
) -> None:
    tools, _ = mcp_session([], errlog=tmp_path / "server.err")
    tool = next(tool for tool in tools if tool.name == "schematic_apply_review")
    hints = tool.annotations
    assert hints is not None
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint, hints.open_world_hint) == (
        False,
        True,
        False,
        True,
    )
    text = " ".join((tool.description or "").split())
    assert f"runs a program with the user's rights: only the project's own generator, which {GENERATOR_FILE}" in text
