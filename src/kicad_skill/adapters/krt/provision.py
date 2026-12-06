"""Build KiCadRoutingTools from its pinned source, once per commit and patch set, and find the build again.

A build lives in ``<cache>/<commit>[-<patch digest>]/``:

* ``src/`` - the repository checked out at the pinned commit (``git rev-parse HEAD`` must equal
  the pin), with the configured patches applied by ``git apply``;
* ``venv/`` - the router's own Python environment, made by uv from its ``requirements.txt``;
* ``src/rust_router/grid_router.so`` (``.pyd`` on Windows) - the Rust core, built by
  ``cargo build --release --locked`` against that environment's Python;
* ``manifest.json`` - what was built (:class:`~kicad_skill.domain.routing.krt.KrtManifest`).

A build is made in a staging folder beside its final place and renamed into it when complete, so
an interrupted build is never mistaken for a finished one. KiCadRoutingTools' own
``build_router.py`` is never run: it downloads prebuilt binaries no hash pins.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from filelock import FileLock, Timeout
from pydantic import ValidationError

from kicad_skill.adapters.kicad_cli.runner import CliResult, EnvChange, find_tool, run_git, run_tool
from kicad_skill.domain.routing.krt import (
    BuiltModule,
    KrtManifest,
    KrtSourceError,
    PatchFile,
    cargo_package_version,
    install_key,
    module_files,
    reuse_problem,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.routing.krt import KrtSource

__all__ = [
    "BUILD_LOCK_TIMEOUT",
    "BUILD_TIMEOUT",
    "FETCH_TIMEOUT",
    "INSTALL_TIMEOUT",
    "KrtBuildError",
    "KrtInstallation",
    "ProvisionResult",
    "Tools",
    "apply_patches",
    "build_lock",
    "fetch_source",
    "find_build_tools",
    "find_installation",
    "patch_files",
    "provision",
]

#: Seconds the source fetch may take.
FETCH_TIMEOUT = 600.0
#: Seconds uv may take to make the environment and install the router's requirements.
INSTALL_TIMEOUT = 900.0
#: Seconds the Rust build may take; measured 37 s on a warm crate cache, minutes on a cold one.
BUILD_TIMEOUT = 1800.0
#: Seconds a provision waits for another process's build of the same key. Every step of that build has
#: its own timeout, so a holder still building past their sum (plus the version checks) is stuck.
BUILD_LOCK_TIMEOUT = FETCH_TIMEOUT + INSTALL_TIMEOUT + BUILD_TIMEOUT + 300.0

_PATCH_SUFFIXES = (".patch", ".diff")
_OUTPUT_TAIL = 40

_VERIFY_MODULE = """import json, sys
sys.path.insert(0, sys.argv[1])
import grid_router
print(json.dumps({"module": grid_router.__version__, "python": sys.version.split()[0]}))
"""


class KrtBuildError(RuntimeError):
    """A step of the router build failed; the message names the step and carries the tool's last output."""


@dataclass(frozen=True)
class Tools:
    """The programs a build runs: git, uv, cargo and rustc."""

    git: str
    uv: str
    cargo: str
    rustc: str


@dataclass(frozen=True)
class KrtInstallation:
    """A finished build: its folder, its Python, its ``route.py`` and its manifest."""

    root: Path
    python: Path
    route_script: Path
    manifest: KrtManifest


@dataclass(frozen=True)
class ProvisionResult:
    """What :func:`provision` did: the build to use, whether it was already there, and how long it took.

    Attributes:
        installation: the build.
        reused: the cached build matched and nothing was built.
        seconds: wall time of the call.
        rebuilt_because: why a cached build was not reused (empty when there was none or it was).
    """

    installation: KrtInstallation
    reused: bool
    seconds: float
    rebuilt_because: str = ""


def _tail(done: CliResult) -> str:
    return "\n".join((done.stdout + done.stderr).strip().splitlines()[-_OUTPUT_TAIL:])


def _checked(step: str, done: CliResult) -> CliResult:
    if not done.ok:
        raise KrtBuildError(f"{step} failed (exit {done.returncode}):\n{_tail(done)}")
    return done


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _venv_python(venv: Path) -> Path:
    return venv / "Scripts" / "python.exe" if sys.platform == "win32" else venv / "bin" / "python"


