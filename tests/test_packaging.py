"""The source distribution carries the package, its tests and its docs, and nothing else.

A working tree holds files that must never be published: session records, backlogs, scratch
review notes and helper scripts. Some are tracked, some are hidden only through
``.git/info/exclude`` or a nested ``.gitignore``, which hatchling does not read. The sdist is
therefore built from an allowlist, and this test builds one from a copy of the tree that also
holds such decoys. The wheel must still carry the package data the runtime loads.
"""

from __future__ import annotations

import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest
from hatchling.builders.sdist import SdistBuilder
from hatchling.builders.wheel import WheelBuilder

from kicad_skill.domain.routing.krt import DRAW_PATCH, ROWS_PATCH

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "kicad_skill"

# hatchling force-includes the root .gitignore into every sdist (so a build from the unpacked
# sdist applies the same exclusions); no include/exclude setting removes it.
ALLOWED_TOP_LEVEL = frozenset(
    {
        "PKG-INFO",
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "CHANGELOG.md",
        "CONFIG.md",
        ".gitignore",
        "src",
        "tests",
        "docs",
        "skills",
    }
)
REQUIRED_TOP_LEVEL = frozenset({"PKG-INFO", "pyproject.toml", "src", "tests"})

# The skill's rules pages the wheel copies into kicad_skill/rules/: the only files of the skill the sdist carries.
RULES_PAGES = ("pcb-placement.md", "schematic-readability.md")

# Files and directories that exist in working trees and must never ship. Tracked ones are
# named in the repository; the others are hidden locally through .git/info/exclude.
DECOY_FILES = ("handover.md", "OPEN-WORK.md", "EXECUTION-USER-REVIEW.md", "reset_git_history.sh", ".private/notes.txt")

REQUIRED_WHEEL_DATA = (
    f"{PACKAGE}/py.typed",
    f"{PACKAGE}/adapters/config/defaultconfig.toml",
    f"{PACKAGE}/adapters/config/defaultconfig.d/40-layered-config.toml",
    f"{PACKAGE}/adapters/config/defaultconfig.d/50-krt.toml",
    f"{PACKAGE}/adapters/config/defaultconfig.d/55-llm.toml",
    f"{PACKAGE}/adapters/config/defaultconfig.d/90-logging.toml",
    # scripts the router's own Python runs: nothing imports them, so only this says that they are there
    f"{PACKAGE}/adapters/krt/calm_draw_child.py",
    f"{PACKAGE}/adapters/krt/part_rows_child.py",
    f"{PACKAGE}/adapters/krt/patches/{DRAW_PATCH}",
    f"{PACKAGE}/adapters/krt/patches/{ROWS_PATCH}",
    f"{PACKAGE}/rules/pcb-placement.md",
    f"{PACKAGE}/rules/schematic-readability.md",
)


