"""Write KiCad design files safely: never under an open editor, never over uncommitted work.

:func:`guarded_write` asks the guard first. A KiCad lock beside the file (``~<name>.<ext>.lck``,
or the project's ``~<project>.kicad_pro.lck``) refuses the write whatever ``force`` says; a tracked
file with uncommitted changes is refused unless ``force`` is set; a file git cannot restore gets a
``<file>.bak`` first. Files that are not KiCad design files (Gerbers, BOMs, renders) are written
freely. Every write reports what changed.

Example::

    from pathlib import Path

    from kicad_skill.guard import WriteRefusedError, check_write, guarded_write

    print(check_write(Path("board.kicad_pcb")).reason)
    try:
        done = guarded_write(Path("board.kicad_pcb"), new_text.encode(), force=False)
        print(done.summary.lines_added, done.summary.lines_removed)
    except WriteRefusedError as refused:
        print(refused.decision.verdict.value, refused.decision.reason)
"""

from __future__ import annotations

from kicad_skill.adapters.kicad_files.guarded_write import (
    PendingWrite,
    WriteOutcome,
    WriteRefusedError,
    atomic_write,
    begin_write,
    check_write,
    find_locks,
    git_state,
    guard_input,
    guarded_write,
)
from kicad_skill.domain.write_guard import (
    DESIGN_SUFFIXES,
    LIBRARY_TABLES,
    PROJECT_SUFFIXES,
    ChangeSummary,
    Decision,
    GitState,
    GuardInput,
    Lock,
    LockOwner,
    Verdict,
    backup_path,
    change_summary,
    decide,
    is_design_file,
    is_project_file,
    lock_name,
    parse_lock,
)

__all__ = [
    "DESIGN_SUFFIXES",
    "LIBRARY_TABLES",
    "PROJECT_SUFFIXES",
    "ChangeSummary",
    "Decision",
    "GitState",
    "GuardInput",
    "Lock",
    "LockOwner",
    "PendingWrite",
    "Verdict",
    "WriteOutcome",
    "WriteRefusedError",
    "atomic_write",
    "backup_path",
    "begin_write",
    "change_summary",
    "check_write",
    "decide",
    "find_locks",
    "git_state",
    "guard_input",
    "guarded_write",
    "is_design_file",
    "is_project_file",
    "lock_name",
    "parse_lock",
]