def find_build_tools(env: Mapping[str, str] = os.environ, *, home: Path | None = None) -> Tools:
    """git, uv, cargo and rustc, each found on ``PATH`` (cargo and rustc also in rustup's ``~/.cargo/bin``).

    Args:
        env: the environment whose ``PATH`` and ``CARGO_HOME`` are read.
        home: the user's home folder, where rustup and uv's installer put their programs; by default
            this user's.

    Raises:
        ToolMissingError: one of them is not installed; the message says how to install it.
    """
    home = home if home is not None else Path.home()
    cargo_home = Path(env.get("CARGO_HOME") or home / ".cargo") / "bin"
    rust_remedy = "install Rust with rustup (https://rustup.rs), which provides cargo and rustc"
    return Tools(
        git=find_tool("git", remedy="install git (https://git-scm.com/downloads)", env=env),
        uv=find_tool(
            "uv",
            remedy="install uv (https://docs.astral.sh/uv/getting-started/installation/)",
            env=env,
            extra_dirs=(home / ".local" / "bin",),
        ),
        cargo=find_tool("cargo", remedy=rust_remedy, env=env, extra_dirs=(cargo_home,)),
        rustc=find_tool("rustc", remedy=rust_remedy, env=env, extra_dirs=(cargo_home,)),
    )


def patch_files(folder: Path | None) -> tuple[tuple[PatchFile, Path], ...]:
    """The patches in ``folder`` (``*.patch``, ``*.diff``) in name order, each with its SHA-256.

    Raises:
        KrtSourceError: ``folder`` is configured but is not a folder.
    """
    if folder is None:
        return ()
    if not folder.is_dir():
        raise KrtSourceError(f"krt.patches names {folder}, which is not a folder")
    found = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix in _PATCH_SUFFIXES)
    return tuple((PatchFile(name=p.name, sha256=_sha256(p)), p) for p in found)


