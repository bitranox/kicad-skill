"""The package's one process runner: kicad-cli, git and the routing tools, run with an argument list and a timeout.

kicad-cli prints its messages in the user's KiCad language, so nothing reads them for meaning:
the exit code says whether a run worked, and the files it writes carry the results. git is asked
questions whose answer is its exit code or its machine-readable (``-z``) output; every ``GIT_*``
variable is removed from its environment, so a caller running inside a git hook or a linked
worktree cannot point it at another repository.

The router's build and run go through here too (:func:`find_tool`, :func:`run_tool`): uv and
cargo, which build KiCadRoutingTools from source, and the Python of the environment that build
made. A tool that is not installed is a :class:`ToolMissingError` naming the tool and how to
install it.

A caller may hand a run its own environment. On Windows, the variables a program needs to start
at all (:data:`WINDOWS_REQUIRED_VARIABLES`) are taken from this process when that environment
lacks them, so no caller can start a program that dies before its first line.
"""

from __future__ import annotations

import os
import shutil

# _run below is the package's only process start, for kicad-cli, git and the routing tools (bandit B404;
# the reason sits here because bandit reads every word after "nosec" as a test id).
import subprocess  # nosec B404
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "DEFAULT_TIMEOUT",
    "GIT_TIMEOUT",
    "KICAD_CLI_ENV",
    "WINDOWS_REQUIRED_VARIABLES",
    "CliResult",
    "EnvChange",
    "GitError",
    "KicadCliError",
    "ProcessError",
    "ToolError",
    "ToolMissingError",
    "child_environment",
    "find_git",
    "find_kicad_cli",
    "find_tool",
    "git_environment",
    "run_git",
    "run_kicad_cli",
    "run_tool",
]

#: The environment variable naming the kicad-cli executable to use instead of the one on PATH.
KICAD_CLI_ENV = "KICAD_CLI"

#: Seconds a kicad-cli run may take; a high-quality 3D render of a large board is the slowest.
DEFAULT_TIMEOUT = 600.0


#: Seconds a git query may take; it reads one file's state, so a hang means a stuck repository.
GIT_TIMEOUT = 60.0

#: Variables a Windows program cannot start without. The subprocess documentation asks for
#: SYSTEMROOT in an environment passed to a child; a Python 3.10 child on Windows exits 1 before
#: running any code without it ("_Py_HashRandomization_Init: failed to get random numbers").
#: 3.11 moved os.urandom from CryptGenRandom to BCryptGenRandom and starts without it, so only a
#: 3.10 child shows the fault.
WINDOWS_REQUIRED_VARIABLES = ("SYSTEMROOT",)


class ProcessError(RuntimeError):
    """A program is missing, could not start, or did not finish in time."""


class KicadCliError(ProcessError):
    """kicad-cli is missing, failed, or did not finish in time; the message carries its own output."""


class GitError(ProcessError):
    """git is missing, could not start, or did not finish in time."""


class ToolError(ProcessError):
    """A build or routing tool (uv, cargo, the router's Python) could not start or did not finish in time."""


class ToolMissingError(ToolError):
    """A tool the package needs is not installed; the message names it and how to install it.

    Attributes:
        tool: the program's name, such as ``cargo``.
        remedy: how to install it.
    """

    def __init__(self, tool: str, remedy: str) -> None:
        super().__init__(f"{tool} not found on PATH; {remedy}")
        self.tool = tool
        self.remedy = remedy


