"""Fetching, patching and reusing a KiCadRoutingTools build, against local git repositories (no network, no cargo).

The full build (uv environment, cargo) runs in ``test_krt_route_e2e.py`` under the ``krt`` marker.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from krt_fixtures import BUILD_FAILURE_LOG, setup_router
from time_limits import HANG_GUARD
from toml_files import read_toml

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_git, run_tool
from kicad_skill.adapters.krt.provision import (
    BUILD_LOCK_TIMEOUT,
    BUILD_TIMEOUT,
    FETCH_TIMEOUT,
    INSTALL_TIMEOUT,
    SHIPPED_PATCHES,
    KrtBuildError,
    ProvisionResult,
    apply_patches,
    apply_shipped,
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
    DRAW_PATCH,
    ROWS_PATCH,
    BuiltModule,
    KrtManifest,
    KrtSource,
    KrtSourceError,
    LeftOutCause,
    PatchFile,
    install_key,
)

#: The patches every build of the default settings asks for.
SHIPPED = tuple(patch for patch, _ in patch_files(SHIPPED_PATCHES))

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


def test_a_failed_step_says_why_on_its_first_line(tmp_path: Path) -> None:
    """A one-line view of the error (pytest's short summary, a log line) still carries the tool's reason.

    git prints its messages in the system's language, so the reason is compared with the output's
    last line as the error carries it, never with git's wording.
    """
    upstream, _, second = _upstream(tmp_path)
    checkout = tmp_path / "src"
    fetch_source(find_git(), checkout, KrtSource(repository=str(upstream), commit=second))
    patch = tmp_path / "10-change.patch"
    patch.write_bytes(b"--- a/route.txt\n+++ b/route.txt\n@@ -1 +1 @@\n-first\n+patched\n")
    with pytest.raises(KrtBuildError) as caught:
        apply_patches(find_git(), checkout, [patch])
    lines = str(caught.value).splitlines()
    first = re.fullmatch(r"git apply 10-change\.patch failed \(exit \d+\): (.+)", lines[0])
    assert first is not None, lines[0]
    assert first.group(1) == lines[-1].strip()
    assert len(lines) > 1  # the output's last lines follow


def _fake_git(tmp_path: Path, script: str) -> str:
    """A shell script standing in for git, for output no real git run gives on demand."""
    fake = tmp_path / "fake-git"
    fake.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    fake.chmod(0o755)
    return str(fake)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for git")
def test_a_long_last_line_keeps_its_end_on_the_first_line(tmp_path: Path) -> None:
    """cargo ends a killed compile on one line holding the whole rustc command; its end names the signal."""
    command = "rustc " + "--flag " * 600
    git = _fake_git(
        tmp_path, f"echo 'error: could not compile' >&2; echo \"{command}(signal: 9, SIGKILL: kill)\" >&2; exit 101"
    )
    with pytest.raises(KrtBuildError) as caught:
        apply_patches(git, tmp_path, [tmp_path / "x.patch"])
    first = str(caught.value).splitlines()[0]
    assert first.startswith("git apply x.patch failed (exit 101): ...")
    assert first.endswith("(signal: 9, SIGKILL: kill)")
    assert len(first) < 300


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for git")
def test_output_without_a_final_newline_does_not_run_into_the_error_line(tmp_path: Path) -> None:
    git = _fake_git(tmp_path, "printf 'Compiling'; echo 'the reason' >&2; exit 1")
    with pytest.raises(KrtBuildError) as caught:
        apply_patches(git, tmp_path, [tmp_path / "x.patch"])
    assert str(caught.value).splitlines() == [
        "git apply x.patch failed (exit 1): the reason",
        "Compiling",
        "the reason",
    ]


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for git")
def test_a_failed_step_with_no_output_says_so(tmp_path: Path) -> None:
    git = _fake_git(tmp_path, "exit 3")
    with pytest.raises(KrtBuildError) as caught:
        apply_patches(git, tmp_path, [tmp_path / "x.patch"])
    assert str(caught.value) == "git apply x.patch failed (exit 3) with no output"


def test_a_router_setup_failing_in_a_test_run_is_logged_outside_pytests_temp_folders(tmp_path: Path) -> None:
    """The end-to-end tests' build keeps each failure's full text where pytest's cleanup does not reach."""
    log = tmp_path / "logs" / "krt-test-failures.log"
    settings = KrtSettings(commit="abc", cache_dir=str(tmp_path / "cache"))  # refused before any fetch
    for _ in range(2):
        with pytest.raises(KrtSourceError):
            setup_router(settings, log=log)
    records = log.read_text(encoding="utf-8").split("=== ")[1:]
    assert len(records) == 2
    assert f" python {sys.version.split()[0]} " in records[0]
    assert f" cache {tmp_path / 'cache'}" in records[0]
    assert "kicad_skill.domain.routing.krt.KrtSourceError: the router's commit must be a full sha" in records[0]
    assert not BUILD_FAILURE_LOG.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())


