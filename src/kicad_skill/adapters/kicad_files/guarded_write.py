"""Write KiCad files only where the guard allows it: no open editor, no lost uncommitted work.

The facts the decision needs are read here: the KiCad lock files that cover the target and what
git knows about it. The decision itself is :func:`kicad_skill.domain.write_guard.decide`.

A write goes to a temporary file in the target's folder and replaces the target with
``os.replace``, so a reader (or KiCad) never sees half a file. When the guard asks for a backup,
``<file>.bak`` is written the same way first.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from kicad_skill.adapters.kicad_cli.runner import GitError, run_git
from kicad_skill.domain.write_guard import (
    ChangeSummary,
    Decision,
    GitState,
    GuardInput,
    Lock,
    Verdict,
    change_summary,
    decide,
    is_project_file,
    lock_name,
    parse_lock,
)

__all__ = [
    "PendingWrite",
    "WriteOutcome",
    "WriteRefusedError",
    "atomic_write",
    "begin_write",
    "check_write",
    "find_locks",
    "git_state",
    "guard_input",
    "guarded_write",
]


class WriteRefusedError(RuntimeError):
    """The guard refused a write; :attr:`decision` says why and how to clear it."""

    def __init__(self, decision: Decision) -> None:
        super().__init__(decision.reason)
        self.decision = decision


@dataclass(frozen=True)
class WriteOutcome:
    """A finished guarded write: what the guard decided and what changed."""

    decision: Decision
    summary: ChangeSummary


def _read_lock(path: Path) -> Lock | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None  # KiCad closed the file between listing and reading
    except OSError:
        return Lock(path=path)
    return Lock(path=path, owner=parse_lock(text))


def _project_folder(target: Path) -> Path | None:
    for folder in target.parents:
        if any(folder.glob("*.kicad_pro")):
            return folder
    return None


def _lock_candidates(target: Path) -> list[Path]:
    candidates = [target.parent / lock_name(target)]
    if is_project_file(target):
        project = _project_folder(target)
        if project is not None:
            candidates += sorted(project.glob("~*.kicad_pro.lck"))
    return candidates


def find_locks(target: Path) -> tuple[Lock, ...]:
    """The KiCad locks covering ``target``: its own, and for project files the project's lock.

    A project file's project is the nearest folder at or above it holding a ``.kicad_pro``;
    KiCad 10 locks only the root sheet and the project when it opens a schematic, so a sub-sheet
    is protected through the project's lock.
    """
    found = (_read_lock(path) for path in _lock_candidates(target) if path.is_file())
    return tuple(lock for lock in found if lock is not None)


def git_state(target: Path) -> GitState:
    """What git knows about ``target``; when git cannot tell, the answer that loses nothing.

    No git, or no repository around the target's folder, reads as :attr:`GitState.NOT_IN_REPO`
    (a backup is written). A status git cannot report reads as :attr:`GitState.DIRTY`, which
    refuses the write unless forced.
    """
    folder = target.parent
    if not folder.is_dir():
        return GitState.NOT_IN_REPO
    try:
        inside = run_git(["rev-parse", "--is-inside-work-tree"], cwd=folder)
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return GitState.NOT_IN_REPO
        tracked = run_git(["--literal-pathspecs", "ls-files", "--error-unmatch", "--", target.name], cwd=folder)
        if tracked.returncode != 0:
            return GitState.UNTRACKED
        status = run_git(
            ["--literal-pathspecs", "--no-optional-locks", "status", "--porcelain=v1", "-z", "--", target.name],
            cwd=folder,
        )
    except GitError:
        return GitState.NOT_IN_REPO
    return GitState.DIRTY if status.returncode != 0 or status.stdout else GitState.CLEAN


def guard_input(target: Path) -> GuardInput:
    """Everything the guard needs about ``target`` (resolved, symlinks followed), read from the disk and git."""
    real = target.resolve()
    return GuardInput(target=real, exists=real.is_file(), git=git_state(real), locks=find_locks(real))


def check_write(target: Path, *, force: bool = False) -> Decision:
    """The guard's decision for writing ``target`` now; nothing is written."""
    return decide(guard_input(target), force=force)


def _new_temporary(path: Path) -> tuple[int, Path]:
    """A new, empty temporary file beside ``path``, opened for writing, with the mode a new file gets there.

    ``tempfile.mkstemp`` creates its file 0600, private to its owner, and a new target would keep
    that. Created with 0666 instead, the umask and the folder's default ACL decide, exactly as for
    a file any other program creates in that folder.
    """
    while True:
        tmp = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
        try:
            return os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666), tmp
        except FileExistsError:
            continue


def atomic_write(path: Path, data: bytes) -> None:
    """Replace ``path`` by ``data`` through a temporary file in the same folder.

    An old file keeps its mode; a new one gets the mode any new file in its folder gets.
    """
    mode = path.stat().st_mode & 0o7777 if path.exists() else None
    handle, tmp = _new_temporary(path)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if mode is not None:
            tmp.chmod(mode)
        tmp.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


@dataclass(frozen=True)
class PendingWrite:
    """A write the guard allowed and whose backup is on disk; :meth:`finish` reports what changed.

    Used when another program (kicad-cli) writes the file itself.
    """

    decision: Decision
    target: Path
    before: bytes | None

    def finish(self) -> ChangeSummary:
        """What the write changed, read from the target as it is now."""
        after = self.target.read_bytes() if self.target.is_file() else b""
        return change_summary(self.target, before=self.before, after=after, backup=self.decision.backup)


def begin_write(target: Path, *, force: bool = False) -> PendingWrite:
    """Ask the guard about ``target``, write the backup it asks for, and remember the old bytes.

    Raises:
        WriteRefusedError: the guard refused; nothing was written.
    """
    decision = check_write(target, force=force)
    if not decision.allowed:
        raise WriteRefusedError(decision)
    real = Path(decision.target)
    before = real.read_bytes() if real.is_file() else None
    if decision.verdict is Verdict.ALLOW_WITH_BACKUP and before is not None and decision.backup is not None:
        atomic_write(Path(decision.backup), before)
    return PendingWrite(decision=decision, target=real, before=before)


def guarded_write(target: Path, data: bytes, *, force: bool = False) -> WriteOutcome:
    """Write ``data`` to ``target`` if the guard allows it, atomically, and report what changed.

    A missing folder is created: nothing in it can be lost or open in KiCad, so the guard has
    nothing to protect there.

    Args:
        target: the file to write.
        data: its new content.
        force: overwrite a tracked file with uncommitted changes (a ``.bak`` keeps them). A KiCad
            lock refuses the write whatever ``force`` says.

    Raises:
        WriteRefusedError: the guard refused; nothing was written.
    """
    pending = begin_write(target, force=force)
    pending.target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(pending.target, data)
    return WriteOutcome(decision=pending.decision, summary=pending.finish())
