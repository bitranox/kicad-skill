"""Which KiCadRoutingTools build a pinned source asks for, and whether a cached build is that build.

KiCadRoutingTools (KRT) is built from source (design decision D9): a git repository and a commit
sha, with the package's own patches and optionally the user's. The sha is the content check, so
only a full commit sha is accepted as a pin; a tag or a branch could move. A finished build records a
:class:`KrtManifest`; a later run reuses the build only when the manifest still describes the
pin, the patches and the compiled module on disk.

Example:
    >>> source = KrtSource(repository=DEFAULT_REPOSITORY, commit=DEFAULT_COMMIT)
    >>> install_key(source.commit, ()) == DEFAULT_COMMIT
    True
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import Enum

from pydantic import BaseModel

__all__ = [
    "DEFAULT_COMMIT",
    "DEFAULT_PYTHON",
    "DEFAULT_REPOSITORY",
    "DRAW_PATCH",
    "MANIFEST_SCHEMA",
    "ROWS_PATCH",
    "BuiltModule",
    "KrtManifest",
    "KrtSource",
    "KrtSourceError",
    "LeftOutCause",
    "LeftOutPatch",
    "PatchFile",
    "cargo_package_version",
    "install_key",
    "module_files",
    "reuse_problem",
    "source_error",
]

#: KiCadRoutingTools upstream.
DEFAULT_REPOSITORY = "https://github.com/drandyhaas/KiCadRoutingTools"

#: The commit release v0.24.3 points at (the annotated tag object is 1dece2e6; this is the commit it names).
DEFAULT_COMMIT = "ecf659cb2ef255bb6d93e079eac89224492da40b"

#: The Python uv builds the router's environment with: KRT needs 3.9+ (its Rust module is abi3-py39),
#: and numpy, scipy, shapely and ortools publish wheels for these versions.
DEFAULT_PYTHON = ">=3.10,<3.15"

#: The package's own patch that adds the track drawing engine to the router's Rust core.
DRAW_PATCH = "10-calm-draw.patch"

#: The package's own patch that adds the engine that puts the parts of a board into rows.
ROWS_PATCH = "20-part-rows.patch"

#: The manifest layout this package writes; a manifest of another layout is rebuilt.
MANIFEST_SCHEMA = 1

_SHA1 = re.compile(r"[0-9a-f]{40}")

#: An error rustc places in a file of the crate itself: its headline (a longer one goes on in indented lines) and the
#: arrow to a relative path. A crate cargo downloaded has an absolute path; a full disk, a killed compiler or a
#: failed download has no arrow. A warning has an arrow too, so the arrow alone says nothing.
_SOURCE_ERROR = re.compile(
    r"^(?P<says>error(?:\[\w+\])?: .*)\n(?:[ \t]+(?!-->)\S.*\n)*[ \t]*--> (?P<place>(?!/|\\|[A-Za-z]:[\\/]).+)$",
    re.MULTILINE,
)


class KrtSourceError(ValueError):
    """A router source setting or a file read from the source is not what a pinned build needs."""


@dataclass(frozen=True)
class KrtSource:
    """Where the router's source comes from: a git repository (upstream or a fork) and a full commit sha.

    Raises:
        KrtSourceError: the repository is empty, or the commit is not 40 lowercase hex digits.
    """

    repository: str
    commit: str

    def __post_init__(self) -> None:
        if not self.repository.strip():
            raise KrtSourceError("the router's repository is empty; name a git URL or folder")
        if not _SHA1.fullmatch(self.commit):
            raise KrtSourceError(
                f"the router's commit must be a full sha (40 lowercase hex digits), got {self.commit!r}; "
                "a tag or branch name could move"
            )


class PatchFile(BaseModel, frozen=True):
    """One patch for ``git apply`` after checkout, the package's or the user's: its file name and SHA-256."""

    name: str
    sha256: str


class LeftOutCause(str, Enum):
    """Why a build is without a patch of the package: git could not apply it, or the source with it did not compile."""

    DOES_NOT_FIT = "does_not_fit"
    DOES_NOT_COMPILE = "does_not_compile"

    @property
    def words(self) -> str:
        """What is wrong between the patch and the source, for a sentence that goes on with the source."""
        return "does not fit" if self is LeftOutCause.DOES_NOT_FIT else "does not compile with"


class LeftOutPatch(BaseModel, frozen=True):
    """A patch of the package the build is without, and why; ``reason`` is git's or cargo's own."""

    patch: PatchFile
    cause: LeftOutCause
    reason: str


class BuiltModule(BaseModel, frozen=True):
    """The compiled router module: its path inside the build folder, SHA-256 and reported version."""

    path: str
    sha256: str
    version: str


class KrtManifest(BaseModel, frozen=True):
    """What one finished build is: its source, patches, Python environment, toolchain and module.

    Attributes:
        schema_version: the manifest layout, :data:`MANIFEST_SCHEMA`.
        repository: where the source was fetched from.
        commit: the commit checked out, as ``git rev-parse HEAD`` reported it.
        patches: the patches asked for, in order: the package's own, then the user's.
        left_out: those of them the build is without, each with the reason; only ever the package's own.
        python_request: the Python version uv was asked for.
        python_version: the Python the environment runs.
        packages: every package in the environment and its version.
        cargo: ``cargo --version``.
        rustc: ``rustc --version``.
        module: the compiled module.
        built_at: when the build finished (UTC, ISO 8601).
        build_seconds: how long the build took.
    """

    schema_version: int = MANIFEST_SCHEMA
    repository: str
    commit: str
    patches: tuple[PatchFile, ...]
    left_out: tuple[LeftOutPatch, ...] = ()
    python_request: str
    python_version: str
    packages: dict[str, str]
    cargo: str
    rustc: str
    module: BuiltModule
    built_at: str
    build_seconds: float

    @property
    def applied(self) -> tuple[PatchFile, ...]:
        """The patches the source was built with, in order."""
        left_out = {left.patch for left in self.left_out}
        return tuple(patch for patch in self.patches if patch not in left_out)

    @property
    def drawing_problem(self) -> str | None:
        """Why the build has no track drawing engine, or ``None`` when it has it."""
        return self._problem(DRAW_PATCH)

    @property
    def rows_problem(self) -> str | None:
        """Why the build has no engine that puts parts into rows, or ``None`` when it has it."""
        return self._problem(ROWS_PATCH)

    def _problem(self, engine: str) -> str | None:
        """Why the build is without the package's own patch named ``engine``, or ``None`` when it has it."""
        for left in self.left_out:
            if left.patch.name == engine:
                return f"{engine} {left.cause.words} the router's source ({left.reason})"
        if all(patch.name != engine for patch in self.patches):
            return f"the router was built without {engine}"
        return None