def test_a_configured_patch_folder_that_does_not_exist_is_refused(tmp_path: Path) -> None:
    with pytest.raises(KrtSourceError, match="not a folder"):
        patch_files(tmp_path / "missing")


def _patch(old: str, new: str, *, file: str = "route.txt") -> bytes:
    """A patch that turns the one line of ``file`` from ``old`` into ``new``."""
    return f"--- a/{file}\n+++ b/{file}\n@@ -1 +1 @@\n-{old}\n+{new}\n".encode()


def _patch_folder(folder: Path, **patches: bytes) -> Path:
    folder.mkdir(exist_ok=True)
    for name, text in patches.items():
        (folder / f"{name}.patch").write_bytes(text)
    return folder


def _checkout(tmp_path: Path) -> Path:
    """The second commit of a small upstream, its ``route.txt`` holding ``second``."""
    upstream, _, second = _upstream(tmp_path)
    fetch_source(find_git(), tmp_path / "src", KrtSource(repository=str(upstream), commit=second))
    return tmp_path / "src"


def test_a_shipped_patch_that_does_not_fit_is_left_out_with_gits_reason(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path)
    shipped = patch_files(_patch_folder(tmp_path / "own", a=_patch("other", "x"), b=_patch("second", "shipped")))
    left_out = apply_shipped(find_git(), checkout, shipped)
    assert [left.patch for left in left_out] == [shipped[0][0]]
    assert "route.txt" in left_out[0].reason  # git's own words are in the system's language
    assert (checkout / "route.txt").read_bytes() == b"shipped\n"


def test_a_damaged_shipped_patch_is_an_error_and_not_left_out(tmp_path: Path) -> None:
    """Left out is for a source the patch was not made for; a file git cannot read is a broken package."""
    cut = _patch("second", "shipped").rsplit(b"+", 1)[0]
    shipped = patch_files(_patch_folder(tmp_path / "own", cut=cut))
    with pytest.raises(KrtBuildError, match=r"git apply --check cut\.patch failed \(exit 128\)"):
        apply_shipped(find_git(), _checkout(tmp_path), shipped)


def test_a_users_patch_to_the_same_file_fails_naming_both(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path)
    own = patch_files(_patch_folder(tmp_path / "own", ours=_patch("second", "shipped")))
    assert apply_shipped(find_git(), checkout, own) == ()
    users = _patch_folder(tmp_path / "users", mine=_patch("second", "mine")) / "mine.patch"
    with pytest.raises(KrtBuildError) as caught:
        apply_patches(find_git(), checkout, [users], shipped=[path for _, path in own])
    first = str(caught.value).splitlines()[0]
    assert first.startswith(
        "git apply mine.patch (after kicad-skill's own ours.patch, which changes route.txt too) failed (exit 1): "
    )


def test_a_users_patch_to_another_file_fails_without_blaming_ours(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path)
    own = patch_files(_patch_folder(tmp_path / "own", ours=_patch("second", "shipped")))
    users = _patch_folder(tmp_path / "users", mine=_patch("a", "b", file="other.txt")) / "mine.patch"
    with pytest.raises(KrtBuildError, match=r"^git apply mine\.patch failed \(exit 1\): "):
        apply_patches(find_git(), checkout, [users], shipped=[path for _, path in own])


def _windows_git_home(home: Path) -> Path:
    """A home folder whose git writes CRLF into every checkout, as Git for Windows does by default.

    ``core.eol`` with the attributes file stands for a repository that marks its files as text: git then
    writes the system's line ends, whatever ``core.autocrlf`` says.
    """
    home.mkdir()
    (home / "attributes").write_text("* text=auto\n", encoding="utf-8")
    config = f"[core]\n\tautocrlf = true\n\teol = crlf\n\tattributesFile = {(home / 'attributes').as_posix()}\n"
    (home / ".gitconfig").write_text(config, encoding="utf-8")
    return home


