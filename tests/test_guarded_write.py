"""Guarded writes on real files: planted KiCad locks, and real git repositories in tmp_path.

git is run through the package's own runner, the same one the guard uses, so these tests start
no process of their own.
"""

from __future__ import annotations

import shutil
import sys
from typing import TYPE_CHECKING

import pytest

from kicad_skill.adapters.kicad_cli.runner import child_environment, git_environment, run_git
from kicad_skill.guard import (
    GitState,
    Verdict,
    WriteRefusedError,
    check_write,
    find_locks,
    git_state,
    guarded_write,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git missing")

LOCK_JSON = '{"hostname":"lab","username":"ann"}'
OLD = b"(kicad_pcb\n\t(version 20260206)\n)\n"
NEW = b"(kicad_pcb\n\t(version 20260206)\n\t(generator x)\n)\n"


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    done = run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo)
    assert done.returncode == 0, done.stderr


def _repo_with(tmp_path: Path, name: str, data: bytes) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    target = repo / name
    target.write_bytes(data)
    _git(repo, "add", "--", name)
    _git(repo, "commit", "-q", "-m", "init")
    return target


def test_a_tracked_clean_file_is_written_without_backup(tmp_path: Path) -> None:
    target = _repo_with(tmp_path, "board.kicad_pcb", OLD)
    assert git_state(target) is GitState.CLEAN
    done = guarded_write(target, NEW)
    assert target.read_bytes() == NEW
    assert done.decision.verdict is Verdict.ALLOW
    assert not (target.parent / "board.kicad_pcb.bak").exists()
    assert (done.summary.lines_added, done.summary.lines_removed) == (1, 0)
    assert (done.summary.bytes_before, done.summary.bytes_after) == (len(OLD), len(NEW))


def test_a_dirty_file_is_refused_and_left_untouched(tmp_path: Path) -> None:
    target = _repo_with(tmp_path, "board.kicad_pcb", OLD)
    target.write_bytes(b"edited by hand\n")
    assert git_state(target) is GitState.DIRTY
    with pytest.raises(WriteRefusedError) as refused:
        guarded_write(target, NEW)
    assert refused.value.decision.verdict is Verdict.REFUSE_DIRTY
    assert target.read_bytes() == b"edited by hand\n"


def test_force_overwrites_a_dirty_file_and_keeps_the_uncommitted_text(tmp_path: Path) -> None:
    target = _repo_with(tmp_path, "board.kicad_pcb", OLD)
    target.write_bytes(b"edited by hand\n")
    done = guarded_write(target, NEW, force=True)
    assert target.read_bytes() == NEW
    assert (target.parent / "board.kicad_pcb.bak").read_bytes() == b"edited by hand\n"
    assert done.summary.backup == target.parent / "board.kicad_pcb.bak"


def test_a_staged_but_uncommitted_change_counts_as_dirty(tmp_path: Path) -> None:
    target = _repo_with(tmp_path, "board.kicad_pcb", OLD)
    target.write_bytes(b"staged\n")
    _git(target.parent, "add", "--", target.name)
    assert git_state(target) is GitState.DIRTY


def test_an_untracked_file_in_a_repository_gets_a_backup(tmp_path: Path) -> None:
    repo = _repo_with(tmp_path, "other.txt", b"x\n").parent
    target = repo / "board.kicad_sch"
    target.write_bytes(OLD)
    assert git_state(target) is GitState.UNTRACKED
    guarded_write(target, NEW)
    assert (repo / "board.kicad_sch.bak").read_bytes() == OLD
    assert target.read_bytes() == NEW


def test_outside_git_a_backup_is_written_first(tmp_path: Path) -> None:
    target = tmp_path / "board.kicad_pcb"
    target.write_bytes(OLD)
    assert git_state(target) is GitState.NOT_IN_REPO
    done = guarded_write(target, NEW)
    assert done.decision.verdict is Verdict.ALLOW_WITH_BACKUP
    assert (tmp_path / "board.kicad_pcb.bak").read_bytes() == OLD


def test_a_name_git_would_read_as_a_pattern_is_matched_literally(tmp_path: Path) -> None:
    target = _repo_with(tmp_path, "b[1].kicad_pcb", OLD)
    (target.parent / "b1.kicad_pcb").write_bytes(b"untracked neighbour\n")
    assert git_state(target) is GitState.CLEAN
    target.write_bytes(b"edited\n")
    assert git_state(target) is GitState.DIRTY


def test_git_variables_of_the_caller_are_not_passed_on() -> None:
    parent = {"GIT_DIR": "/x", "GIT_WORK_TREE": "/y", "HOME": "/h"}
    assert child_environment(git_environment(), parent=parent) == {"HOME": "/h"}


