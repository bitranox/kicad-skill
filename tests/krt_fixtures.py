"""A KiCadRoutingTools build whose ``route.py`` is the stand-in ``fake_krt_route.py``, laid out as a real build.

The cache layout, manifest and module hash are the real ones :func:`provision` checks, so an
operation finds this build exactly as it finds a compiled one; only the router itself is the
stand-in. Its Python is a link to the interpreter running the tests (POSIX only: Windows needs
privileges for a symbolic link).
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

from kicad_skill.adapters.krt.provision import KrtInstallation
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.domain.routing.krt import DEFAULT_COMMIT, DEFAULT_REPOSITORY, BuiltModule, KrtManifest, install_key

FAKE_ROUTE = Path(__file__).with_name("fake_krt_route.py")


def fake_manifest(module_sha256: str = "0" * 64) -> KrtManifest:
    """A manifest describing a build of the default pin."""
    return KrtManifest(
        repository=DEFAULT_REPOSITORY,
        commit=DEFAULT_COMMIT,
        patches=(),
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


def fake_build(cache: Path) -> KrtSettings:
    """Lay a finished build of the default pin into ``cache`` and return settings that find it."""
    root = cache / install_key(DEFAULT_COMMIT, ())
    module = root / "src" / "rust_router" / "grid_router.so"
    module.parent.mkdir(parents=True)
    module.write_bytes(b"stand-in")
    route = root / "src" / "py_router" / "route.py"
    route.parent.mkdir(parents=True)
    shutil.copyfile(FAKE_ROUTE, route)
    python = root / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    manifest = fake_manifest(hashlib.sha256(b"stand-in").hexdigest())
    (root / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    return KrtSettings(cache_dir=str(cache))