def source_error(output: str) -> str | None:
    """The first error in the router's own source that cargo's ``output`` names, with its place, or ``None``.

    ``None`` says that the build failed for a reason no other source would change.

    Example:
        >>> source_error("error[E0425]: cannot find `nope`\\n --> src/lib.rs:2:39\\n")
        'error[E0425]: cannot find `nope`, src/lib.rs:2:39'
        >>> source_error("error: failed to write lib.rmeta: No space left on device (os error 28)\\n") is None
        True
    """
    found = _SOURCE_ERROR.search(output)
    return None if found is None else f"{found['says'].strip()}, {found['place'].strip()}"


def install_key(commit: str, patches: tuple[PatchFile, ...]) -> str:
    """The cache folder name of a build: the commit, plus a digest of the patch set when there is one.

    Example:
        >>> install_key("a" * 40, (PatchFile(name="fix.patch", sha256="0" * 64),))[40:41]
        '-'
    """
    if not patches:
        return commit
    digest = hashlib.sha256("\n".join(f"{p.name}\t{p.sha256}" for p in patches).encode("utf-8")).hexdigest()
    return f"{commit}-{digest[:12]}"


def reuse_problem(
    manifest: KrtManifest, *, commit: str, patches: tuple[PatchFile, ...], module_sha256: str | None
) -> str | None:
    """Why the build ``manifest`` describes is not the one asked for, or ``None`` when it may be reused.

    Args:
        manifest: the cached build's manifest.
        commit: the pinned commit.
        patches: the patches asked for, in order.
        module_sha256: the SHA-256 of the compiled module on disk now, ``None`` when it is missing.
    """
    if manifest.schema_version != MANIFEST_SCHEMA:
        return f"manifest layout {manifest.schema_version}, expected {MANIFEST_SCHEMA}"
    if manifest.commit != commit:
        return f"built from commit {manifest.commit}, pinned {commit}"
    if manifest.patches != patches:
        return "the patches differ from the ones the build was asked for"
    if module_sha256 is None:
        return "the built module is missing"
    if module_sha256 != manifest.module.sha256:
        return "the built module changed since the build"
    return None


def module_files(platform: str) -> tuple[str, str]:
    """The library cargo writes on ``platform`` (``sys.platform``) and the name Python imports it by.

    These are the names KiCadRoutingTools' own build script uses.

    Example:
        >>> module_files("linux")
        ('libgrid_router.so', 'grid_router.so')
    """
    if platform == "win32":
        return "grid_router.dll", "grid_router.pyd"
    if platform == "darwin":
        return "libgrid_router.dylib", "grid_router.so"
    return "libgrid_router.so", "grid_router.so"


_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_VERSION = re.compile(r'^\s*version\s*=\s*"([^"]+)"')


def cargo_package_version(text: str) -> str:
    """The ``version`` of the ``[package]`` table of a ``Cargo.toml``, the one the module reports.

    Raises:
        KrtSourceError: the file has no package version.
    """
    section = ""
    for line in text.splitlines():
        if heading := _SECTION.match(line):
            section = heading[1].strip()
        elif section == "package" and (found := _VERSION.match(line)):
            return found[1]
    raise KrtSourceError("Cargo.toml has no package version")
