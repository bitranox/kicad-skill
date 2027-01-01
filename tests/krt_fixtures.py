"""KiCadRoutingTools builds for the tests: a stand-in laid out as a real build, and the real one's setup.

The stand-in's ``route.py`` is ``fake_krt_route.py``. Its cache layout, manifest and module hash
are the real ones :func:`provision` checks, so an operation finds it exactly as it finds a
compiled build; only the router itself is the stand-in. Its Python is a link to the interpreter
running the tests (POSIX only: Windows needs privileges for a symbolic link).

:func:`setup_router` builds the real router for the end-to-end tests and keeps the text of a
failed build in :data:`BUILD_FAILURE_LOG`.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.krt.provision import SHIPPED_PATCHES, KrtInstallation, find_build_tools, patch_files
from kicad_skill.adapters.krt.settings import KrtSettings, default_cache_root
from kicad_skill.adapters.operations.routing import route_setup
from kicad_skill.adapters.operations.routing_results import KrtBuildData
from kicad_skill.domain.routing.krt import (
    DEFAULT_COMMIT,
    DEFAULT_REPOSITORY,
    BuiltModule,
    KrtManifest,
    LeftOutCause,
    LeftOutPatch,
    install_key,
)

FAKE_ROUTE = Path(__file__).with_name("fake_krt_route.py")

#: Where :func:`setup_router` appends a failed build: beside the router cache in the user's cache
#: folder. Not in pytest's temp folders, which keep only the newest few of ALL this user's pytest
#: runs, so on a busy machine a failed build's output is deleted within minutes, while the run's
#: own summary line is cut to the terminal width.
BUILD_FAILURE_LOG = default_cache_root().parent / "krt-test-failures.log"


#: The patches every build of the default settings asks for.
_SHIPPED = tuple(patch for patch, _ in patch_files(SHIPPED_PATCHES))


def fake_manifest(
    module_sha256: str = "0" * 64, *, left_out: str = "", cause: LeftOutCause = LeftOutCause.DOES_NOT_FIT
) -> KrtManifest:
    """A manifest describing a build of the default pin, without the shipped patches when ``left_out`` says why."""
    return KrtManifest(
        repository=DEFAULT_REPOSITORY,
        commit=DEFAULT_COMMIT,
        patches=_SHIPPED,
        left_out=tuple(LeftOutPatch(patch=patch, cause=cause, reason=left_out) for patch in _SHIPPED if left_out),
        python_request="3.12",
        python_version=sys.version.split()[0],
        packages={},
        cargo="cargo (fake)",
        rustc="rustc (fake)",
        module=BuiltModule(path="src/rust_router/grid_router.so", sha256=module_sha256, version="0.24.3"),
        built_at="2026-12-03T00:00:00+00:00",
        build_seconds=0.0,
    )


def fake_installation(root: Path) -> KrtInstallation:
    """An installation object running the stand-in with this interpreter; nothing is written."""
    return KrtInstallation(root=root, python=Path(sys.executable), route_script=FAKE_ROUTE, manifest=fake_manifest())


def fake_build(cache: Path, *, left_out: str = "", cause: LeftOutCause = LeftOutCause.DOES_NOT_FIT) -> KrtSettings:
    """Lay the build :func:`fake_manifest` describes into ``cache`` and return settings that find it."""
    root = cache / install_key(DEFAULT_COMMIT, _SHIPPED)
    module = root / "src" / "rust_router" / "grid_router.so"
    module.parent.mkdir(parents=True)
    module.write_bytes(b"stand-in")
    route = root / "src" / "py_router" / "route.py"
    route.parent.mkdir(parents=True)
    shutil.copyfile(FAKE_ROUTE, route)
    python = root / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    manifest = fake_manifest(hashlib.sha256(b"stand-in").hexdigest(), left_out=left_out, cause=cause)
    (root / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    return KrtSettings(cache_dir=str(cache))


def record_build_failure(error: BaseException, *, log: Path, cache: Path) -> None:
    """Append ``error``'s full text to ``log`` under a line naming the time, Python, xdist worker and cache."""
    head = (
        f"=== {datetime.now(timezone.utc).isoformat(timespec='seconds')} python {sys.version.split()[0]}"
        f" worker {os.environ.get('PYTEST_XDIST_WORKER', 'main')} pid {os.getpid()} cache {cache}\n"
    )
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        # one write per record: the test-all cells and their workers append to the same file
        stream.write(head + "".join(traceback.format_exception_only(error)) + "\n")


def cargo_missing() -> str:
    """Why the real router cannot be built here (cargo or rustc missing), else ``""``.

    Only the Rust tools give a reason to skip: a missing git or uv is a broken machine, and the
    tests needing the build fail on it rather than skip.
    """
    try:
        find_build_tools(os.environ)
    except ToolMissingError as missing:
        return str(missing) if missing.tool in ("cargo", "rustc") else ""
    return ""


def setup_router(settings: KrtSettings, *, log: Path = BUILD_FAILURE_LOG) -> KrtBuildData:
    """``route setup`` for a test run; an error is appended to ``log`` before it propagates."""
    try:
        outcome = route_setup(settings=settings)
    except Exception as error:
        record_build_failure(error, log=log, cache=settings.cache_root())
        raise
    assert isinstance(outcome.data, KrtBuildData)
    return outcome.data
