"""Whether a file may be overwritten, decided from what is known about it; no file or process is touched.

The rules, in order:

1. A file that is not a KiCad design file (a Gerber, a BOM, a render) is generated output and is
   always written.
2. A KiCad lock beside the file refuses the write, ``force`` or not. KiCad writes
   ``~<name>.<ext>.lck`` beside every file it opens and a ``~<project>.kicad_pro.lck`` for the
   project; a running editor would overwrite the write on its next save, and a killed one leaves
   the lock behind, so the refusal names the owner and how to clear a stale lock instead.
3. A file that is no longer what the caller read (``changed``) refuses the write, ``force`` or not, generated output
   too: what would be written was made from the old content and holds nothing of the edit. ``force`` accepts the loss
   of changes the caller was asked about, not of one nobody has seen.
4. A file that does not exist yet has nothing to lose and is written.
5. A tracked file with uncommitted changes is refused unless ``force`` is set; with ``force`` a
   ``<file>.bak`` keeps the uncommitted text.
6. A file git cannot restore (outside a repository, or untracked) gets a ``<file>.bak`` first.
7. A tracked, unchanged file is written; git holds the previous text.

Example:
    >>> from pathlib import PurePath
    >>> state = GuardInput(target=PurePath("b.kicad_pcb"), exists=True, git=GitState.DIRTY)
    >>> decide(state, force=False).verdict
    <Verdict.REFUSE_DIRTY: 'refuse_dirty'>
    >>> decide(state, force=True).backup.name
    'b.kicad_pcb.bak'
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import PurePath

__all__ = [
    "AUTOSAVE_PREFIX",
    "CHANGE_LISTS",
    "DESIGN_SUFFIXES",
    "LIBRARY_TABLES",
    "PROJECT_SUFFIXES",
    "ChangeSummary",
    "Decision",
    "GitState",
    "GuardInput",
    "Lock",
    "LockOwner",
    "Verdict",
    "backup_path",
    "change_summary",
    "decide",
    "is_design_file",
    "is_design_sheet",
    "is_project_file",
    "lock_name",
    "parse_lock",
    "refuse_busy",
]

#: KiCad's own design files; everything else a command writes is generated output.
DESIGN_SUFFIXES = frozenset({".kicad_sch", ".kicad_pcb", ".kicad_pro", ".kicad_mod", ".kicad_sym", ".kicad_dru"})

#: Design files that belong to a project, so the project's own lock covers them too. KiCad 10 locks
#: only the root sheet and the project when it opens a schematic, never a sub-sheet (measured).
PROJECT_SUFFIXES = frozenset({".kicad_sch", ".kicad_pcb", ".kicad_pro", ".kicad_dru"})

#: A project's library tables: design files without a suffix, read and written with the project,
#: so the project's lock covers them too.
LIBRARY_TABLES = frozenset({"fp-lib-table", "sym-lib-table"})

#: The change list a design's write applies to a generator's sheets (``sheet_changes.SHEET_CHANGES``): a person's
#: record of moves, protected as a design file is, though KiCad never opens it.
CHANGE_LISTS = frozenset({"sheet-changes.json"})


class GitState(str, Enum):
    """What git knows about the target file."""

    NOT_IN_REPO = "not_in_repo"
    UNTRACKED = "untracked"
    CLEAN = "clean"
    DIRTY = "dirty"


class Verdict(str, Enum):
    """What the guard decided."""

    ALLOW = "allow"
    ALLOW_WITH_BACKUP = "allow_with_backup"
    REFUSE_LOCKED = "refuse_locked"
    REFUSE_BUSY = "refuse_busy"
    REFUSE_CHANGED = "refuse_changed"
    REFUSE_DIRTY = "refuse_dirty"


@dataclass(frozen=True)
class LockOwner:
    """Who holds a KiCad lock, as the lock file says."""

    hostname: str
    username: str


@dataclass(frozen=True)
class Lock:
    """One KiCad lock file found beside the target; ``owner`` is ``None`` when it cannot be read."""

    path: PurePath
    owner: LockOwner | None = None


@dataclass(frozen=True)
class GuardInput:
    """Everything the decision needs about one target file.

    Attributes:
        target: the file to be written.
        exists: whether it exists now.
        git: what git knows about it.
        locks: the KiCad lock files that cover it.
        changed: it is not what the caller read before it made what it wants to write.
    """

    target: PurePath
    exists: bool
    git: GitState
    locks: tuple[Lock, ...] = ()
    changed: bool = False


@dataclass(frozen=True)
class Decision:
    """The guard's answer for one target.

    Attributes:
        verdict: allow, allow after a backup, or refuse and why.
        target: the file it is about.
        reason: one sentence for people, naming the remedy when the write is refused.
        backup: where the backup goes, for :attr:`Verdict.ALLOW_WITH_BACKUP`.
        locks: the locks that refused the write.
    """

    verdict: Verdict
    target: PurePath
    reason: str
    backup: PurePath | None = None
    locks: tuple[Lock, ...] = ()

    @property
    def allowed(self) -> bool:
        """True when the file may be written."""
        return self.verdict in (Verdict.ALLOW, Verdict.ALLOW_WITH_BACKUP)


@dataclass(frozen=True)
class ChangeSummary:
    """What one write changed.

    Attributes:
        path: the file written.
        bytes_before: its size before, 0 when it did not exist.
        bytes_after: its size after.
        lines_added: lines in the new text that the old one lacks (counted as a multiset, moves ignored).
        lines_removed: lines in the old text that the new one lacks.
        created: the file did not exist before.
        backup: the backup written first, if any.
    """

    path: PurePath
    bytes_before: int
    bytes_after: int
    lines_added: int
    lines_removed: int
    created: bool
    backup: PurePath | None = None


def is_design_file(path: PurePath) -> bool:
    """True for the files the guard protects: the design suffixes, the library tables and the change list.

    Example:
        >>> from pathlib import PurePath
        >>> is_design_file(PurePath("a.kicad_pcb")), is_design_file(PurePath("fp-lib-table"))
        (True, True)
        >>> is_design_file(PurePath("sheet-changes.json")), is_design_file(PurePath("a-F_Cu.gtl"))
        (True, False)
    """
    return path.suffix in DESIGN_SUFFIXES or path.name in LIBRARY_TABLES or path.name in CHANGE_LISTS


def is_project_file(path: PurePath) -> bool:
    """True for design files of a project, which the project's own lock covers too.

    Example:
        >>> from pathlib import PurePath
        >>> is_project_file(PurePath("a.kicad_sch")), is_project_file(PurePath("a.kicad_mod"))
        (True, False)
    """
    return path.suffix in PROJECT_SUFFIXES or path.name in LIBRARY_TABLES


#: The prefix KiCad gives the autosave copy of a file it has open, written beside it: ``_autosave-top.kicad_sch``.
#: Read from KiCad 10.0.8's own binaries (libkicommon: the file-name prefix ``_autosave-``, and ``_autosave-*``,
#: ``*-backups/`` and ``.history/`` in the exclusions of its local history), not from a run of the editor.
AUTOSAVE_PREFIX = "_autosave-"


def is_design_sheet(name: str) -> bool:
    """True for a design's sheet file: a ``.kicad_sch`` that is not KiCad's autosave copy of one.

    KiCad's other side files beside a design are no ``.kicad_sch``: its locks end in ``.lck``, its backups and
    history are folders.

    Example:
        >>> is_design_sheet("top.kicad_sch"), is_design_sheet("_autosave-top.kicad_sch"), is_design_sheet("top.net")
        (True, False, False)
    """
    return name.endswith(".kicad_sch") and not name.startswith(AUTOSAVE_PREFIX)


def lock_name(path: PurePath) -> str:
    """The name of the lock KiCad writes beside ``path`` while it has the file open.

    Example:
        >>> from pathlib import PurePath
        >>> lock_name(PurePath("/p/board.kicad_pcb"))
        '~board.kicad_pcb.lck'
    """
    return f"~{path.name}.lck"


def backup_path(path: PurePath) -> PurePath:
    """Where the backup of ``path`` goes: ``<name>.bak`` beside it.

    Example:
        >>> from pathlib import PurePath
        >>> backup_path(PurePath("board.kicad_pcb")).name
        'board.kicad_pcb.bak'
    """
    return path.with_name(f"{path.name}.bak")


def parse_lock(text: str) -> LockOwner | None:
    """The owner a KiCad lock file names (``{"hostname": ..., "username": ...}``), or ``None``.

    Example:
        >>> parse_lock('{"hostname":"lab","username":"ann"}')
        LockOwner(hostname='lab', username='ann')
        >>> parse_lock("garbage") is None
        True
    """
    try:
        data: object = json.loads(text)
    except ValueError:
        return None
    match data:
        case {"hostname": str(hostname), "username": str(username)}:
            return LockOwner(hostname=hostname, username=username)
        case _:
            return None


def _lock_text(lock: Lock) -> str:
    if lock.owner is None:
        return f"{lock.path} (unreadable: check whether KiCad has the file open, then delete it)"
    owner = lock.owner
    return (
        f"{lock.path} held by {owner.username} on {owner.hostname} "
        f"(close KiCad there; if KiCad no longer runs, delete the lock file)"
    )


def _refuse_locked(state: GuardInput) -> Decision:
    reason = f"{state.target.name} is open in KiCad: " + "; ".join(_lock_text(lock) for lock in state.locks)
    return Decision(verdict=Verdict.REFUSE_LOCKED, target=state.target, reason=reason, locks=state.locks)


def _refuse_changed(state: GuardInput) -> Decision:
    how = "was changed" if state.exists else "was removed"
    reason = f"{state.target.name} {how} since it was read; nothing was written, run the command again on it as it is"
    return Decision(verdict=Verdict.REFUSE_CHANGED, target=state.target, reason=reason)


def refuse_busy(target: PurePath, why: str) -> Decision:
    """The refusal of a write of ``target`` that could not get its turn among kicad-skill's own writers.

    Not one of :func:`decide`'s rules: nothing about the file is known to stand against the write.

    Example:
        >>> from pathlib import PurePath
        >>> refuse_busy(PurePath("b.kicad_pcb"), "it is held").reason
        'b.kicad_pcb: it is held; nothing was written, run the command again'
    """
    reason = f"{target.name}: {why}; nothing was written, run the command again"
    return Decision(verdict=Verdict.REFUSE_BUSY, target=target, reason=reason)


def _with_backup(state: GuardInput, why: str) -> Decision:
    return Decision(
        verdict=Verdict.ALLOW_WITH_BACKUP,
        target=state.target,
        reason=f"{why}; the old text is kept in {backup_path(state.target).name}",
        backup=backup_path(state.target),
    )


def decide(state: GuardInput, *, force: bool) -> Decision:
    """The guard's decision for ``state``; ``force`` overrides only the uncommitted-changes refusal.

    Example:
        >>> from pathlib import PurePath
        >>> lock = Lock(PurePath("~b.kicad_pcb.lck"), LockOwner("lab", "ann"))
        >>> state = GuardInput(target=PurePath("b.kicad_pcb"), exists=True, git=GitState.CLEAN, locks=(lock,))
        >>> decide(state, force=True).verdict
        <Verdict.REFUSE_LOCKED: 'refuse_locked'>
    """
    target = state.target
    design = is_design_file(target)
    if design and state.locks:
        return _refuse_locked(state)
    if state.changed:
        return _refuse_changed(state)
    if not design:
        return Decision(verdict=Verdict.ALLOW, target=target, reason="generated output, overwritten freely")
    if not state.exists:
        return Decision(verdict=Verdict.ALLOW, target=target, reason="new file, nothing to lose")
    return _decide_by_git(state, force=force)


def _decide_by_git(state: GuardInput, *, force: bool) -> Decision:
    target = state.target
    if state.git is GitState.DIRTY and not force:
        reason = f"{target.name} has uncommitted changes; commit them, or pass force to overwrite (a .bak is kept)"
        return Decision(verdict=Verdict.REFUSE_DIRTY, target=target, reason=reason)
    if state.git is GitState.DIRTY:
        return _with_backup(state, "uncommitted changes overwritten on force")
    if state.git is GitState.CLEAN:
        return Decision(verdict=Verdict.ALLOW, target=target, reason="tracked and committed; git holds the old text")
    return _with_backup(state, "git cannot restore this file")


def _line_counts(data: bytes) -> Counter[bytes]:
    return Counter(data.splitlines())


def change_summary(
    path: PurePath, *, before: bytes | None, after: bytes, backup: PurePath | None = None
) -> ChangeSummary:
    """What replacing ``before`` (``None``: no file) by ``after`` at ``path`` changes.

    Lines are compared as multisets, which is linear in the file size; a moved line counts as
    neither added nor removed.

    Example:
        >>> from pathlib import PurePath
        >>> s = change_summary(PurePath("a.kicad_sch"), before=b"a\\nb\\n", after=b"a\\nc\\nd\\n")
        >>> s.lines_added, s.lines_removed, s.bytes_before, s.bytes_after
        (2, 1, 4, 6)
    """
    old = _line_counts(before or b"")
    new = _line_counts(after)
    return ChangeSummary(
        path=path,
        bytes_before=len(before or b""),
        bytes_after=len(after),
        lines_added=(new - old).total(),
        lines_removed=(old - new).total(),
        created=before is None,
        backup=backup,
    )
