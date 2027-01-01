"""Build KiCadRoutingTools from its pinned source, once per commit and patch set, and find the build again.

A build lives in ``<cache>/<commit>[-<patch digest>]/``:

* ``src/`` - the repository checked out at the pinned commit (``git rev-parse HEAD`` must equal
  the pin), with the package's own patches (:data:`SHIPPED_PATCHES`) and then the configured ones
  applied by ``git apply``. One of the package's own that does not fit another source, or does not
  compile with it, is left out, each judged for itself (:func:`_judged`), and the manifest says why;
  a configured one that does not fit fails the build;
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
from typing import TYPE_CHECKING, TypeAlias

from filelock import FileLock, Timeout
from pydantic import ValidationError

from kicad_skill.adapters.kicad_cli.runner import CliResult, EnvChange, find_tool, run_git, run_tool
from kicad_skill.domain.routing.krt import (
    DRAW_PATCH,
    ROWS_PATCH,
    BuiltModule,
    KrtManifest,
    KrtSourceError,
    LeftOutCause,
    LeftOutPatch,
    PatchFile,
    cargo_package_version,
    install_key,
    module_files,
    reuse_problem,
    source_error,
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
    "SHIPPED_PATCHES",
    "KrtBuildError",
    "KrtInstallation",
    "ProvisionResult",
    "Tools",
    "apply_patches",
    "apply_shipped",
    "build_lock",
    "fetch_source",
    "find_build_tools",
    "find_installation",
    "patch_files",
    "provision",
]

#: Seconds the source fetch may take.
FETCH_TIMEOUT = 600.0
#: Seconds each of uv's two steps may take: making the environment, installing the router's requirements.
INSTALL_TIMEOUT = 900.0
#: Seconds the Rust build may take; measured 37 s on a warm crate cache, minutes on a cold one.
BUILD_TIMEOUT = 1800.0
#: The most often one build compiles (:func:`_judged`): with every shipped patch, with each alone, with none.
_MOST_COMPILES = len((DRAW_PATCH, ROWS_PATCH)) + 2
#: Seconds a provision waits for another process's build of the same key: the limits of that build's long
#: steps, and ten minutes for the short ones (git in the checkout, the version checks), which take seconds.
#: A holder still building after that is stuck.
BUILD_LOCK_TIMEOUT = FETCH_TIMEOUT + 2 * INSTALL_TIMEOUT + _MOST_COMPILES * BUILD_TIMEOUT + 600.0

#: The package's own patches, applied before the user's.
SHIPPED_PATCHES = Path(__file__).with_name("patches")

_PATCH_SUFFIXES = (".patch", ".diff")
#: Added lines, removed lines and the path: a row of ``git apply --numstat`` has two tabs before the path.
_NUMSTAT_TABS = 2
#: ``git apply`` exits with this when a patch it could read does not fit the source; a patch file it
#: cannot read, or no repository, is 128.
_DOES_NOT_FIT = 1
_OUTPUT_TAIL = 40
#: How much of the tool's last output line a build error's first line keeps. That line can be a
#: failed child's whole command (cargo quotes the full rustc command line) with the cause at its
#: end ("(signal: 9, SIGKILL: kill)"), so a longer line is cut at its start, never its end.
_REASON_WIDTH = 200

_VERIFY_MODULE = """import json, sys
sys.path.insert(0, sys.argv[1])
import grid_router
print(json.dumps({"module": grid_router.__version__, "python": sys.version.split()[0]}))
"""


class KrtBuildError(RuntimeError):
    """A step of the router build failed.

    The message's first line names the step, its exit code and the tool's last output line; the
    lines after it are the tool's last output.
    """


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

    @property
    def drawing_problem(self) -> str | None:
        """Why this build cannot draw a board's tracks anew, or ``None`` when it can."""
        return self.manifest.drawing_problem

    @property
    def rows_problem(self) -> str | None:
        """Why this build cannot put a board's parts into rows, or ``None`` when it can."""
        return self.manifest.rows_problem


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


def _output_lines(done: CliResult) -> list[str]:
    # Each stream split on its own: concatenated, a stdout without a final newline ran into the
    # first stderr line.
    return [*done.stdout.strip().splitlines(), *done.stderr.strip().splitlines()]