@dataclass(frozen=True)
class CliResult:
    """One finished kicad-cli run: the command, its exit code and its captured output."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        """True when kicad-cli exited 0."""
        return self.returncode == 0

    def checked(self) -> CliResult:
        """This result, after making sure kicad-cli succeeded.

        Raises:
            KicadCliError: kicad-cli exited non-zero; the message holds its output.
        """
        if not self.ok:
            output = (self.stderr or self.stdout).strip()
            raise KicadCliError(f"{' '.join(self.argv[1:])} exited {self.returncode}: {output}")
        return self


def find_kicad_cli(env: Mapping[str, str] = os.environ) -> str:
    """The kicad-cli to run: the file ``KICAD_CLI`` names, else ``kicad-cli`` on ``PATH``.

    Raises:
        KicadCliError: ``KICAD_CLI`` names no file, or no kicad-cli is on ``PATH``.
    """
    configured = env.get(KICAD_CLI_ENV, "")
    if configured:
        if not Path(configured).is_file():
            raise KicadCliError(f"{KICAD_CLI_ENV}={configured} names no file")
        return configured
    found = shutil.which("kicad-cli", path=env.get("PATH"))
    if found is None:
        raise KicadCliError(f"kicad-cli not found on PATH; install KiCad 10 or set {KICAD_CLI_ENV}")
    return found


@dataclass(frozen=True)
class EnvChange:
    """How a child's environment differs from this process's: names dropped, then ``values`` set.

    A child always starts from this process's environment, so it keeps what every program needs
    to start (on Windows :data:`WINDOWS_REQUIRED_VARIABLES`), and a caller states only what it
    changes. A variable named in ``drop``, or starting with one of ``drop_prefixes``, is left out;
    ``values`` are set over what is left.

    Raises:
        ValueError: ``drop`` or ``drop_prefixes`` would leave out one of :data:`WINDOWS_REQUIRED_VARIABLES`.

    Example:
        >>> EnvChange(drop_prefixes=("GIT_",)).keeps("GIT_DIR")
        False
    """

    values: Mapping[str, str] = field(default_factory=lambda: {})
    drop: frozenset[str] = frozenset()
    drop_prefixes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        names = frozenset(name.upper() for name in self.drop)
        prefixes = tuple(prefix.upper() for prefix in self.drop_prefixes)
        lost = [name for name in WINDOWS_REQUIRED_VARIABLES if name in names or name.startswith(prefixes)]
        if lost:
            raise ValueError(f"a child cannot start without {', '.join(lost)}; it may not be dropped")

    def keeps(self, name: str) -> bool:
        """Whether a variable called ``name`` is passed on (before ``values`` are set)."""
        return name not in self.drop and not name.startswith(self.drop_prefixes)


def child_environment(change: EnvChange | None, *, parent: Mapping[str, str] = os.environ) -> dict[str, str] | None:
    """The environment a child is started with: ``parent`` with ``change`` applied.

    Args:
        change: what differs from ``parent``; ``None`` means the child inherits ``parent`` whole.
        parent: the environment the child starts from, this process's.

    Returns:
        A new mapping, or ``None`` when ``change`` is ``None``.

    Example:
        >>> change = EnvChange(values={"PYO3_PYTHON": "py"}, drop=frozenset({"VIRTUAL_ENV"}))
        >>> child_environment(change, parent={"PATH": "/bin", "VIRTUAL_ENV": "/x/.venv"})
        {'PATH': '/bin', 'PYO3_PYTHON': 'py'}
    """
    if change is None:
        return None
    kept = {key: value for key, value in parent.items() if change.keeps(key)}
    return {**kept, **change.values}


def _run(
    argv: tuple[str, ...],
    *,
    timeout: float,
    error: type[ProcessError],
    env: EnvChange | None = None,
    cwd: Path | None = None,
) -> CliResult:
    try:
        # Trust boundary: argv[0] is kicad-cli, git or a tool found by find_kicad_cli, find_git or find_tool,
        # or the Python of the router environment this package built; every other element is built by this
        # package from paths and options its caller passed; no shell parses any of it.
        done = subprocess.run(  # noqa: S603  # nosec B603
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
            env=child_environment(env),
            cwd=cwd,
        )
    except subprocess.TimeoutExpired:
        raise error(f"{' '.join(argv[1:])} did not finish within {timeout:g} s") from None
    except OSError as exc:
        raise error(f"cannot start {argv[0]}: {exc}") from None
    return CliResult(argv=argv, returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)


def run_kicad_cli(args: Sequence[str], *, timeout: float = DEFAULT_TIMEOUT, cli: str | None = None) -> CliResult:
    """Run kicad-cli with ``args`` (``["pcb", "drc", ...]``) and return what it did, success or not.

    Args:
        args: the kicad-cli arguments, each one list element; no shell is involved.
        timeout: seconds before the run is stopped.
        cli: the kicad-cli executable; by default :func:`find_kicad_cli`.

    Returns:
        The finished run; call :meth:`CliResult.checked` to require success.

    Raises:
        KicadCliError: kicad-cli is not found, cannot be started, or runs past ``timeout``.
    """
    argv = (cli if cli is not None else find_kicad_cli(), *args)
    return _run(argv, timeout=timeout, error=KicadCliError)


def find_git(env: Mapping[str, str] = os.environ) -> str:
    """The ``git`` on ``PATH``.

    Raises:
        GitError: no git is on ``PATH``.
    """
    found = shutil.which("git", path=env.get("PATH"))
    if found is None:
        raise GitError("git not found on PATH")
    return found


def git_environment() -> EnvChange:
    """Every ``GIT_*`` variable dropped, so git finds the repository from the folder it is run in.

    Example:
        >>> child_environment(git_environment(), parent={"PATH": "/bin", "GIT_DIR": "/elsewhere/.git"})
        {'PATH': '/bin'}
    """
    return EnvChange(drop_prefixes=("GIT_",))


def run_git(args: Sequence[str], *, cwd: Path, timeout: float = GIT_TIMEOUT, git: str | None = None) -> CliResult:
    """Run ``git -C <cwd> <args>`` and return what it did; the exit code is the caller's to read.

    Args:
        args: git's arguments after ``-C <cwd>``, each one list element.
        cwd: the folder git runs in, which decides the repository.
        timeout: seconds before the run is stopped.
        git: the git executable; by default :func:`find_git`.

    Raises:
        GitError: git is not found, cannot be started, or runs past ``timeout``.
    """
    argv = (git if git is not None else find_git(), "-C", str(cwd), *args)
    return _run(argv, timeout=timeout, error=GitError, env=git_environment())


def find_tool(name: str, *, remedy: str, env: Mapping[str, str] = os.environ, extra_dirs: Sequence[Path] = ()) -> str:
    """The program ``name`` on ``PATH``, else in the first of ``extra_dirs`` that holds it.

    ``extra_dirs`` covers installers that put a tool where a non-login shell's ``PATH`` does not
    look, such as rustup's ``~/.cargo/bin``.

    Args:
        name: the program, such as ``cargo``.
        remedy: how to install it, for the refusal.
        env: the environment whose ``PATH`` is searched.
        extra_dirs: folders searched after ``PATH``, in order.

    Raises:
        ToolMissingError: the program is in none of those places.
    """
    found = shutil.which(name, path=env.get("PATH"))
    if found is None:
        found = next((hit for folder in extra_dirs if (hit := shutil.which(name, path=str(folder)))), None)
    if found is None:
        raise ToolMissingError(name, remedy)
    return found


def run_tool(argv: Sequence[str], *, cwd: Path, env: EnvChange | None, timeout: float = DEFAULT_TIMEOUT) -> CliResult:
    """Run a build or routing tool in ``cwd`` and return what it did; the exit code is the caller's to read.

    Args:
        argv: the program (from :func:`find_tool`, or the router environment's Python) and its arguments.
        cwd: the folder it runs in.
        env: how its environment differs from this process's (:class:`EnvChange`); ``None`` passes this
            process's environment on unchanged.
        timeout: seconds before the run is stopped.

    Raises:
        ToolError: the program cannot be started or runs past ``timeout``.
    """
    return _run(tuple(argv), timeout=timeout, error=ToolError, env=env, cwd=cwd)