def test_a_git_that_writes_crlf_changes_neither_the_source_nor_the_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream, _, second = _upstream(tmp_path)
    monkeypatch.setenv("HOME", str(_windows_git_home(tmp_path / "home")))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    _git(tmp_path, "clone", "-q", str(upstream), str(tmp_path / "plain"))
    assert (tmp_path / "plain" / "route.txt").read_bytes() == b"second\r\n"  # the setting works here
    checkout = tmp_path / "src"
    fetch_source(find_git(), checkout, KrtSource(repository=str(upstream), commit=second))
    assert (checkout / "route.txt").read_bytes() == b"second\n"
    shipped = patch_files(_patch_folder(tmp_path / "own", ours=_patch("second", "shipped")))
    assert apply_shipped(find_git(), checkout, shipped) == ()
    assert (checkout / "route.txt").read_bytes() == b"shipped\n"


_STAND_INS = {
    "uv": """
case "$1" in
  venv) for venv; do :; done; mkdir -p "$venv/bin"; cp "$here/router-python" "$venv/bin/python" ;;
  pip) if [ "$2" = list ]; then echo '[]'; fi ;;
esac""",
    "router-python": """echo '{"module": "0.1.0", "python": "3.12.0"}'""",
    "cargo": """
if [ "$1" = build ]; then
  echo try >> "$here/tries"
  for fault in "$here"/faults/*; do
    [ -d "$fault" ] || continue
    hit=yes
    for word in $(cat "$fault/on"); do cat ../*.txt | grep -qw "$word" || hit=no; done
    if [ "$hit" = yes ]; then cat "$fault/says" >&2; exit 101; fi
  done
  echo build >> "$here/builds"; mkdir -p "$CARGO_TARGET_DIR/release"
  for name in so dylib; do echo compiled > "$CARGO_TARGET_DIR/release/libgrid_router.$name"; done
fi""",
    "rustc": "echo 'rustc 1.0.0'",
}


#: A shipped patch after the two there are, for what only three can show.
_THIRD_PATCH = "30-third.patch"


@dataclass(frozen=True)
class _Workshop:
    """A small upstream and stand-ins for uv, cargo and rustc, so that ``provision`` runs with the real git only."""

    settings: KrtSettings
    shipped: Path
    tools: Path

    @property
    def builds(self) -> int:
        return self._lines("builds")

    @property
    def tries(self) -> int:
        """How often cargo was asked to build, a failed build included."""
        return self._lines("tries")

    def _lines(self, name: str) -> int:
        log = self.tools / name
        return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0

    def cargo_fails(self, says: str, *, on: str = "") -> None:
        """From now on cargo prints ``says`` and fails while the source's texts hold every word of ``on``.

        Without a word it always fails. Of several such faults the first one added that is met counts.
        """
        faults = self.tools / "faults"
        faults.mkdir(exist_ok=True)
        fault = faults / f"{len(list(faults.iterdir())):02}"
        fault.mkdir()
        (fault / "says").write_text(says, encoding="utf-8")
        (fault / "on").write_text(on + "\n", encoding="utf-8")

    def provision(self) -> ProvisionResult:
        path = os.pathsep.join([str(self.tools), os.environ["PATH"]])
        return provision(self.settings, env={**os.environ, "PATH": path}, shipped=self.shipped)


def _build_folders(cache: Path) -> list[Path]:
    """What a build left in ``cache``; the lock file beside the builds may stay.

    Not ``glob("*/")``: before Python 3.11 that matches files too.
    """
    return [entry for entry in cache.iterdir() if entry.is_dir()]