def _reason(lines: Sequence[str]) -> str:
    """The tool's last non-blank output line, cut at its START to :data:`_REASON_WIDTH`."""
    last = next((line.strip() for line in reversed(lines) if line.strip()), "")
    return last if len(last) <= _REASON_WIDTH else "..." + last[-(_REASON_WIDTH - 3) :]


def _checked(step: str, done: CliResult) -> CliResult:
    if done.ok:
        return done
    raise KrtBuildError(_failure(step, done))


def _failure(step: str, done: CliResult) -> str:
    lines = _output_lines(done)
    if not lines:
        return f"{step} failed (exit {done.returncode}) with no output"
    # The reason goes on the first line because a one-line view of the error keeps only that
    # line: pytest's short summary, a log line, the test-all summary of a failed build.
    tail = "\n".join(lines[-_OUTPUT_TAIL:])
    return f"{step} failed (exit {done.returncode}): {_reason(lines)}\n{tail}"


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
    # would hand every tool after it, a user's patch included, another source than the pinned one.
    # core.eol covers the files the repository's attributes mark as text, which autocrlf does not.
    for name, value in (("core.autocrlf", "false"), ("core.eol", "lf")):
        _checked("git config", run_git(["config", name, value], cwd=folder, git=git))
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


def apply_patches(git: str, folder: Path, patches: Sequence[Path], *, shipped: Sequence[Path] = ()) -> None:
    """Apply each of ``patches`` to the checkout in ``folder`` with ``git apply``, in order.

    Args:
        git: the git executable.
        folder: the checkout.
        patches: the patches to apply.
        shipped: the package's own patches applied before them, named when one changes the same file as a
            patch that does not apply.

    Raises:
        KrtBuildError: a patch does not apply; git's message names the file and line.
    """
    for patch in patches:
        done = run_git(["apply", "--whitespace=nowarn", str(patch)], cwd=folder, git=git)
        met = "" if done.ok else _shipped_met(git, folder, patch, shipped)
        _checked(f"git apply {patch.name}{met}", done)


def _check_patch(git: str, folder: Path, patch: Path) -> CliResult:
    """Whether ``patch`` fits the checkout, which stays as it is: exit 0, or :data:`_DOES_NOT_FIT`."""
    return run_git(["apply", "--check", "--whitespace=nowarn", str(patch)], cwd=folder, git=git)


def apply_shipped(git: str, folder: Path, patches: Sequence[tuple[PatchFile, Path]]) -> tuple[LeftOutPatch, ...]:
    """Apply the package's own ``patches`` in order, leaving out each one that does not fit the source.

    They are written for the default pin; on a fork or another commit the router must still build.

    Returns:
        The patches left out, each with git's reason.

    Raises:
        KrtBuildError: git could not read a patch, so the package itself is damaged.
    """
    left_out: list[LeftOutPatch] = []
    for patch, path in patches:
        check = _check_patch(git, folder, path)
        if check.returncode == _DOES_NOT_FIT:
            left_out.append(
                LeftOutPatch(patch=patch, cause=LeftOutCause.DOES_NOT_FIT, reason=_reason(_output_lines(check)))
            )
            continue
        _checked(f"git apply --check {patch.name}", check)
        apply_patches(git, folder, [path])
    return tuple(left_out)


def _changed_files(git: str, folder: Path, patch: Path) -> set[str]:
    """The files ``patch`` changes; none when git cannot read it, which its own failure then says."""
    done = run_git(["apply", "--numstat", "-z", str(patch)], cwd=folder, git=git)
    return {row.split("\t", 2)[2] for row in done.stdout.split("\0") if row.count("\t") >= _NUMSTAT_TABS}


def _shipped_met(git: str, folder: Path, patch: Path, shipped: Sequence[Path]) -> str:
    """The first of ``shipped`` that changes a file ``patch`` changes too, in words for an error, else ``""``."""
    wanted = _changed_files(git, folder, patch)
    for own in shipped:
        if both := sorted(wanted & _changed_files(git, folder, own)):
            return f" (after kicad-skill's own {own.name}, which changes {', '.join(both)} too)"
    return ""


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


