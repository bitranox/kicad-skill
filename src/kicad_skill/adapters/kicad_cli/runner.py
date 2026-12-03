"""The one place that runs kicad-cli: found, run with an argument list and a timeout, output captured.

kicad-cli prints its messages in the user's KiCad language, so nothing reads them for meaning:
the exit code says whether a run worked, and the files it writes carry the results.
"""

from __future__ import annotations

import os
import shutil

# run_kicad_cli below is the package's only process start (bandit B404; the reason sits here because
# bandit reads every word after "nosec" as a test id).
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = ["DEFAULT_TIMEOUT", "KICAD_CLI_ENV", "CliResult", "KicadCliError", "find_kicad_cli", "run_kicad_cli"]

#: The environment variable naming the kicad-cli executable to use instead of the one on PATH.
KICAD_CLI_ENV = "KICAD_CLI"

#: Seconds a kicad-cli run may take; a high-quality 3D render of a large board is the slowest.
DEFAULT_TIMEOUT = 600.0


class KicadCliError(RuntimeError):
    """kicad-cli is missing, failed, or did not finish in time; the message carries its own output."""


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
    try:
        # Trust boundary: argv[0] is the kicad-cli found above, every other element is built by this
        # package from paths and options its caller passed; no shell parses any of it.
        done = subprocess.run(  # noqa: S603  # nosec B603
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise KicadCliError(f"{' '.join(argv[1:])} did not finish within {timeout:g} s") from None
    except OSError as error:
        raise KicadCliError(f"cannot start {argv[0]}: {error}") from None
    return CliResult(argv=argv, returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)