def _copy_tree_with_decoys(destination: Path) -> Path:
    """Copy the buildable tree and plant the files a working tree carries but must not ship."""
    root = destination / "tree"
    root.mkdir()
    for name in (
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "CHANGELOG.md",
        "CONFIG.md",
        ".gitignore",
    ):
        shutil.copy2(PROJECT_ROOT / name, root / name)
    for name in ("src", "docs", "tests"):
        shutil.copytree(PROJECT_ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    references = Path("skills") / "kicad-skill" / "references"
    (root / references).mkdir(parents=True)
    for page in RULES_PAGES:
        shutil.copy2(PROJECT_ROOT / references / page, root / references / page)
    for decoy in DECOY_FILES:
        path = root / decoy
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("decoy\n", encoding="utf-8")
    return root


def _build_sdist(root: Path, directory: Path) -> Path:
    built = list(SdistBuilder(str(root)).build(directory=str(directory), versions=["standard"]))
    assert len(built) == 1, f"expected one sdist, got {built}"
    return Path(built[0])


def _strip_root(names: list[str]) -> list[str]:
    """Drop the ``<name>-<version>/`` prefix every member carries."""
    return [name.split("/", 1)[1] for name in names if "/" in name]


@pytest.fixture(scope="module")
def built_tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _copy_tree_with_decoys(tmp_path_factory.mktemp("packaging"))


@pytest.fixture(scope="module")
def sdist(built_tree: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build_sdist(built_tree, tmp_path_factory.mktemp("sdist"))


@pytest.fixture(scope="module")
def sdist_members(sdist: Path) -> list[str]:
    with tarfile.open(sdist, "r:gz") as archive:
        members = _strip_root(archive.getnames())
    assert members, "the sdist is empty, so nothing below would be judged"
    return members


@pytest.fixture(scope="module")
def wheel(built_tree: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    built = list(
        WheelBuilder(str(built_tree)).build(directory=str(tmp_path_factory.mktemp("wheel")), versions=["standard"])
    )
    assert len(built) == 1, f"expected one wheel, got {built}"
    return Path(built[0])


@pytest.fixture(scope="module")
def wheel_members(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as archive:
        members = archive.namelist()
    assert members, "the wheel is empty, so nothing below would be judged"
    return members


@pytest.mark.os_agnostic
def test_the_sdist_holds_only_allowlisted_top_level_entries(sdist_members: list[str]) -> None:
    top_level = {member.split("/", 1)[0] for member in sdist_members}

    unexpected = sorted(top_level - ALLOWED_TOP_LEVEL)
    missing = sorted(REQUIRED_TOP_LEVEL - top_level)

    assert not unexpected, f"the sdist ships files outside the allowlist: {unexpected}"
    assert not missing, f"the sdist lacks required entries: {missing}"


@pytest.mark.os_agnostic
def test_the_sdist_ships_only_the_package_under_src(sdist_members: list[str]) -> None:
    under_src = {
        member.split("/")[1] for member in sdist_members if member.startswith("src/") and member.count("/") >= 1
    }

    assert under_src == {PACKAGE}


@pytest.mark.os_agnostic
def test_the_sdist_carries_no_compiled_bytecode(sdist_members: list[str]) -> None:
    compiled = [member for member in sdist_members if "__pycache__" in member.split("/") or member.endswith(".pyc")]

    assert not compiled, f"the sdist ships bytecode: {compiled[:5]}"


@pytest.mark.os_agnostic
def test_the_wheel_carries_the_package_data_the_runtime_loads(wheel_members: list[str]) -> None:
    missing = [name for name in REQUIRED_WHEEL_DATA if name not in wheel_members]

    assert not missing, f"the wheel lacks package data: {missing}"


@pytest.mark.os_agnostic
def test_the_sdist_and_the_wheel_carry_the_third_party_notices(
    sdist_members: list[str], wheel_members: list[str]
) -> None:
    assert "THIRD_PARTY_NOTICES.md" in sdist_members
    assert [name for name in wheel_members if name.endswith(".dist-info/licenses/THIRD_PARTY_NOTICES.md")]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("patch", [DRAW_PATCH, ROWS_PATCH])
def test_the_wheel_and_the_sdist_carry_the_routers_patch_with_lf_line_ends(
    sdist: Path, wheel: Path, patch: str
) -> None:
    """git apply refuses a patch with CRLF on the router's LF source, and the build would be without it."""
    name = f"{PACKAGE}/adapters/krt/patches/{patch}"
    with zipfile.ZipFile(wheel) as zipped:
        in_wheel = zipped.read(name)
    with tarfile.open(sdist, "r:gz") as tarred:
        member = next(entry for entry in tarred.getmembers() if entry.name.endswith(f"/src/{name}"))
        unpacked = tarred.extractfile(member)
        assert unpacked is not None
        in_sdist = unpacked.read()
    assert in_wheel.startswith(b"diff --git ")
    assert in_wheel == in_sdist
    assert b"\r" not in in_wheel


def test_the_sdist_carries_of_the_skill_only_the_rules_pages_the_wheel_ships(sdist_members: list[str]) -> None:
    """The wheel copies the rules pages from skills/, so the sdist needs them there, and nothing else of the skill."""
    shipped = sorted(name for name in sdist_members if name.startswith("skills/"))
    assert shipped == [f"skills/kicad-skill/references/{page}" for page in RULES_PAGES]
