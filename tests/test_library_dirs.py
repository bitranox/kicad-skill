"""Library locations: a KiCad variable wins, else the platform's KiCad 10 install."""

from __future__ import annotations

import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from kicad_skill.domain.kicad_install import LibraryKind, configured_library_dir, install_library_dirs
from kicad_skill.footprint import default_footprint_dirs
from kicad_skill.schematic import default_symbol_dirs

SYM, FP = LibraryKind.SYMBOLS, LibraryKind.FOOTPRINTS


def test_linux_uses_the_distribution_install_first() -> None:
    assert install_library_dirs(SYM, {}, "linux")[0] == PurePosixPath("/usr/share/kicad/symbols")
    assert install_library_dirs(FP, {}, "linux")[0] == PurePosixPath("/usr/share/kicad/footprints")


def test_windows_uses_the_per_user_install_of_whoever_runs_it_before_the_machine_wide_one() -> None:
    env = {"LOCALAPPDATA": r"C:\Users\someone\AppData\Local", "ProgramFiles": r"D:\Programs"}
    assert install_library_dirs(FP, env, "win32") == [
        PureWindowsPath(r"C:\Users\someone\AppData\Local\Programs\KiCad\10.0\share\kicad\footprints"),
        PureWindowsPath(r"D:\Programs\KiCad\10.0\share\kicad\footprints"),
        PureWindowsPath(r"C:\Program Files\KiCad\10.0\share\kicad\footprints"),
    ]


def test_windows_lists_the_default_program_folder_once() -> None:
    env = {"ProgramFiles": r"c:\program files"}
    assert install_library_dirs(SYM, env, "win32") == [
        PureWindowsPath(r"C:\Program Files\KiCad\10.0\share\kicad\symbols")
    ]


def test_macos_uses_the_app_bundle() -> None:
    assert install_library_dirs(SYM, {}, "darwin") == [
        PurePosixPath("/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols")
    ]


def test_the_kicad_variables_override_the_install_in_version_order() -> None:
    env = {"KICAD9_FOOTPRINT_DIR": "/opt/fp9", "KICAD10_SYMBOL_DIR": "/opt/sym", "KICAD_FOOTPRINT_DIR": "/opt/fp"}
    assert configured_library_dir(SYM, env, "linux") == PurePosixPath("/opt/sym")
    assert configured_library_dir(FP, env, "linux") == PurePosixPath("/opt/fp9")
    assert configured_library_dir(FP, {"KICAD10_FOOTPRINT_DIR": r"E:\fp"}, "win32") == PureWindowsPath(r"E:\fp")


def test_an_empty_variable_is_not_a_setting() -> None:
    assert configured_library_dir(SYM, {"KICAD10_SYMBOL_DIR": "", "KICAD9_SYMBOL_DIR": ""}, "linux") is None


def test_a_set_variable_is_taken_even_before_the_folder_exists(tmp_path: Path) -> None:
    missing = tmp_path / "not-yet"
    assert default_symbol_dirs({"KICAD10_SYMBOL_DIR": str(missing)}) == [missing]
    assert default_footprint_dirs({"KICAD10_FOOTPRINT_DIR": str(missing)}) == [missing]


@pytest.mark.os_linux
def test_on_linux_an_install_folder_counts_only_when_it_exists() -> None:
    found = default_footprint_dirs({})
    expected = [Path(d) for d in install_library_dirs(FP, {}, sys.platform) if Path(d).is_dir()][:1]
    assert found == expected
