"""Fetching, patching and reusing a KiCadRoutingTools build, against local git repositories (no network, no cargo).

The full build (uv environment, cargo) runs in ``test_krt_route_e2e.py`` under the ``krt`` marker.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from toml_files import read_toml

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_git, run_tool
from kicad_skill.adapters.krt.provision import (
    KrtBuildError,
    apply_patches,
    build_lock,
    fetch_source,
    find_build_tools,
    find_installation,
    patch_files,
    provision,
)
from kicad_skill.adapters.krt.settings import KrtSettings, default_cache_root, krt_settings
from kicad_skill.domain.routing.krt import (
    DEFAULT_COMMIT,
    DEFAULT_REPOSITORY,
    BuiltModule,
    KrtManifest,
    KrtSource,
    KrtSourceError,
    PatchFile,
    install_key,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(repo: Path, *args: str) -> str:
    done = run_tool([find_git(), "-C", str(repo), *args], cwd=repo, env=None)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _upstream(tmp_path: Path) -> tuple[Path, str, str]:
    """A repository with two commits; returns it, the first commit (not a branch tip) and the second."""
    repo = tmp_path / "upstream"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "user.email", "t@example.org")
    _git(repo, "config", "user.name", "t")
    (repo / "route.txt").write_bytes(b"first\n")
    _git(repo, "add", "route.txt")
    _git(repo, "commit", "-q", "-m", "first")
    first = _git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    (repo / "route.txt").write_bytes(b"second\n")
    _git(repo, "commit", "-q", "-am", "second")
    return repo, first, _git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}")


def test_the_settings_default_to_upstream_at_the_pinned_release() -> None:
    settings = krt_settings({})
    assert settings.source() == KrtSource(repository=DEFAULT_REPOSITORY, commit=DEFAULT_COMMIT)
    assert settings.patches_dir() is None
    assert settings.cache_root() == default_cache_root()


def test_an_unknown_or_mistyped_setting_is_refused_by_name() -> None:
    with pytest.raises(KrtSourceError, match=r"krt\.comit: Extra inputs are not permitted"):
        krt_settings({"comit": "x"})
    with pytest.raises(KrtSourceError, match=r"krt\.python"):
        krt_settings({"python": 3.12})


def test_a_pinned_commit_is_checked_out_even_when_it_is_no_branch_tip(tmp_path: Path) -> None:
    upstream, first, _ = _upstream(tmp_path)
    checkout = tmp_path / "src"
    fetch_source(find_git(), checkout, KrtSource(repository=str(upstream), commit=first))
    assert _git(checkout, "rev-parse", "HEAD") == first
    assert (checkout / "route.txt").read_bytes() == b"first\n"


def test_a_commit_the_repository_does_not_have_fails_the_fetch(tmp_path: Path) -> None:
    upstream, _, _ = _upstream(tmp_path)
    with pytest.raises(KrtBuildError, match=r"git fetch of 0{40}"):
        fetch_source(find_git(), tmp_path / "src", KrtSource(repository=str(upstream), commit="0" * 40))


def test_patches_apply_in_name_order_and_a_bad_one_names_itself(tmp_path: Path) -> None:
    upstream, _, second = _upstream(tmp_path)
    checkout = tmp_path / "src"
    fetch_source(find_git(), checkout, KrtSource(repository=str(upstream), commit=second))
    patches = tmp_path / "patches"
    patches.mkdir()
    diff = "--- a/route.txt\n+++ b/route.txt\n@@ -1 +1 @@\n-second\n+patched\n"
    (patches / "10-change.patch").write_bytes(diff.encode())  # LF on every OS, as a patch file is
    (patches / "notes.txt").write_text("not a patch\n", encoding="utf-8")
    found = patch_files(patches)
    assert [patch.name for patch, _ in found] == ["10-change.patch"]
    assert found[0][0].sha256 == hashlib.sha256(diff.encode()).hexdigest()
    apply_patches(find_git(), checkout, [path for _, path in found])
    assert (checkout / "route.txt").read_bytes() == b"patched\n"  # no CRLF conversion on any OS
    with pytest.raises(KrtBuildError, match=r"git apply 10-change\.patch"):
        apply_patches(find_git(), checkout, [path for _, path in found])


def test_a_configured_patch_folder_that_does_not_exist_is_refused(tmp_path: Path) -> None:
    with pytest.raises(KrtSourceError, match="not a folder"):
        patch_files(tmp_path / "missing")


def _fake_build(root: Path, *, commit: str = DEFAULT_COMMIT, patches: tuple[PatchFile, ...] = ()) -> Path:
    module = root / "src" / "rust_router" / "grid_router.so"
    module.parent.mkdir(parents=True)
    module.write_bytes(b"compiled")
    python = root / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    manifest = KrtManifest(
        repository=DEFAULT_REPOSITORY,
        commit=commit,
        patches=patches,
        python_request="3.12",
        python_version="3.12.9",
        packages={},
        cargo="cargo",
        rustc="rustc",
        module=BuiltModule(
            path="src/rust_router/grid_router.so", sha256=hashlib.sha256(b"compiled").hexdigest(), version="0.24.3"
        ),
        built_at="2026-12-03T00:00:00+00:00",
        build_seconds=1.0,
    )
    (root / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    return module


@pytest.mark.os_posix
def test_a_matching_build_is_found_and_a_changed_module_is_not(tmp_path: Path) -> None:
    module = _fake_build(tmp_path)
    found, why = find_installation(tmp_path, commit=DEFAULT_COMMIT, patches=())
    assert found is not None
    assert why == ""
    assert found.route_script == tmp_path / "src" / "py_router" / "route.py"
    module.write_bytes(b"tampered")
    assert find_installation(tmp_path, commit=DEFAULT_COMMIT, patches=()) == (
        None,
        "the built module changed since the build",
    )


def test_an_interrupted_build_without_a_manifest_is_not_a_build(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    assert find_installation(tmp_path, commit=DEFAULT_COMMIT, patches=()) == (
        None,
        "the build's manifest is missing or unreadable",
    )


@pytest.mark.os_posix
def test_a_cached_build_is_reused_without_running_any_tool(tmp_path: Path) -> None:
    settings = KrtSettings(cache_dir=str(tmp_path))
    _fake_build(tmp_path / install_key(DEFAULT_COMMIT, ()))
    result = provision(settings, env={"PATH": ""})  # no git, uv or cargo to run
    assert result.reused
    assert result.installation.root == tmp_path / DEFAULT_COMMIT


def _idle_tools(folder: Path) -> Path:
    """git, uv, cargo and rustc that do nothing: a build with them fails at once, a reuse never runs them."""
    folder.mkdir()
    for name in ("git", "uv", "cargo", "rustc"):
        (folder / name).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (folder / name).chmod(0o755)
    return folder


def _wait_for(path: Path, *, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.05)


@pytest.mark.os_posix
def test_a_second_process_waits_for_the_running_build_and_reuses_it(tmp_path: Path) -> None:
    # Another process (two sessions, two xdist workers) finds no build and starts one; this one must
    # not build too, nor move the first build aside while it is used: it waits and takes that build.
    cache, started = tmp_path / "cache", tmp_path / "started"
    tools = _idle_tools(tmp_path / "bin")
    final = cache / install_key(DEFAULT_COMMIT, ())
    with build_lock(final):
        # Its own process: the lock must hold between processes. The script is a literal argv
        # element and its paths come through the environment: ruff's S603 flags a spliced argv.
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                """
import os
from pathlib import Path
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.settings import KrtSettings
Path(os.environ["PROBE_STARTED"]).touch()
settings = KrtSettings(cache_dir=os.environ["PROBE_CACHE"])
print(provision(settings, env={"PATH": os.environ["PROBE_TOOLS"]}).reused)
""",
            ],
            env={**os.environ, "PROBE_CACHE": str(cache), "PROBE_TOOLS": str(tools), "PROBE_STARTED": str(started)},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
        )
        _wait_for(started, seconds=60)
        time.sleep(1.0)  # an unlocked provision fails within milliseconds here: its git exits 1
        assert child.poll() is None, child.communicate()[1]
        _fake_build(final)
    out, err = child.communicate(timeout=60)
    assert child.returncode == 0, err
    assert out.strip() == "True"


def test_missing_build_tools_are_named_before_anything_is_built(tmp_path: Path) -> None:
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(ToolMissingError, match="git not found on PATH; install git"):
        provision(settings, env={"PATH": str(tmp_path)})
    assert not (tmp_path / "cache").exists()


@pytest.mark.os_posix
def test_cargo_missing_says_to_install_rust_with_rustup(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("git", "uv"):
        (bin_dir / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    with pytest.raises(ToolMissingError, match="cargo not found on PATH; install Rust with rustup") as caught:
        find_build_tools({"PATH": str(bin_dir)}, home=tmp_path)
    assert caught.value.tool == "cargo"


def test_the_shipped_krt_section_holds_the_settings_defaults() -> None:
    shipped = (
        Path(__file__).parents[1] / "src" / "kicad_skill" / "adapters" / "config" / "defaultconfig.d" / "50-krt.toml"
    )
    assert krt_settings(read_toml(shipped)["krt"]) == KrtSettings()
