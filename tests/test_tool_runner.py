"""The runner starts the build and routing tools (uv, cargo, KiCadRoutingTools' Python) as it starts kicad-cli.

A Python interpreter stands in for each tool: what is under test is how a tool is found, that it
runs in the folder and environment it is given, and how a missing or hung tool is reported.
"""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

import pytest
from time_limits import HANG_GUARD

from kicad_skill.adapters.kicad_cli.runner import (
    EnvChange,
    ToolError,
    ToolMissingError,
    child_environment,
    find_tool,
    run_tool,
)

if TYPE_CHECKING:
    from pathlib import Path


def _fake_tool(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    tool = folder / name
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    return tool


@pytest.mark.os_posix
def test_a_tool_on_path_is_found(tmp_path: Path) -> None:
    tool = _fake_tool(tmp_path / "bin", "cargo")
    assert find_tool("cargo", remedy="install it", env={"PATH": str(tool.parent)}) == str(tool)


@pytest.mark.os_posix
def test_a_tool_missing_from_path_is_looked_for_in_the_extra_folders(tmp_path: Path) -> None:
    tool = _fake_tool(tmp_path / "cargo-home" / "bin", "cargo")
    found = find_tool("cargo", remedy="install it", env={"PATH": str(tmp_path)}, extra_dirs=(tool.parent,))
    assert found == str(tool)


def test_a_missing_tool_is_named_with_its_remedy(tmp_path: Path) -> None:
    with pytest.raises(ToolMissingError, match=r"cargo not found.*install Rust with rustup") as caught:
        find_tool("cargo", remedy="install Rust with rustup (https://rustup.rs)", env={"PATH": str(tmp_path)})
    assert caught.value.tool == "cargo"
    assert caught.value.remedy == "install Rust with rustup (https://rustup.rs)"


def test_a_tool_runs_in_its_folder_with_this_environment_changed(tmp_path: Path) -> None:
    script = "import json, os; print(json.dumps([os.getcwd(), os.environ.get('PYO3_PYTHON'), os.environ.get('PATH')]))"
    change = EnvChange(values={"PYO3_PYTHON": "/x/python"})
    done = run_tool([sys.executable, "-c", script], cwd=tmp_path, env=change, timeout=HANG_GUARD)
    assert done.ok
    assert json.loads(done.stdout) == [str(tmp_path), "/x/python", os.environ.get("PATH")]


def test_a_failing_tool_is_returned_not_raised(tmp_path: Path) -> None:
    done = run_tool([sys.executable, "-c", "import sys; sys.exit(4)"], cwd=tmp_path, env=None, timeout=HANG_GUARD)
    assert done.returncode == 4


def test_a_tool_past_its_timeout_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match=r"did not finish within 0\.5 s"):
        run_tool([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, env=None, timeout=0.5)


def test_a_tool_that_cannot_start_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="cannot start"):
        run_tool([str(tmp_path / "no-such-tool")], cwd=tmp_path, env=None, timeout=HANG_GUARD)


def test_a_child_environment_is_this_process_s_with_the_change_applied() -> None:
    change = EnvChange(values={"PYO3_PYTHON": "py", "PATH": "/cargo:/bin"}, drop=frozenset({"VIRTUAL_ENV"}))
    parent = {"PATH": "/bin", "VIRTUAL_ENV": "/x/.venv", "SYSTEMROOT": "C:/Windows"}
    assert child_environment(change, parent=parent) == {
        "PATH": "/cargo:/bin",
        "SYSTEMROOT": "C:/Windows",
        "PYO3_PYTHON": "py",
    }


def test_a_prefix_drops_every_variable_it_starts() -> None:
    change = EnvChange(drop_prefixes=("GIT_",))
    assert child_environment(change, parent={"GIT_DIR": "/x", "GIT_WORK_TREE": "/y", "HOME": "/h"}) == {"HOME": "/h"}


def test_the_variables_windows_needs_to_start_a_program_cannot_be_dropped() -> None:
    with pytest.raises(ValueError, match="SYSTEMROOT"):
        EnvChange(drop=frozenset({"SystemRoot"}))
    with pytest.raises(ValueError, match="SYSTEMROOT"):
        EnvChange(drop_prefixes=("SYSTEM",))


def test_no_environment_means_the_child_inherits_this_process() -> None:
    assert child_environment(None, parent={"SYSTEMROOT": "C:/Windows"}) is None


@pytest.mark.os_windows
def test_a_tool_run_with_a_changed_environment_on_windows_sees_systemroot(tmp_path: Path) -> None:
    script = "import os; print(os.environ.get('SYSTEMROOT', ''))"
    change = EnvChange(values={"PYO3_PYTHON": "/x/python"}, drop=frozenset({"PATH"}))
    done = run_tool([sys.executable, "-c", script], cwd=tmp_path, env=change, timeout=HANG_GUARD)
    assert done.ok, done.stderr
    assert done.stdout.strip() == os.environ["SYSTEMROOT"]
