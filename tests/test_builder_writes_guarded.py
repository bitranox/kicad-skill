"""The builders' writes (``Sheet.write``, ``write_footprint``, ``write_fp_lib_table``) go through the write guard.

Each writer is run against a planted KiCad lock, a real git repository with uncommitted changes in
tmp_path, and a folder outside git; an unchanged file is left alone without asking the guard.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import SMALL, divider_netlist, needs_library
from test_schematic_sheet import draw_divider

from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.footprint import Footprint, write_footprint, write_fp_lib_table
from kicad_skill.guard import Verdict, WriteRefusedError
from kicad_skill.schematic import Sheet, SymbolLibrary

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git missing")

LOCK_JSON = '{"hostname":"lab","username":"ann"}'
OLD = "(old)\n"


@dataclass(frozen=True)
class Writer:
    """One builder write: the file it writes in ``folder``, how to write it, and the lock KiCad would hold."""

    target: Callable[[Path], Path]
    write: Callable[[Path, bool], Path]
    lock: Callable[[Path], Path]


def _sheet_write(folder: Path, force: bool) -> Path:
    sheet = Sheet(divider_netlist(), SymbolLibrary())
    draw_divider(sheet)
    return sheet.write(folder / "s.kicad_sch", force=force)


def _footprint_write(folder: Path, force: bool) -> Path:
    return write_footprint(Footprint.parse(SMALL), folder / "proj.pretty", force=force)


def _table_write(folder: Path, force: bool) -> Path:
    return write_fp_lib_table({"proj": "${KIPRJMOD}/proj.pretty"}, folder / "fp-lib-table", force=force)


def _project_lock(folder: Path) -> Path:
    (folder / "p.kicad_pro").write_text("{}\n", encoding="utf-8")
    return folder / "~p.kicad_pro.lck"


WRITERS = [
    pytest.param(
        Writer(lambda f: f / "s.kicad_sch", _sheet_write, lambda f: f / "~s.kicad_sch.lck"),
        id="Sheet.write",
        marks=needs_library,
    ),
    pytest.param(
        Writer(
            lambda f: f / "proj.pretty" / "Small_TabDown.kicad_mod",
            _footprint_write,
            lambda f: f / "proj.pretty" / "~Small_TabDown.kicad_mod.lck",
        ),
        id="write_footprint",
    ),
    pytest.param(Writer(lambda f: f / "fp-lib-table", _table_write, _project_lock), id="write_fp_lib_table"),
]


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    done = run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo)
    assert done.returncode == 0, done.stderr


def _plant(path: Path, text: str = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("writer", WRITERS)
def test_a_file_open_in_kicad_is_refused_even_with_force(writer: Writer, tmp_path: Path) -> None:
    target = _plant(writer.target(tmp_path))
    _plant(writer.lock(tmp_path), LOCK_JSON)
    with pytest.raises(WriteRefusedError) as refused:
        writer.write(tmp_path, True)
    assert refused.value.decision.verdict is Verdict.REFUSE_LOCKED
    assert target.read_text(encoding="utf-8") == OLD


@pytest.mark.parametrize("writer", WRITERS)
def test_uncommitted_changes_need_force_and_then_keep_a_backup(writer: Writer, tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    target = _plant(writer.target(tmp_path), "(committed)\n")
    _git(tmp_path, "add", "--", str(target.relative_to(tmp_path)))
    _git(tmp_path, "commit", "-q", "-m", "init")
    target.write_text(OLD, encoding="utf-8")
    with pytest.raises(WriteRefusedError) as refused:
        writer.write(tmp_path, False)
    assert refused.value.decision.verdict is Verdict.REFUSE_DIRTY
    assert target.read_text(encoding="utf-8") == OLD
    writer.write(tmp_path, True)
    assert target.read_text(encoding="utf-8") != OLD
    assert target.with_name(target.name + ".bak").read_text(encoding="utf-8") == OLD


@pytest.mark.parametrize("writer", WRITERS)
def test_outside_git_an_overwritten_file_is_kept_as_a_backup(writer: Writer, tmp_path: Path) -> None:
    target = _plant(writer.target(tmp_path))
    assert writer.write(tmp_path, False) == target
    assert target.read_text(encoding="utf-8") != OLD
    assert target.with_name(target.name + ".bak").read_text(encoding="utf-8") == OLD


@pytest.mark.parametrize("writer", WRITERS)
def test_an_unchanged_file_is_left_alone_without_asking_the_guard(writer: Writer, tmp_path: Path) -> None:
    target = writer.write(tmp_path, False)
    os.utime(target, ns=(1_000_000_000, 1_000_000_000))
    _plant(writer.lock(tmp_path), LOCK_JSON)
    assert writer.write(tmp_path, False) == target
    assert target.stat().st_mtime_ns == 1_000_000_000
    assert not target.with_name(target.name + ".bak").exists()