def _workshop(
    tmp_path: Path, *, shipped: bytes, rows: bytes | None = None, third: bytes | None = None, users: bytes | None = None
) -> _Workshop:
    upstream, _, _ = _upstream(tmp_path)
    for name, text in (("notes.txt", b"plain\n"), ("rows.txt", b"loose\n"), ("third.txt", b"two\n")):
        (upstream / name).write_bytes(text)
    (upstream / "rust_router").mkdir()
    (upstream / "rust_router" / "Cargo.toml").write_text('[package]\nversion = "0.1.0"\n', encoding="utf-8")
    _git(upstream, "add", ".")
    _git(upstream, "commit", "-q", "-m", "crate")
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, script in _STAND_INS.items():
        (tools / name).write_text(f'#!/bin/sh\nhere=$(dirname "$0")\n{script}\n', encoding="utf-8")
        (tools / name).chmod(0o755)
    settings = KrtSettings(
        repository=str(upstream),
        commit=_git(upstream, "rev-parse", "HEAD"),
        patches=str(_patch_folder(tmp_path / "users", mine=users)) if users is not None else "",
        cache_dir=str(tmp_path / "cache"),
    )
    own = tmp_path / "own"
    own.mkdir()
    for name, patch in ((DRAW_PATCH, shipped), (ROWS_PATCH, rows), (_THIRD_PATCH, third)):
        if patch is not None:
            (own / name).write_bytes(patch)
    return _Workshop(settings=settings, shipped=own, tools=tools)


@pytest.mark.os_posix
def test_a_build_has_the_shipped_patch_before_the_users(tmp_path: Path) -> None:
    built = _workshop(tmp_path, shipped=_patch("second", "shipped"), users=_patch("shipped", "mine")).provision()
    installation = built.installation
    assert (installation.root / "src" / "route.txt").read_bytes() == b"mine\n"
    assert [patch.name for patch in installation.manifest.applied] == [DRAW_PATCH, "mine.patch"]
    assert installation.drawing_problem is None


@pytest.mark.os_posix
def test_another_shipped_patch_is_another_build(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_patch("second", "shipped"))
    before = workshop.provision().installation.root
    assert workshop.provision().reused
    (workshop.shipped / DRAW_PATCH).write_bytes(_patch("second", "newer"))
    after = workshop.provision()
    assert (after.reused, workshop.builds) == (False, 2)
    assert after.installation.root != before


@pytest.mark.os_posix
def test_a_build_from_before_a_new_shipped_patch_is_not_used_any_more(tmp_path: Path) -> None:
    """What a user has after an update that brings one more engine: the old build stays, and a new one is made."""
    workshop = _workshop(tmp_path, shipped=_patch("second", "shipped"))
    before = workshop.provision().installation
    (workshop.shipped / ROWS_PATCH).write_bytes(_patch("shipped", "rows"))
    after = workshop.provision()
    assert (after.reused, workshop.builds) == (False, 2)
    assert [patch.name for patch in after.installation.manifest.applied] == [DRAW_PATCH, ROWS_PATCH]
    assert (after.installation.root / "src" / "route.txt").read_bytes() == b"rows\n"
    assert before.root != after.installation.root
    assert (before.root / "src" / "route.txt").read_bytes() == b"shipped\n"
    assert workshop.provision().reused


def test_a_build_that_lacks_a_shipped_patch_is_refused_whatever_its_folder_is_named(tmp_path: Path) -> None:
    root = tmp_path / install_key(DEFAULT_COMMIT, SHIPPED)
    _fake_build(root, patches=tuple(patch for patch in SHIPPED if patch.name != ROWS_PATCH))
    assert find_installation(root, commit=DEFAULT_COMMIT, patches=SHIPPED) == (
        None,
        "the patches differ from the ones the build was asked for",
    )


@pytest.mark.os_posix
def test_a_build_without_the_shipped_patch_is_found_again_and_still_says_why(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_patch("other", "shipped"), users=_patch("second", "mine"))
    first, again = workshop.provision(), workshop.provision()
    assert (first.reused, again.reused, workshop.builds) == (False, True, 1)
    for installation in (first.installation, again.installation):
        assert (installation.root / "src" / "route.txt").read_bytes() == b"mine\n"
        assert [patch.name for patch in installation.manifest.applied] == ["mine.patch"]
        problem = installation.drawing_problem
        assert problem is not None
        assert problem.startswith(f"{DRAW_PATCH} does not fit the router's source (")
        assert "route.txt" in problem


@pytest.mark.os_posix
def test_a_users_patch_that_does_not_fit_leaves_no_build(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_patch("second", "shipped"), users=_patch("second", "mine"))
    with pytest.raises(KrtBuildError, match=rf"^git apply mine\.patch \(after kicad-skill's own {DRAW_PATCH}"):
        workshop.provision()
    assert workshop.builds == 0