def _cargo_build(tools: Tools, root: Path, *, python: Path, env: Mapping[str, str]) -> CliResult:
    build_env = _tool_env(env, tools, CARGO_TARGET_DIR=str(root / "target"), PYO3_PYTHON=str(python))
    # No colours, whatever the user's cargo settings say: source_error reads the output.
    build = [tools.cargo, "build", "--release", "--locked", "--color", "never"]
    return run_tool(build, cwd=root / "src" / "rust_router", env=build_env, timeout=BUILD_TIMEOUT)


def _take_module(root: Path) -> Path:
    """Copy the library cargo built beside its crate, under the name Python imports, and delete cargo's folder."""
    built, imported = module_files(sys.platform)
    module = root / "src" / "rust_router" / imported
    shutil.copyfile(root / "target" / "release" / built, module)
    shutil.rmtree(root / "target")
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


#: One of the package's own patches: what it is, and its file.
_Shipped: TypeAlias = tuple[PatchFile, Path]


@dataclass(frozen=True)
class _Request:
    """What to build; ``shipped`` are the package's own patches, ``patches`` the user's."""

    source: KrtSource
    shipped: tuple[_Shipped, ...]
    patches: tuple[tuple[PatchFile, Path], ...]
    python: str

    @property
    def users(self) -> list[Path]:
        """The user's patch files, in order."""
        return [path for _, path in self.patches]

    @property
    def asked(self) -> tuple[PatchFile, ...]:
        """Every patch in the order it is applied: what the build's key and its manifest name."""
        return tuple(patch for patch, _ in (*self.shipped, *self.patches))


@dataclass(frozen=True)
class _Bench:
    """A checkout with its Python environment, where one set of the package's patches after another is tried."""

    root: Path
    request: _Request
    tools: Tools
    python: Path
    env: Mapping[str, str]

    def lay_shipped(self, shipped: Sequence[_Shipped]) -> tuple[LeftOutPatch, ...]:
        """Take every patch out of the checkout, new files included, and apply ``shipped``; returns those unfit."""
        git, folder = self.tools.git, self.root / "src"
        _checked("git reset", run_git(["reset", "-q", "--hard", "HEAD"], cwd=folder, git=git))
        _checked("git clean", run_git(["clean", "-q", "-ffdx"], cwd=folder, git=git))
        return apply_shipped(git, folder, shipped)

    def lay_users(self) -> str | None:
        """Apply the user's patches to what is laid; returns git's words about the first that does not fit."""
        git, folder = self.tools.git, self.root / "src"
        for path in self.request.users:
            check = _check_patch(git, folder, path)
            if check.returncode == _DOES_NOT_FIT:
                return _failure(f"git apply {path.name}", check).splitlines()[0]
            apply_patches(git, folder, [path])
        return None

    def compile(self) -> CliResult:
        """Build what is laid."""
        return _cargo_build(self.tools, self.root, python=self.python, env=self.env)

    def failure(self, done: CliResult) -> str:
        """The error of the failed build ``done``. It names the user's patches, the ones its reader can change."""
        names = ", ".join(patch.name for patch, _ in self.request.patches)
        return _failure(f"cargo build (patched with {names})" if names else "cargo build", done)

    def source_fault(self, done: CliResult) -> str:
        """The error in the source the failed build ``done`` stopped at.

        Raises:
            KrtBuildError: it failed for a reason another set of patches would not change.
        """
        reason = source_error(done.stderr)
        if reason is None:
            raise KrtBuildError(self.failure(done))
        return reason


def _not_compiled(patch: PatchFile, reason: str) -> LeftOutPatch:
    return LeftOutPatch(patch=patch, cause=LeftOutCause.DOES_NOT_COMPILE, reason=reason)


def _compiled(bench: _Bench, unfit: tuple[LeftOutPatch, ...]) -> tuple[LeftOutPatch, ...]:
    """Build the source as it is laid, and with fewer of the package's patches when it does not compile.

    A patch can fit a fork's text and still not compile there, and a router that builds without it must go on
    building. An error in the source is the one reason for a further build.

    Args:
        bench: the checkout, holding the user's patches and the package's but ``unfit``.
        unfit: the package's patches that do not fit.

    Returns:
        The package's patches the finished build is without, each with its own reason.

    Raises:
        KrtBuildError: the source does not compile without them either, or cargo failed for another reason.
    """
    missing = {left.patch for left in unfit}
    inside = tuple(own for own in bench.request.shipped if own[0] not in missing)
    done = bench.compile()
    if done.ok:
        return unfit
    if not inside:
        raise KrtBuildError(bench.failure(done))
    return _judged(bench, inside=inside, failed=done, unfit=unfit)


