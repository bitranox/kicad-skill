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

from kicad_skill.adapters.kicad_cli.runner import (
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


def test_a_tool_runs_in_its_folder_with_its_environment(tmp_path: Path) -> None:
    script = "import json, os; print(json.dumps([os.getcwd(), os.environ.get('PYO3_PYTHON')]))"
    done = run_tool([sys.executable, "-c", script], cwd=tmp_path, env={"PYO3_PYTHON": "/x/python"}, timeout=60)
    assert done.ok
    assert json.loads(done.stdout) == [str(tmp_path), "/x/python"]


def test_a_failing_tool_is_returned_not_raised(tmp_path: Path) -> None:
    done = run_tool([sys.executable, "-c", "import sys; sys.exit(4)"], cwd=tmp_path, env=None, timeout=60)
    assert done.returncode == 4


def test_a_tool_past_its_timeout_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match=r"did not finish within 0\.5 s"):
        run_tool([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, env=None, timeout=0.5)


def test_a_tool_that_cannot_start_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="cannot start"):
        run_tool([str(tmp_path / "no-such-tool")], cwd=tmp_path, env=None, timeout=60)


def test_a_windows_child_given_its_own_environment_keeps_systemroot() -> None:
    child = child_environment({"PYO3_PYTHON": "/x/python"}, platform="win32", parent={"SystemRoot": "C:/Windows"})
    assert child == {"PYO3_PYTHON": "/x/python", "SYSTEMROOT": "C:/Windows"}


def test_a_systemroot_the_caller_set_wins_and_is_not_doubled() -> None:
    child = child_environment({"SystemRoot": "D:/Win"}, platform="win32", parent={"SYSTEMROOT": "C:/Windows"})
    assert child == {"SystemRoot": "D:/Win"}


def test_a_posix_child_gets_exactly_the_environment_it_was_given() -> None:
    child = child_environment({"PATH": "/bin"}, platform="linux", parent={"SYSTEMROOT": "C:/Windows"})
    assert child == {"PATH": "/bin"}


def test_no_environment_means_the_child_inherits_this_process() -> None:
    assert child_environment(None, platform="win32", parent={"SYSTEMROOT": "C:/Windows"}) is None


@pytest.mark.os_windows
def test_a_tool_run_with_its_own_environment_on_windows_sees_systemroot(tmp_path: Path) -> None:
    script = "import os; print(os.environ.get('SYSTEMROOT', ''))"
    done = run_tool([sys.executable, "-c", script], cwd=tmp_path, env={"PYO3_PYTHON": "/x/python"}, timeout=60)
    assert done.ok, done.stderr
    assert done.stdout.strip() == os.environ["SYSTEMROOT"]