#: What cargo prints about a source with an error in it: a warning first, the error with its place, the summary.
_NOT_COMPILED = """   Compiling grid_router v0.1.0 (/x/rust_router)
warning: unused variable: `a`
 --> src/lib.rs:1:9
  |
error[E0425]: cannot find function `nope` in this scope
  --> src/engine.rs:2:39
   |
error: could not compile `grid_router` (lib) due to 1 previous error; 1 warning emitted
"""
_ITS_REASON = "error[E0425]: cannot find function `nope` in this scope, src/engine.rs:2:39"

#: A shipped patch that changes a file and adds one.
_ADDS_A_FILE = _patch("second", "shipped") + b"--- /dev/null\n+++ b/rust_router/engine.rs\n@@ -0,0 +1 @@\n+engine\n"
_USERS = _patch("plain", "mine", file="notes.txt")


@pytest.mark.os_posix
def test_a_source_that_does_not_compile_with_the_shipped_patch_is_built_without_it(tmp_path: Path) -> None:
    """A patch can fit a fork's text and not compile there; a router that builds without it must go on building."""
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, users=_USERS)
    workshop.cargo_fails(_NOT_COMPILED, on="shipped")
    installation = workshop.provision().installation
    assert workshop.tries == 2
    assert [(left.cause, left.reason) for left in installation.manifest.left_out] == [
        (LeftOutCause.DOES_NOT_COMPILE, _ITS_REASON)
    ]
    assert [patch.name for patch in installation.manifest.applied] == ["mine.patch"]


@pytest.mark.os_posix
def test_a_build_without_the_shipped_patch_holds_nothing_of_it_and_all_of_the_users(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, users=_USERS)
    workshop.cargo_fails(_NOT_COMPILED, on="shipped")
    source = workshop.provision().installation.root / "src"
    assert (source / "route.txt").read_bytes() == b"second\n"
    assert not (source / "rust_router" / "engine.rs").exists()
    assert (source / "notes.txt").read_bytes() == b"mine\n"


@pytest.mark.os_posix
def test_a_build_the_shipped_patch_broke_is_found_again_and_still_says_why(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE)
    workshop.cargo_fails(_NOT_COMPILED, on="shipped")
    first, again = workshop.provision(), workshop.provision()
    assert (first.reused, again.reused, workshop.tries) == (False, True, 2)
    for installation in (first.installation, again.installation):
        assert installation.drawing_problem == (
            f"{DRAW_PATCH} does not compile with the router's source ({_ITS_REASON})"
        )


@pytest.mark.os_posix
@pytest.mark.parametrize(
    ("users", "names"), [(None, ""), (_USERS, r" \(patched with mine\.patch\)")], ids=["ours only", "mine too"]
)
def test_a_source_that_never_compiles_is_an_error_about_the_users_patches_only(
    tmp_path: Path, users: bytes | None, names: str
) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, users=users)
    workshop.cargo_fails(_NOT_COMPILED)
    with pytest.raises(KrtBuildError, match=rf"^cargo build{names} failed \(exit 101\): ") as caught:
        workshop.provision()
    assert workshop.tries == 2
    assert DRAW_PATCH not in str(caught.value)
    assert _build_folders(tmp_path / "cache") == []


@pytest.mark.os_posix
def test_a_users_patch_that_needs_the_shipped_one_keeps_cargos_error(tmp_path: Path) -> None:
    """CONFIG.md says to write such a patch against the patched source, so it cannot be tried without ours."""
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, users=_patch("shipped", "mine"))
    workshop.cargo_fails(_NOT_COMPILED)
    with pytest.raises(KrtBuildError) as caught:
        workshop.provision()
    lines = str(caught.value).splitlines()
    assert lines[0].startswith("cargo build (patched with mine.patch) failed (exit 101): ")
    assert lines[-1].startswith(
        f"without kicad-skill's own {DRAW_PATCH} it cannot be tried: git apply mine.patch failed"
    )
    assert workshop.tries == 1


@pytest.mark.os_posix
def test_a_source_the_shipped_patch_is_not_in_is_built_once(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_patch("other", "shipped"))
    workshop.cargo_fails(_NOT_COMPILED)
    with pytest.raises(KrtBuildError, match=r"^cargo build failed \(exit 101\): "):
        workshop.provision()
    assert workshop.tries == 1