def _judged(
    bench: _Bench, *, inside: tuple[_Shipped, ...], failed: CliResult, unfit: tuple[LeftOutPatch, ...]
) -> tuple[LeftOutPatch, ...]:
    """Judge each of the package's patches for itself after the build ``failed`` with those ``inside``, in order.

    Each is tried beside those kept before it, so of two that compile only apart the first stays. The set that
    failed already is not built again: its last patch is then what the source does not compile with. One that did
    not fit is tried too, since the patch in its way may be gone. That makes one build for each patch at most, and
    one more when the last one tried is not what stays (:data:`_MOST_COMPILES`).

    Returns:
        The patches left out, each with the reason of the last build or check it failed.
    """
    reason = bench.source_fault(failed)
    left = {patch: _not_compiled(patch, reason) for patch, _ in inside} | {one.patch: one for one in unfit}
    kept: tuple[_Shipped, ...] = ()
    built = False
    for own in bench.request.shipped:
        tried = (*kept, own)
        if tried == inside:
            continue
        built = False
        if misfit := bench.lay_shipped(tried):
            left[own[0]] = misfit[-1]
            continue
        if bench.lay_users() is not None:
            continue  # a user's patch needs one of ours that is not in this set, so nothing new is learned here
        done = bench.compile()
        if done.ok:
            kept, built = tried, True
            continue
        left[own[0]] = _not_compiled(own[0], bench.source_fault(done))
        failed = done
    if not built:
        _build_kept(bench, kept, failed)
    return tuple(left[own[0]] for own in bench.request.shipped if own not in kept)


def _build_kept(bench: _Bench, kept: tuple[_Shipped, ...], failed: CliResult) -> None:
    """Build with the package's patches ``kept`` only; ``failed`` is the build to report when that cannot be tried."""
    bench.lay_shipped(kept)
    if (misfit := bench.lay_users()) is not None:
        own = ", ".join(one[0].name for one in bench.request.shipped if one not in kept)
        raise KrtBuildError(f"{bench.failure(failed)}\nwithout kicad-skill's own {own} it cannot be tried: {misfit}")
    done = bench.compile()
    if not done.ok:
        raise KrtBuildError(bench.failure(done))


def _build(staging: Path, request: _Request, tools: Tools, env: Mapping[str, str]) -> KrtManifest:
    started = time.monotonic()
    fetch_source(tools.git, staging / "src", request.source)
    unfit = apply_shipped(tools.git, staging / "src", request.shipped)
    missing = {left.patch for left in unfit}
    inside = [path for patch, path in request.shipped if patch not in missing]
    apply_patches(tools.git, staging / "src", request.users, shipped=inside)
    python = _make_venv(tools, staging, python=request.python, env=env)
    left_out = _compiled(_Bench(root=staging, request=request, tools=tools, python=python, env=env), unfit)
    module = _take_module(staging)
    module_version, python_version = _module_version(python, module.parent)
    manifest = KrtManifest(
        repository=request.source.repository,
        commit=request.source.commit,
        patches=request.asked,
        left_out=left_out,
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


def provision(
    settings: KrtSettings, *, env: Mapping[str, str] = os.environ, shipped: Path = SHIPPED_PATCHES
) -> ProvisionResult:
    """The router build the settings pin: the cached one when it matches, else a fresh build.

    The package's own patches (``shipped``) are applied before the user's and are part of the build's key,
    so a release that changes one builds the router once more and leaves the older build where it is.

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
    request = _Request(
        source=settings.source(),
        shipped=patch_files(shipped),
        patches=patch_files(settings.patches_dir()),
        python=settings.python,
    )
    final = settings.cache_root() / install_key(request.source.commit, request.asked)
    found, why = find_installation(final, commit=request.source.commit, patches=request.asked)
    if found is not None:
        return ProvisionResult(installation=found, reused=True, seconds=round(time.monotonic() - started, 2))
    tools = find_build_tools(env)
    lock = build_lock(final)
    try:
        with lock:
            # another process may have published this build while this one waited for the lock
            found, why = find_installation(final, commit=request.source.commit, patches=request.asked)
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
