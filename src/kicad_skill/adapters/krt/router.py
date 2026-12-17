"""Run KiCadRoutingTools' ``route.py`` on a copy of a board and hand back the routed board's bytes.

The board, its ``.kicad_pro`` (KRT reads the Default net class from it) and its ``.kicad_dru`` are
copied into a temporary folder; every run of a request edits that copy in place
(``--overwrite``), one after the other, so a re-route's undo and route see each other's result.
The real board is never touched here: the caller writes the result through the write guard,
and a run that fails leaves no result at all.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_cli.runner import EnvChange, run_tool

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.adapters.krt.provision import KrtInstallation

__all__ = [
    "LOG_LINES",
    "PROJECT_SUFFIXES",
    "ROUTE_TIMEOUT",
    "KrtRun",
    "RoutedBoard",
    "krt_environment",
    "route_copy",
    "run_on_copy",
    "stage_copy",
]

#: The files of a board's project KRT reads beside the board.
PROJECT_SUFFIXES = (".kicad_pcb", ".kicad_pro", ".kicad_dru")

#: Seconds one ``route.py`` run may take; routing a whole dense board is the slowest.
ROUTE_TIMEOUT = 1800.0

#: How many of KRT's last output lines a run keeps, for people to read.
LOG_LINES = 60

#: Variables that would make the router's Python load another environment's packages.
_FOREIGN_PYTHON = ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")

#: KRT's switch for its reconciliation's self-granted rip authority (its #103 escalation, also used by the
#: finer-grid rung): on, a net left boxed in by pre-existing copper gets the blocking nets ripped, and the
#: cleanup passes that follow reshape their copper. A request rips only what ``--rip-existing`` names, so it is off.
_NO_SELF_GRANTED_RIP = {"KICAD_RECONCILE_RIP_ESCALATION": "0"}


@dataclass(frozen=True)
class KrtRun:
    """One finished ``route.py`` run: its arguments after the board, exit code and last output lines."""

    args: tuple[str, ...]
    returncode: int
    log: str


@dataclass(frozen=True)
class RoutedBoard:
    """The runs of one request and the board they produced; ``board`` is ``None`` when a run failed."""

    runs: tuple[KrtRun, ...]
    board: bytes | None
    seconds: float

    @property
    def ok(self) -> bool:
        """True when every run exited 0 and the board was produced."""
        return self.board is not None


def krt_environment() -> EnvChange:
    """The variables that would point the router's Python at another environment, dropped; self-granted rips off.

    Example:
        >>> [krt_environment().keeps(name) for name in ("PATH", "VIRTUAL_ENV", "PYTHONPATH")]
        [True, False, False]
        >>> krt_environment().values["KICAD_RECONCILE_RIP_ESCALATION"]
        '0'
    """
    return EnvChange(values=_NO_SELF_GRANTED_RIP, drop=frozenset(_FOREIGN_PYTHON))


def stage_copy(board: Path, folder: Path) -> Path:
    """Copy ``board`` and its project files into ``folder``; returns the copy of the board."""
    return _stage(board, folder)


def run_on_copy(
    installation: KrtInstallation, copy: Path, args: Sequence[str], *, timeout: float = ROUTE_TIMEOUT
) -> KrtRun:
    """One ``route.py`` run that edits ``copy`` in place (a staged copy, never the user's board).

    A run that fails leaves ``copy`` as it was before that run.

    Raises:
        ToolError: the router's Python cannot start or the run passes ``timeout``.
    """
    return _run(installation, copy, args, timeout=timeout)


def _stage(board: Path, folder: Path) -> Path:
    for suffix in PROJECT_SUFFIXES:
        source = board.with_suffix(suffix)
        if source.is_file():
            shutil.copyfile(source, folder / source.name)
    return folder / board.name


def _run(installation: KrtInstallation, copy: Path, args: Sequence[str], *, timeout: float) -> KrtRun:
    argv = [str(installation.python), str(installation.route_script), str(copy), "--overwrite", *args]
    before = copy.read_bytes()
    done = run_tool(argv, cwd=copy.parent, env=krt_environment(), timeout=timeout)
    if done.returncode != 0:
        # route.py writes the board in place, so one that dies inside the write (a full disk) leaves half a file
        copy.write_bytes(before)
    log = "\n".join((done.stdout + done.stderr).strip().splitlines()[-LOG_LINES:])
    return KrtRun(args=tuple(args), returncode=done.returncode, log=log)


def route_copy(
    installation: KrtInstallation,
    board: Path,
    runs: Sequence[Sequence[str]],
    *,
    timeout: float = ROUTE_TIMEOUT,
) -> RoutedBoard:
    """Run ``route.py`` with each of ``runs`` on a copy of ``board``, in order, stopping at the first failure.

    Args:
        installation: the router build to run.
        board: the ``.kicad_pcb``; its ``.kicad_pro`` and ``.kicad_dru`` are copied along.
        runs: the argument lists after ``<board> --overwrite``, from
            :func:`kicad_skill.domain.routing.rules.krt_runs`.
        timeout: seconds each run may take.

    Raises:
        ToolError: the router's Python cannot start or a run passes ``timeout``.
    """
    started = time.monotonic()
    done: list[KrtRun] = []
    with tempfile.TemporaryDirectory(prefix="kicad_skill_route_") as tmp:
        copy = _stage(board, Path(tmp))
        for args in runs:
            done.append(_run(installation, copy, args, timeout=timeout))
            if done[-1].returncode != 0:
                return RoutedBoard(runs=tuple(done), board=None, seconds=round(time.monotonic() - started, 2))
        return RoutedBoard(runs=tuple(done), board=copy.read_bytes(), seconds=round(time.monotonic() - started, 2))