@pytest.mark.os_posix
@pytest.mark.parametrize(
    "says",
    [
        "warning: unused variable: `a`\n --> src/lib.rs:1:9\n  |\n"
        "error: failed to write /x/lib.rmeta: No space left on device (os error 28)\n\n"
        "error: could not compile `grid_router` (lib) due to 1 previous error\n",
        "error: could not compile `grid_router` (lib)\n\nCaused by:\n  process failed (signal: 9, SIGKILL: kill)\n",
        "error: failed to download from `https://static.crates.io/x`\n\nCaused by:\n  Could not resolve host\n",
        "error[E0463]: can't find crate for `std`\n --> /home/me/.cargo/registry/src/x/lib.rs:1:1\n  |\n"
        "error: could not compile `libm` (lib) due to 1 previous error\n",
    ],
    ids=["disk full", "killed", "no network", "a dependency"],
)
def test_a_failure_that_is_not_about_the_source_starts_no_second_build(tmp_path: Path, says: str) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE)
    workshop.cargo_fails(says)
    with pytest.raises(KrtBuildError, match=r"^cargo build failed \(exit 101\): ") as caught:
        workshop.provision()
    assert workshop.tries == 1
    assert DRAW_PATCH not in str(caught.value)


def _not_compiled(name: str) -> str:
    """What cargo prints about a source whose error is the missing ``name``."""
    return _NOT_COMPILED.replace("nope", name)


def _its_reason(name: str) -> str:
    return _ITS_REASON.replace("nope", name)


#: A second shipped patch, in files of its own.
_ROWS = _patch("loose", "rows", file="rows.txt") + b"--- /dev/null\n+++ b/rust_router/rows.rs\n@@ -0,0 +1 @@\n+rows\n"
_NO_COMPILE = LeftOutCause.DOES_NOT_COMPILE


def _left_out(built: ProvisionResult) -> list[tuple[str, LeftOutCause, str]]:
    return [(left.patch.name, left.cause, left.reason) for left in built.installation.manifest.left_out]


def _applied(built: ProvisionResult) -> list[str]:
    return [patch.name for patch in built.installation.manifest.applied]


@pytest.mark.os_posix
def test_two_shipped_patches_that_compile_are_one_build(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, users=_USERS)
    built = workshop.provision()
    assert workshop.tries == 1
    assert (_applied(built), _left_out(built)) == ([DRAW_PATCH, ROWS_PATCH, "mine.patch"], [])
    assert (built.installation.drawing_problem, built.installation.rows_problem) == (None, None)


@pytest.mark.os_posix
def test_a_second_shipped_patch_that_does_not_compile_leaves_the_first_in(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, users=_USERS)
    workshop.cargo_fails(_not_compiled("rows_fn"), on="rows")
    built = workshop.provision()
    assert workshop.tries == 2
    assert _left_out(built) == [(ROWS_PATCH, _NO_COMPILE, _its_reason("rows_fn"))]
    assert _applied(built) == [DRAW_PATCH, "mine.patch"]
    source = built.installation.root / "src"
    assert (source / "rust_router" / "engine.rs").exists()
    assert not (source / "rust_router" / "rows.rs").exists()
    assert (source / "notes.txt").read_bytes() == b"mine\n"


@pytest.mark.os_posix
def test_a_first_shipped_patch_that_does_not_compile_leaves_the_second_in(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, users=_USERS)
    workshop.cargo_fails(_not_compiled("draw_fn"), on="shipped")
    built = workshop.provision()
    assert workshop.tries == 3
    assert _left_out(built) == [(DRAW_PATCH, _NO_COMPILE, _its_reason("draw_fn"))]
    assert _applied(built) == [ROWS_PATCH, "mine.patch"]
    source = built.installation.root / "src"
    assert not (source / "rust_router" / "engine.rs").exists()
    assert (source / "rust_router" / "rows.rs").exists()
    assert (source / "notes.txt").read_bytes() == b"mine\n"