def _read_manifest(root: Path) -> KrtManifest | None:
    try:
        return KrtManifest.model_validate_json((root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return None


def _installation(root: Path, manifest: KrtManifest) -> KrtInstallation:
    route = root / "src" / "py_router" / "route.py"
    return KrtInstallation(root=root, python=_venv_python(root / "venv"), route_script=route, manifest=manifest)


def find_installation(root: Path, *, commit: str, patches: tuple[PatchFile, ...]) -> tuple[KrtInstallation | None, str]:
    """The finished build in ``root`` if it is the one asked for, else ``None`` and why not.

    Reads only files: the manifest, and the compiled module whose SHA-256 it records.
    """
    manifest = _read_manifest(root)
    if manifest is None:
        return None, "no finished build" if not root.exists() else "the build's manifest is missing or unreadable"
    module = root / manifest.module.path
    problem = reuse_problem(
        manifest, commit=commit, patches=patches, module_sha256=_sha256(module) if module.is_file() else None
    )
    installation = _installation(root, manifest)
    if problem is None and not installation.python.is_file():
        problem = "the build's Python environment is missing"
    return (installation, "") if problem is None else (None, problem)


def fetch_source(git: str, folder: Path, source: KrtSource) -> None:
    """Check out ``source``'s commit into the new repository ``folder`` and prove HEAD is that commit.

    Only the pinned commit is fetched (``--depth 1``); the server must allow a fetch by commit sha,
    as GitHub, Gitea and every git 2.x server over protocol v2 do.

    Raises:
        KrtBuildError: the fetch or checkout failed, or HEAD is not the pinned commit.
    """
    folder.mkdir(parents=True)
    _checked("git init", run_git(["init", "-q"], cwd=folder, git=git))
    # The checkout holds the commit's bytes on every OS: a CRLF conversion (core.autocrlf on Windows)
    # would make a patch written against the repository fail to apply.
    _checked("git config", run_git(["config", "core.autocrlf", "false"], cwd=folder, git=git))
    fetch = ["fetch", "-q", "--depth", "1", source.repository, source.commit]
    _checked(
        f"git fetch of {source.commit} from {source.repository}",
        run_git(fetch, cwd=folder, timeout=FETCH_TIMEOUT, git=git),
    )
    checkout = ["-c", "advice.detachedHead=false", "checkout", "-q", "--detach", "FETCH_HEAD"]
    _checked("git checkout", run_git(checkout, cwd=folder, git=git))
    head = _checked("git rev-parse", run_git(["rev-parse", "--verify", "-q", "HEAD^{commit}"], cwd=folder, git=git))
    if head.stdout.strip() != source.commit:
        raise KrtBuildError(f"checked out {head.stdout.strip() or 'nothing'}, pinned {source.commit}")


def apply_patches(git: str, folder: Path, patches: Sequence[Path]) -> None:
    """Apply each of ``patches`` to the checkout in ``folder`` with ``git apply``, in order.

    Raises:
        KrtBuildError: a patch does not apply; git's message names the file and line.
    """
    for patch in patches:
        _checked(f"git apply {patch.name}", run_git(["apply", "--whitespace=nowarn", str(patch)], cwd=folder, git=git))


def _tool_env(env: Mapping[str, str], tools: Tools, **extra: str) -> EnvChange:
    """No active virtualenv, cargo's folder first on ``env``'s ``PATH``, and ``extra`` set."""
    path = os.pathsep.join([str(Path(tools.cargo).parent), env.get("PATH", "")])
    return EnvChange(values={"PATH": path, **extra}, drop=frozenset({"VIRTUAL_ENV"}))


def _make_venv(tools: Tools, root: Path, *, python: str, env: Mapping[str, str]) -> Path:
    venv = root / "venv"
    make = [tools.uv, "venv", "-q", "--relocatable", "--python", python, str(venv)]
    _checked("uv venv", run_tool(make, cwd=root, env=_tool_env(env, tools), timeout=INSTALL_TIMEOUT))
    interpreter = _venv_python(venv)
    requirements = root / "src" / "requirements.txt"
    install = [tools.uv, "pip", "install", "-q", "--python", str(interpreter), "-r", str(requirements)]
    _checked("uv pip install", run_tool(install, cwd=root, env=_tool_env(env, tools), timeout=INSTALL_TIMEOUT))
    return interpreter


def _build_module(tools: Tools, root: Path, *, python: Path, env: Mapping[str, str]) -> Path:
    crate = root / "src" / "rust_router"
    target = root / "target"
    build_env = _tool_env(env, tools, CARGO_TARGET_DIR=str(target), PYO3_PYTHON=str(python))
    build = [tools.cargo, "build", "--release", "--locked"]
    _checked("cargo build", run_tool(build, cwd=crate, env=build_env, timeout=BUILD_TIMEOUT))
    built, imported = module_files(sys.platform)
    module = crate / imported
    shutil.copyfile(target / "release" / built, module)
    shutil.rmtree(target)
    return module


def _module_version(python: Path, crate: Path) -> tuple[str, str]:
    """The compiled module's version and the environment's Python version, read by importing it."""
    done = _checked(
        "import grid_router",
        run_tool([str(python), "-c", _VERIFY_MODULE, str(crate)], cwd=crate, env=None, timeout=120),
    )
    found: dict[str, str] = json.loads(done.stdout)
    expected = cargo_package_version((crate / "Cargo.toml").read_text(encoding="utf-8"))
    if found["module"] != expected:
        raise KrtBuildError(f"the built module reports {found['module']}, Cargo.toml says {expected}")
    return found["module"], found["python"]


def _packages(tools: Tools, python: Path, env: Mapping[str, str]) -> dict[str, str]:
    listing = [tools.uv, "pip", "list", "--python", str(python), "--format", "json"]
    done = _checked("uv pip list", run_tool(listing, cwd=python.parent, env=_tool_env(env, tools), timeout=120))
    rows: list[dict[str, str]] = json.loads(done.stdout)
    return {row["name"]: row["version"] for row in rows}


def _version(tool: str, tools: Tools, *, root: Path, env: Mapping[str, str]) -> str:
    done = run_tool([tool, "--version"], cwd=root, env=_tool_env(env, tools), timeout=120)
    return _checked(f"{Path(tool).name} --version", done).stdout.strip()


@dataclass(frozen=True)
class _Request:
    source: KrtSource
    patches: tuple[tuple[PatchFile, Path], ...]
    python: str


def _build(staging: Path, request: _Request, tools: Tools, env: Mapping[str, str]) -> KrtManifest:
    started = time.monotonic()
    fetch_source(tools.git, staging / "src", request.source)
    apply_patches(tools.git, staging / "src", [path for _, path in request.patches])
    python = _make_venv(tools, staging, python=request.python, env=env)
    module = _build_module(tools, staging, python=python, env=env)
    module_version, python_version = _module_version(python, module.parent)
    manifest = KrtManifest(
        repository=request.source.repository,
        commit=request.source.commit,
        patches=tuple(patch for patch, _ in request.patches),
        python_request=request.python,
        python_version=python_version,
        packages=_packages(tools, python, env),
        cargo=_version(tools.cargo, tools, root=staging, env=env),
        rustc=_version(tools.rustc, tools, root=staging, env=env),
        module=BuiltModule(path=module.relative_to(staging).as_posix(), sha256=_sha256(module), version=module_version),
        built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        build_seconds=round(time.monotonic() - started, 1),
    )
    (staging / "manifest.json").write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return manifest


def build_lock(final: Path) -> FileLock:
    """The lock a process holds while it checks, builds and publishes the build at ``final``.

    Beside the build folder, never inside it, since publishing renames that folder. The operating
    system releases it when its holder dies, so a lock file left behind blocks nobody.

    Args:
        final: the build's folder, ``<cache>/<install key>``; its parent is created.

    Returns:
        A lock, not yet held, that waits at most :data:`BUILD_LOCK_TIMEOUT` seconds.
    """
    final.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(final.with_name(f".{final.name}.lock"), timeout=BUILD_LOCK_TIMEOUT)


def _publish(staging: Path, final: Path) -> None:
    """Move the finished ``staging`` build to ``final``, setting aside and deleting an old build there."""
    if final.exists():
        old = final.with_name(f".{final.name}.old-{uuid.uuid4().hex[:8]}")
        final.rename(old)
        shutil.rmtree(old, ignore_errors=True)
    staging.rename(final)


def provision(settings: KrtSettings, *, env: Mapping[str, str] = os.environ) -> ProvisionResult:
    """The router build the settings pin: the cached one when it matches, else a fresh build.

    A fresh build happens under :func:`build_lock`, so of several processes that find no build
    (two sessions, the workers of one test run) one builds and the others wait and reuse it.

    Raises:
        KrtSourceError: a setting is invalid (commit not a full sha, patch folder missing).
        ToolMissingError: git, uv, cargo or rustc is not installed (checked before anything is built).
        KrtBuildError: a build step failed (nothing is left behind), or another process held the
            build lock past :data:`BUILD_LOCK_TIMEOUT`.
        ToolError: a step could not start or ran past its timeout.
    """
    started = time.monotonic()
    request = _Request(source=settings.source(), patches=patch_files(settings.patches_dir()), python=settings.python)
    applied = tuple(patch for patch, _ in request.patches)
    final = settings.cache_root() / install_key(request.source.commit, applied)
    found, why = find_installation(final, commit=request.source.commit, patches=applied)
    if found is not None:
        return ProvisionResult(installation=found, reused=True, seconds=round(time.monotonic() - started, 2))
    tools = find_build_tools(env)
    lock = build_lock(final)
    try:
        with lock:
            # another process may have published this build while this one waited for the lock
            found, why = find_installation(final, commit=request.source.commit, patches=applied)
            if found is not None:
                return ProvisionResult(installation=found, reused=True, seconds=round(time.monotonic() - started, 2))
            manifest = _build_and_publish(final, request, tools, env)
    except Timeout as exc:
        raise KrtBuildError(
            f"another process has held the build lock {lock.lock_file} for {BUILD_LOCK_TIMEOUT:.0f} s;"
            " it is stuck: stop it, then run route setup again"
        ) from exc
    seconds = round(time.monotonic() - started, 2)
    return ProvisionResult(
        installation=_installation(final, manifest), reused=False, seconds=seconds, rebuilt_because=why
    )


def _build_and_publish(final: Path, request: _Request, tools: Tools, env: Mapping[str, str]) -> KrtManifest:
    staging = final.with_name(f".{final.name}.building-{uuid.uuid4().hex[:8]}")
    staging.mkdir(parents=True)
    try:
        manifest = _build(staging, request, tools, env)
        _publish(staging, final)
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(staging)
    return manifest