def test_a_planted_lock_refuses_even_with_force_and_names_its_owner(tmp_path: Path) -> None:
    target = tmp_path / "board.kicad_pcb"
    target.write_bytes(OLD)
    (tmp_path / "~board.kicad_pcb.lck").write_text(LOCK_JSON, encoding="utf-8")
    with pytest.raises(WriteRefusedError) as refused:
        guarded_write(target, NEW, force=True)
    assert refused.value.decision.verdict is Verdict.REFUSE_LOCKED
    assert "ann on lab" in str(refused.value)
    assert target.read_bytes() == OLD
    assert not (tmp_path / "board.kicad_pcb.bak").exists()


def test_the_project_lock_protects_a_sub_sheet_in_a_sub_folder(tmp_path: Path) -> None:
    (tmp_path / "board.kicad_pro").write_text("{}", encoding="utf-8")
    (tmp_path / "~board.kicad_pro.lck").write_text(LOCK_JSON, encoding="utf-8")
    sheet = tmp_path / "sheets" / "power.kicad_sch"
    sheet.parent.mkdir()
    sheet.write_bytes(OLD)
    assert [lock.path.name for lock in find_locks(sheet)] == ["~board.kicad_pro.lck"]
    assert check_write(sheet).verdict is Verdict.REFUSE_LOCKED


def test_a_library_file_is_not_covered_by_the_project_lock(tmp_path: Path) -> None:
    (tmp_path / "board.kicad_pro").write_text("{}", encoding="utf-8")
    (tmp_path / "~board.kicad_pro.lck").write_text(LOCK_JSON, encoding="utf-8")
    footprint = tmp_path / "lib.pretty" / "part.kicad_mod"
    footprint.parent.mkdir()
    footprint.write_bytes(OLD)
    assert find_locks(footprint) == ()


def test_an_unreadable_lock_refuses(tmp_path: Path) -> None:
    target = tmp_path / "board.kicad_pcb"
    target.write_bytes(OLD)
    (tmp_path / "~board.kicad_pcb.lck").write_bytes(b"\x00not json")
    decision = check_write(target)
    assert decision.verdict is Verdict.REFUSE_LOCKED
    assert decision.locks[0].owner is None


def test_generated_output_is_written_beside_a_lock_and_without_backup(tmp_path: Path) -> None:
    (tmp_path / "~board.kicad_pro.lck").write_text(LOCK_JSON, encoding="utf-8")
    out = tmp_path / "board_bom.csv"
    out.write_bytes(b"old\n")
    done = guarded_write(out, b"new\n")
    assert done.decision.verdict is Verdict.ALLOW
    assert out.read_bytes() == b"new\n"
    assert not (tmp_path / "board_bom.csv.bak").exists()


def test_a_write_leaves_no_temporary_file(tmp_path: Path) -> None:
    target = tmp_path / "board.kicad_pcb"
    target.write_bytes(OLD)
    guarded_write(target, NEW)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["board.kicad_pcb", "board.kicad_pcb.bak"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps no POSIX permission bits beyond read-only")
def test_a_write_keeps_the_files_mode(tmp_path: Path) -> None:
    target = tmp_path / "board.kicad_pcb"
    target.write_bytes(OLD)
    target.chmod(0o640)
    guarded_write(target, NEW)
    assert target.stat().st_mode & 0o777 == 0o640


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps no POSIX permission bits beyond read-only")
def test_a_new_file_gets_the_mode_any_new_file_in_its_folder_gets(tmp_path: Path) -> None:
    # Not the private 0600 of a temporary file: a sheet written into a shared tree must stay
    # readable for the others who open it, as a file their own editor creates would be.
    plain = tmp_path / "plain.txt"
    plain.write_bytes(OLD)
    target = tmp_path / "sheet.kicad_sch"
    guarded_write(target, NEW)
    assert target.stat().st_mode & 0o7777 == plain.stat().st_mode & 0o7777


def test_a_write_into_a_missing_folder_creates_the_folder(tmp_path: Path) -> None:
    # Nothing in a folder that does not exist can be lost or open in KiCad, so the guard has
    # nothing to protect there; the documented examples write into a fresh sheets/ folder.
    target = tmp_path / "sheets" / "power" / "power.kicad_sch"
    guarded_write(target, NEW)
    assert target.read_bytes() == NEW


def test_a_symlinked_target_writes_the_real_file_and_keeps_the_link(tmp_path: Path) -> None:
    real = tmp_path / "real.kicad_pcb"
    real.write_bytes(OLD)
    link = tmp_path / "link.kicad_pcb"
    link.symlink_to(real)
    guarded_write(link, NEW)
    assert link.is_symlink()
    assert real.read_bytes() == NEW
