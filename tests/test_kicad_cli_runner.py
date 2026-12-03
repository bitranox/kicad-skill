"""The runner finds kicad-cli, reports its failures with its own output, and stops a hung run.

A Python interpreter stands in for kicad-cli where only the runner's mechanics are under test:
exit codes, captured output and the timeout do not depend on which program runs.
"""

from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING

import pytest

from kicad_skill.check import CliResult, KicadCliError, find_kicad_cli, run_kicad_cli

if TYPE_CHECKING:
    from pathlib import Path


def test_the_kicad_cli_variable_wins_over_path(tmp_path: Path) -> None:
    fake = tmp_path / "kicad-cli-10"
    fake.write_text("", encoding="utf-8")
    assert find_kicad_cli({"KICAD_CLI": str(fake), "PATH": ""}) == str(fake)


def test_a_variable_naming_no_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(KicadCliError, match="names no file"):
        find_kicad_cli({"KICAD_CLI": str(tmp_path / "missing")})


def test_no_kicad_cli_on_path_is_refused_with_the_remedy(tmp_path: Path) -> None:
    with pytest.raises(KicadCliError, match="set KICAD_CLI"):
        find_kicad_cli({"PATH": str(tmp_path)})


def test_output_is_captured_and_a_success_passes_the_check() -> None:
    done = run_kicad_cli(["-c", "print('Gerber geschrieben')"], cli=sys.executable).checked()
    assert done.ok
    assert done.stdout.strip() == "Gerber geschrieben"
    assert done.argv[1:] == ("-c", "print('Gerber geschrieben')")


def test_a_failure_carries_the_exit_code_and_the_tools_own_message() -> None:
    script = "import sys; sys.stderr.write('Konnte Datei nicht lesen'); sys.exit(3)"
    done = run_kicad_cli(["-c", script], cli=sys.executable)
    assert done.returncode == 3
    with pytest.raises(KicadCliError, match="exited 3: Konnte Datei nicht lesen"):
        done.checked()


def test_without_stderr_the_failure_shows_stdout() -> None:
    result = CliResult(argv=("kicad-cli", "pcb", "drc"), returncode=2, stdout="only here\n", stderr="")
    with pytest.raises(KicadCliError, match="pcb drc exited 2: only here"):
        result.checked()


def test_a_run_past_its_timeout_is_stopped_and_reported_at_the_timeout() -> None:
    started = time.monotonic()
    with pytest.raises(KicadCliError, match=r"did not finish within 0\.5 s"):
        run_kicad_cli(["-c", "import time; time.sleep(30)"], cli=sys.executable, timeout=0.5)
    assert time.monotonic() - started < 15  # the sleeper ran 30 s; interpreter start-up is the rest


def test_a_program_that_cannot_start_is_reported(tmp_path: Path) -> None:
    with pytest.raises(KicadCliError, match="cannot start"):
        run_kicad_cli(["version"], cli=str(tmp_path / "no-such-kicad-cli"))
