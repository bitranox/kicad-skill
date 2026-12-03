"""Which KiCadRoutingTools build a pinned source asks for, and when a cached build may be reused, without building."""

from __future__ import annotations

import pytest

from kicad_skill.domain.routing.krt import (
    DEFAULT_COMMIT,
    BuiltModule,
    KrtManifest,
    KrtSource,
    KrtSourceError,
    PatchFile,
    cargo_package_version,
    install_key,
    module_files,
    reuse_problem,
)

COMMIT = "ecf659cb2ef255bb6d93e079eac89224492da40b"


def _manifest(**changes: object) -> KrtManifest:
    base = KrtManifest(
        repository="https://example.org/krt",
        commit=COMMIT,
        patches=(),
        python_request=">=3.10,<3.15",
        python_version="3.14.8",
        packages={"numpy": "2.5.5"},
        cargo="cargo 1.95.0",
        rustc="rustc 1.95.0",
        module=BuiltModule(path="src/rust_router/grid_router.so", sha256="ab" * 32, version="0.24.3"),
        built_at="2026-12-03T22:30:00+00:00",
        build_seconds=80.0,
    )
    return base.model_copy(update=changes)


def test_the_default_pin_is_the_commit_of_tag_v0_24_3() -> None:
    assert DEFAULT_COMMIT == COMMIT


@pytest.mark.parametrize("commit", ["ecf659c", "v0.24.3", "main", COMMIT.upper(), COMMIT + "0", ""])
def test_only_a_full_lowercase_commit_sha_is_a_pin(commit: str) -> None:
    with pytest.raises(KrtSourceError, match="40 lowercase hex"):
        KrtSource(repository="https://example.org/krt", commit=commit)


def test_a_repository_must_be_named() -> None:
    with pytest.raises(KrtSourceError, match="repository"):
        KrtSource(repository="  ", commit=COMMIT)


def test_the_install_key_is_the_commit_and_names_the_patch_set() -> None:
    plain = install_key(COMMIT, ())
    one = install_key(COMMIT, (PatchFile(name="a.patch", sha256="1" * 64),))
    other = install_key(COMMIT, (PatchFile(name="a.patch", sha256="2" * 64),))
    assert plain == COMMIT
    assert one.startswith(COMMIT + "-")
    assert len({plain, one, other}) == 3


def test_a_matching_manifest_is_reused() -> None:
    assert reuse_problem(_manifest(), commit=COMMIT, patches=(), module_sha256="ab" * 32) is None


@pytest.mark.parametrize(
    ("manifest", "patches", "module_sha256", "expected"),
    [
        (_manifest(commit="0" * 40), (), "ab" * 32, "built from commit 0000"),
        (_manifest(), (PatchFile(name="a.patch", sha256="1" * 64),), "ab" * 32, "patches differ"),
        (_manifest(), (), "cd" * 32, "built module changed"),
        (_manifest(), (), None, "built module is missing"),
    ],
)
def test_a_manifest_that_does_not_match_says_why(
    manifest: KrtManifest, patches: tuple[PatchFile, ...], module_sha256: str | None, expected: str
) -> None:
    problem = reuse_problem(manifest, commit=COMMIT, patches=patches, module_sha256=module_sha256)
    assert problem is not None
    assert expected in problem


@pytest.mark.parametrize(
    ("platform", "files"),
    [
        ("linux", ("libgrid_router.so", "grid_router.so")),
        ("darwin", ("libgrid_router.dylib", "grid_router.so")),
        ("win32", ("grid_router.dll", "grid_router.pyd")),
    ],
)
def test_the_built_library_gets_the_name_python_imports(platform: str, files: tuple[str, str]) -> None:
    assert module_files(platform) == files


def test_the_crate_version_is_read_from_the_package_table() -> None:
    text = '[package]\nname = "grid_router"\nversion = "0.24.3"\n\n[dependencies]\npyo3 = { version = "0.23" }\n'
    assert cargo_package_version(text) == "0.24.3"


def test_a_cargo_file_without_a_package_version_is_refused() -> None:
    with pytest.raises(KrtSourceError, match="no package version"):
        cargo_package_version('[dependencies]\nversion = "1"\n')