@pytest.mark.os_posix
def test_two_shipped_patches_that_do_not_compile_keep_a_reason_each(tmp_path: Path) -> None:
    """The most builds there are: all of them, each alone, none. The lock's wait is made for that many."""
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, users=_USERS)
    workshop.cargo_fails(_not_compiled("draw_fn"), on="shipped")
    workshop.cargo_fails(_not_compiled("rows_fn"), on="rows")
    built = workshop.provision()
    assert workshop.tries == len(SHIPPED) + 2
    assert _left_out(built) == [
        (DRAW_PATCH, _NO_COMPILE, _its_reason("draw_fn")),
        (ROWS_PATCH, _NO_COMPILE, _its_reason("rows_fn")),
    ]
    assert _applied(built) == ["mine.patch"]
    source = built.installation.root / "src"
    assert [path.name for path in (source / "rust_router").glob("*.rs")] == []
    assert (source / "notes.txt").read_bytes() == b"mine\n"


@pytest.mark.os_posix
def test_of_two_shipped_patches_that_compile_only_apart_the_first_stays(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS)
    workshop.cargo_fails(_not_compiled("twice"), on="shipped rows")
    built = workshop.provision()
    assert workshop.tries == 2
    assert _left_out(built) == [(ROWS_PATCH, _NO_COMPILE, _its_reason("twice"))]
    assert _applied(built) == [DRAW_PATCH]


@pytest.mark.os_posix
@pytest.mark.parametrize("broken", ["shipped", "rows", "both"])
def test_a_build_without_a_shipped_patch_is_found_again_with_the_same_reason_for_each(
    tmp_path: Path, broken: str
) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS)
    if broken != "rows":
        workshop.cargo_fails(_not_compiled("draw_fn"), on="shipped")
    if broken != "shipped":
        workshop.cargo_fails(_not_compiled("rows_fn"), on="rows")
    first = workshop.provision()
    tries = workshop.tries
    again = workshop.provision()
    assert (first.reused, again.reused, workshop.tries) == (False, True, tries)
    words = "does not compile with the router's source"
    drawing = None if broken == "rows" else f"{DRAW_PATCH} {words} ({_its_reason('draw_fn')})"
    rows = None if broken == "shipped" else f"{ROWS_PATCH} {words} ({_its_reason('rows_fn')})"
    for built in (first, again):
        assert (built.installation.drawing_problem, built.installation.rows_problem) == (drawing, rows)


@pytest.mark.os_posix
def test_a_source_no_shipped_patch_is_to_blame_for_is_an_error_that_names_none(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, users=_USERS)
    workshop.cargo_fails(_NOT_COMPILED)
    with pytest.raises(
        KrtBuildError, match=r"^cargo build \(patched with mine\.patch\) failed \(exit 101\): "
    ) as caught:
        workshop.provision()
    assert workshop.tries == len(SHIPPED) + 2
    assert DRAW_PATCH not in str(caught.value)
    assert ROWS_PATCH not in str(caught.value)
    assert _build_folders(tmp_path / "cache") == []


_DISK_FULL = "error: failed to write /x/lib.rmeta: No space left on device (os error 28)\n"


@pytest.mark.os_posix
@pytest.mark.parametrize(
    ("faults", "tries"),
    [
        ([("shipped rows", _NOT_COMPILED), ("shipped", _DISK_FULL)], 2),
        ([("shipped", _NOT_COMPILED), ("rows", _DISK_FULL)], 3),
        ([("shipped", _NOT_COMPILED), ("rows", _NOT_COMPILED), ("loose", _DISK_FULL)], 4),
    ],
    ids=["first alone", "second alone", "without both"],
)
def test_a_fault_that_is_not_the_sources_ends_the_judging_of_the_shipped_patches(
    tmp_path: Path, faults: list[tuple[str, str]], tries: int
) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS)
    for on, says in faults:
        workshop.cargo_fails(says, on=on)
    with pytest.raises(KrtBuildError, match=r"^cargo build failed \(exit 101\): .*No space left on device"):
        workshop.provision()
    assert workshop.tries == tries
    assert _build_folders(tmp_path / "cache") == []


@pytest.mark.os_posix
def test_a_shipped_patch_that_fits_only_without_a_broken_one_is_judged_again(tmp_path: Path) -> None:
    """Both change one line, so the second does not fit beside the first; the first does not compile."""
    workshop = _workshop(tmp_path, shipped=_patch("second", "shipped"), rows=_patch("second", "rows"))
    workshop.cargo_fails(_not_compiled("draw_fn"), on="shipped")
    built = workshop.provision()
    assert workshop.tries == 2
    assert _left_out(built) == [(DRAW_PATCH, _NO_COMPILE, _its_reason("draw_fn"))]
    assert _applied(built) == [ROWS_PATCH]


