"""The write guard's decision over every combination of lock, git state, existence and force."""

from __future__ import annotations

from pathlib import PurePath

import pytest

from kicad_skill.guard import (
    DESIGN_SUFFIXES,
    GitState,
    GuardInput,
    Lock,
    LockOwner,
    Verdict,
    change_summary,
    decide,
    is_design_file,
    is_project_file,
    parse_lock,
)

BOARD = PurePath("/p/board.kicad_pcb")
OWNED = Lock(PurePath("/p/~board.kicad_pcb.lck"), LockOwner("lab", "ann"))
UNREADABLE = Lock(PurePath("/p/~board.kicad_pro.lck"))


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("git", list(GitState))
@pytest.mark.parametrize("lock", [OWNED, UNREADABLE])
def test_a_lock_refuses_whatever_force_and_git_say(lock: Lock, git: GitState, force: bool) -> None:
    decision = decide(GuardInput(target=BOARD, exists=True, git=git, locks=(lock,)), force=force)
    assert decision.verdict is Verdict.REFUSE_LOCKED
    assert not decision.allowed
    assert decision.locks == (lock,)
    assert str(lock.path) in decision.reason


def test_a_lock_refusal_names_the_owner_and_how_to_clear_a_stale_lock() -> None:
    reason = decide(GuardInput(target=BOARD, exists=True, git=GitState.CLEAN, locks=(OWNED,)), force=False).reason
    assert "ann on lab" in reason
    assert "delete the lock file" in reason


def test_an_unreadable_lock_still_refuses_and_says_what_to_check() -> None:
    reason = decide(GuardInput(target=BOARD, exists=True, git=GitState.CLEAN, locks=(UNREADABLE,)), force=False).reason
    assert "unreadable" in reason


def test_a_lock_refuses_even_a_new_file() -> None:
    state = GuardInput(target=BOARD, exists=False, git=GitState.NOT_IN_REPO, locks=(OWNED,))
    assert decide(state, force=True).verdict is Verdict.REFUSE_LOCKED


@pytest.mark.parametrize(
    ("git", "force", "verdict"),
    [
        (GitState.DIRTY, False, Verdict.REFUSE_DIRTY),
        (GitState.DIRTY, True, Verdict.ALLOW_WITH_BACKUP),
        (GitState.CLEAN, False, Verdict.ALLOW),
        (GitState.CLEAN, True, Verdict.ALLOW),
        (GitState.UNTRACKED, False, Verdict.ALLOW_WITH_BACKUP),
        (GitState.UNTRACKED, True, Verdict.ALLOW_WITH_BACKUP),
        (GitState.NOT_IN_REPO, False, Verdict.ALLOW_WITH_BACKUP),
        (GitState.NOT_IN_REPO, True, Verdict.ALLOW_WITH_BACKUP),
    ],
)
def test_unlocked_existing_design_files_follow_git(git: GitState, force: bool, verdict: Verdict) -> None:
    decision = decide(GuardInput(target=BOARD, exists=True, git=git), force=force)
    assert decision.verdict is verdict
    expected_backup = PurePath("/p/board.kicad_pcb.bak") if verdict is Verdict.ALLOW_WITH_BACKUP else None
    assert decision.backup == expected_backup


def test_the_dirty_refusal_names_force_as_the_remedy() -> None:
    reason = decide(GuardInput(target=BOARD, exists=True, git=GitState.DIRTY), force=False).reason
    assert "force" in reason


@pytest.mark.parametrize("git", list(GitState))
def test_a_new_design_file_is_written_without_backup(git: GitState) -> None:
    decision = decide(GuardInput(target=BOARD, exists=False, git=git), force=False)
    assert decision.verdict is Verdict.ALLOW
    assert decision.backup is None


@pytest.mark.parametrize("name", ["board-F_Cu.gtl", "board_bom.csv", "render_top.png", "board.net", "board.kicad_prl"])
def test_generated_outputs_pass_even_when_locked_and_dirty(name: str) -> None:
    state = GuardInput(target=PurePath(name), exists=True, git=GitState.DIRTY, locks=(OWNED,))
    assert decide(state, force=False).verdict is Verdict.ALLOW


def test_exactly_the_six_kicad_design_suffixes_are_guarded() -> None:
    assert sorted(DESIGN_SUFFIXES) == [
        ".kicad_dru",
        ".kicad_mod",
        ".kicad_pcb",
        ".kicad_pro",
        ".kicad_sch",
        ".kicad_sym",
    ]
    assert all(is_design_file(PurePath(f"x{suffix}")) for suffix in DESIGN_SUFFIXES)


def test_a_projects_library_tables_are_guarded_project_files() -> None:
    # fp-lib-table and sym-lib-table have no suffix; KiCad keeps them beside the project it locks.
    for name in ("fp-lib-table", "sym-lib-table"):
        assert is_design_file(PurePath("p") / name)
        assert is_project_file(PurePath("p") / name)
    assert not is_design_file(PurePath("p") / "fp-lib-table.txt")
    assert not is_project_file(PurePath("p") / "x.kicad_mod")


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", '{"hostname": "lab"}', '{"hostname": 1, "username": "ann"}', chr(0xFF) + chr(0xFE)],
)
def test_a_lock_that_does_not_name_an_owner_parses_as_unknown(text: str) -> None:
    assert parse_lock(text) is None


def test_the_lock_kicad_10_writes_names_its_owner() -> None:
    assert parse_lock('{"hostname":"build-host","username":"alice"}') == LockOwner("build-host", "alice")


def test_a_change_summary_counts_bytes_and_lines_each_way() -> None:
    summary = change_summary(BOARD, before=b"a\nb\nb\n", after=b"a\nb\nc\nd\n")
    assert (summary.bytes_before, summary.bytes_after) == (6, 8)
    assert (summary.lines_added, summary.lines_removed) == (2, 1)
    assert not summary.created


def test_a_new_file_summary_counts_every_line_as_added() -> None:
    summary = change_summary(BOARD, before=None, after=b"x\ny\n")
    assert summary.created
    assert (summary.bytes_before, summary.lines_added, summary.lines_removed) == (0, 2, 0)


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("git", list(GitState))
@pytest.mark.parametrize("exists", [False, True])
def test_a_file_that_is_no_longer_what_was_read_is_refused_whatever_force_and_git_say(
    git: GitState, exists: bool, force: bool
) -> None:
    decision = decide(GuardInput(target=BOARD, exists=exists, git=git, changed=True), force=force)
    assert (decision.verdict, decision.allowed, decision.backup) == (Verdict.REFUSE_CHANGED, False, None)
    assert "since it was read" in decision.reason and "run the command again" in decision.reason


def test_a_lock_is_named_before_the_change_the_open_editor_made() -> None:
    state = GuardInput(target=BOARD, exists=True, git=GitState.DIRTY, locks=(OWNED,), changed=True)
    assert decide(state, force=True).verdict is Verdict.REFUSE_LOCKED


def test_generated_output_that_changed_since_it_was_read_is_refused_too() -> None:
    state = GuardInput(target=PurePath("board.net"), exists=True, git=GitState.CLEAN, locks=(OWNED,), changed=True)
    assert decide(state, force=False).verdict is Verdict.REFUSE_CHANGED