@pytest.mark.os_posix
def test_a_shipped_patch_that_fits_only_after_a_broken_one_is_left_out_without_a_build(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_patch("second", "shipped"), rows=_patch("shipped", "rows shipped"))
    workshop.cargo_fails(_not_compiled("draw_fn"), on="shipped")
    built = workshop.provision()
    assert workshop.tries == 3  # both, the first alone, none
    assert [(name, cause) for name, cause, _ in _left_out(built)] == [
        (DRAW_PATCH, _NO_COMPILE),
        (ROWS_PATCH, LeftOutCause.DOES_NOT_FIT),
    ]
    assert "route.txt" in _left_out(built)[1][2]


@pytest.mark.os_posix
@pytest.mark.parametrize(
    ("needs", "broken", "kept", "tries"),
    [
        (_patch("shipped", "shipped mine"), "rows", DRAW_PATCH, 2),
        (_patch("rows", "rows mine", file="rows.txt"), "shipped", ROWS_PATCH, 2),
    ],
    ids=["needs the first", "needs the second"],
)
def test_a_users_patch_that_needs_one_shipped_patch_is_built_with_it(
    tmp_path: Path, needs: bytes, broken: str, kept: str, tries: int
) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, users=needs)
    workshop.cargo_fails(_NOT_COMPILED, on=broken)
    built = workshop.provision()
    assert workshop.tries == tries
    assert _applied(built) == [kept, "mine.patch"]
    assert [(cause, reason) for _, cause, reason in _left_out(built)] == [(_NO_COMPILE, _ITS_REASON)]


@pytest.mark.os_posix
def test_a_users_patch_that_needs_a_broken_shipped_one_keeps_cargos_error_beside_another(tmp_path: Path) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, users=_patch("shipped", "shipped mine"))
    workshop.cargo_fails(_not_compiled("both_fn"), on="shipped rows")
    workshop.cargo_fails(_not_compiled("draw_fn"), on="shipped")
    with pytest.raises(KrtBuildError) as caught:
        workshop.provision()
    assert "draw_fn" in str(caught.value)  # the last build that could be tried, not the first
    lines = str(caught.value).splitlines()
    assert lines[0].startswith("cargo build (patched with mine.patch) failed (exit 101): ")
    assert lines[-1].startswith(
        f"without kicad-skill's own {DRAW_PATCH}, {ROWS_PATCH} it cannot be tried: git apply mine.patch failed"
    )
    assert workshop.tries == 2


@pytest.mark.os_posix
def test_the_module_is_built_from_the_patches_that_stay_when_the_last_one_judged_does_not_compile(
    tmp_path: Path,
) -> None:
    workshop = _workshop(tmp_path, shipped=_ADDS_A_FILE, rows=_ROWS, third=_patch("two", "three", file="third.txt"))
    workshop.cargo_fails(_not_compiled("rows_fn"), on="rows")
    workshop.cargo_fails(_not_compiled("third_fn"), on="three")
    built = workshop.provision()
    assert workshop.tries == 5  # all, the first, the first and the second, the first and the third, the first again
    assert _applied(built) == [DRAW_PATCH]
    source = built.installation.root / "src"
    assert (source / "route.txt").read_bytes() == b"shipped\n"
    assert (source / "third.txt").read_bytes() == b"two\n"
    assert [reason for _, _, reason in _left_out(built)] == [_its_reason("rows_fn"), _its_reason("third_fn")]


def test_a_waiting_process_outlasts_a_build_that_judges_every_shipped_patch() -> None:
    """All of them, each alone, none: a build more than there are patches, and one more. uv runs twice before that."""
    assert FETCH_TIMEOUT + 2 * INSTALL_TIMEOUT + (len(SHIPPED) + 2) * BUILD_TIMEOUT < BUILD_LOCK_TIMEOUT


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
    _fake_build(tmp_path / install_key(DEFAULT_COMMIT, SHIPPED), patches=SHIPPED)
    result = provision(settings, env={"PATH": ""})  # no git, uv or cargo to run
    assert result.reused
    assert result.installation.root == tmp_path / install_key(DEFAULT_COMMIT, SHIPPED)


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
    final = cache / install_key(DEFAULT_COMMIT, SHIPPED)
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
        _fake_build(final, patches=SHIPPED)
    out, err = child.communicate(timeout=HANG_GUARD)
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
