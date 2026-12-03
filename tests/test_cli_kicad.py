"""The KiCad commands' contract: exit codes 0/1/2, JSON on stdout in every outcome, diagnostics on stderr.

Everything here runs without KiCad: refusals happen before kicad-cli is started, netlist files
and boards are read as text, and a missing kicad-cli is itself one of the failures under test.
The commands run through ``main``, the same path the console script takes.
"""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest
from board_fixtures import HAVE_STOCK_AXIAL, Placed, write_board
from cli_helpers import cli

from kicad_skill.adapters.kicad_cli.runner import run_git

if TYPE_CHECKING:
    from pathlib import Path

LOCK = '{"hostname":"lab","username":"ann"}'

NET = """(export (version "E")
  (components
    (comp (ref "R1") (value "10k") (footprint "R:R") (libsource (lib "Device") (part "R")))
    (comp (ref "R2") (value "4k7") (footprint "R:R") (libsource (lib "Device") (part "R"))))
  (nets
    (net (code "1") (name "A") (node (ref "R1") (pin "1")) (node (ref "R2") (pin "1")))
    (net (code "2") (name "B") (node (ref "R1") (pin "2")) (node (ref "R2") (pin "2")))))
"""


def _net(tmp_path: Path, name: str, text: str = NET) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    done = run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo)
    assert done.returncode == 0, done.stderr


def test_a_missing_kicad_cli_is_exit_2_with_a_typed_error(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-kicad-cli"))
    code, out, err = cli(capsys, "version", "--json")
    envelope = json.loads(out)
    assert code == 2
    assert envelope["ok"] is False
    assert envelope["command"] == "version"
    assert envelope["error"]["type"] == "KicadCliError"
    assert "KicadCliError" in err
    assert "Traceback" not in out + err


def test_json_bare_prints_only_type_and_message_on_failure(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, _ = cli(capsys, "erc", str(tmp_path / "missing.kicad_sch"), "--json-bare")
    assert code == 2
    assert json.loads(out) == {
        "type": "InputError",
        "message": f"schematic {tmp_path / 'missing.kicad_sch'} does not exist",
    }


@pytest.mark.parametrize(
    ("args", "kind"),
    [
        (["erc", "notes.txt"], "schematic"),
        (["drc", "notes.txt"], "board"),
        (["netlist", "same", "notes.txt", "notes.txt"], "first netlist"),
        (["jobset", "run", "notes.txt", "-f", "x.kicad_jobset"], "project"),
        (["fab", "export", "notes.txt"], "board"),
        (["jlc", "notes.txt"], "board"),
        (["bom", "notes.txt"], "BOM source"),
    ],
)
def test_a_file_that_is_not_the_expected_kicad_file_is_refused_before_anything_runs(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], kind: str
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notes.txt").write_text("not KiCad", encoding="utf-8")
    code, out, _ = cli(capsys, *args, "--json")
    envelope = json.loads(out)
    assert code == 2
    assert envelope["error"]["type"] == "InputError"
    assert envelope["error"]["message"].startswith(kind)


def test_a_usage_error_under_json_still_prints_json(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = cli(capsys, "netlist", "same", "only-one.net", "--json")
    envelope = json.loads(out)
    assert code == 2
    assert envelope["command"] == "netlist same"
    assert envelope["error"]["type"] == "MissingParameter"
    assert "Error" in err


def test_a_usage_error_without_json_prints_usage_on_stderr_only(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = cli(capsys, "erc", "--no-such-option")
    assert code == 2
    assert out == ""
    assert "no-such-option" in err


def test_save_board_without_refill_is_refused_as_kicad_cli_does(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)\n", encoding="utf-8")
    code, out, _ = cli(capsys, "drc", str(board), "--save-board", "--json")
    assert code == 2
    assert "--refill-zones" in json.loads(out)["error"]["message"]


def test_two_netlists_joining_the_same_pins_are_the_same_whatever_their_net_names(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    renamed = _net(tmp_path, "b.net", NET.replace('"A"', '"IN"').replace('"B"', '"OUT"'))
    code, out, _ = cli(capsys, "netlist", "same", str(_net(tmp_path, "a.net")), str(renamed), "--json")
    envelope = json.loads(out)
    assert code == 0
    assert envelope["answer"] == "yes"
    assert envelope["data"]["same"] is True
    assert (envelope["data"]["a_kind"], envelope["data"]["b_kind"]) == ("net", "net")


def test_a_moved_pin_makes_the_netlists_differ_and_names_the_groups(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    moved = _net(tmp_path, "b.net", NET.replace('(node (ref "R2") (pin "2"))', '(node (ref "R2") (pin "3"))'))
    code, out, _ = cli(capsys, "netlist", "same", str(_net(tmp_path, "a.net")), str(moved), "--json-bare")
    data = json.loads(out)
    assert code == 1
    assert data["only_in_a"] == [[["R1", "2"], ["R2", "2"]]]
    assert data["only_in_b"] == [[["R1", "2"], ["R2", "3"]]]


@pytest.mark.skipif(not HAVE_STOCK_AXIAL, reason="the stock footprint libraries are missing")
def test_a_board_is_compared_by_the_nets_its_pads_carry(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10), Placed("R2", 10, 30)])
    code, out, _ = cli(capsys, "netlist", "same", str(board), str(_net(tmp_path, "a.net")), "--json-bare")
    data = json.loads(out)
    assert code == 1  # the stock footprints carry no nets, the netlist joins two groups
    assert data["a_kind"] == "board"
    assert data["only_in_a"] == []
    assert len(data["only_in_b"]) == 2


def test_bom_from_a_netlist_is_written_beside_it_in_fab(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, _ = cli(capsys, "bom", str(_net(tmp_path, "a.net")), "--json")
    envelope = json.loads(out)
    assert code == 0
    assert envelope["data"]["rows"] == 2
    assert envelope["data"]["write"]["verdict"] == "allow"
    assert (tmp_path / "fab" / "a_bom.csv").is_file()


def test_a_bom_aimed_at_a_locked_design_file_is_refused_with_exit_1(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    target = tmp_path / "x.kicad_sch"
    target.write_text("(kicad_sch)\n", encoding="utf-8")
    (tmp_path / "~x.kicad_sch.lck").write_text(LOCK, encoding="utf-8")
    code, out, _ = cli(capsys, "bom", str(_net(tmp_path, "a.net")), "-o", str(target), "--force", "--json")
    envelope = json.loads(out)
    assert code == 1
    assert envelope["ok"] is True
    assert envelope["answer"] == "no"
    assert envelope["data"]["write"]["verdict"] == "refuse_locked"
    assert envelope["data"]["write"]["locks"] == [
        {"path": str(tmp_path / "~x.kicad_sch.lck"), "hostname": "lab", "username": "ann"}
    ]
    assert target.read_text(encoding="utf-8") == "(kicad_sch)\n"


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_a_dirty_tracked_design_file_is_refused_and_force_writes_it_with_a_backup(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    target = repo / "x.kicad_sch"
    target.write_text("(kicad_sch)\n", encoding="utf-8")
    _git(repo, "add", "--", "x.kicad_sch")
    _git(repo, "commit", "-q", "-m", "init")
    target.write_text("(kicad_sch edited)\n", encoding="utf-8")
    source = str(_net(tmp_path, "a.net"))
    code, out, _ = cli(capsys, "bom", source, "-o", str(target), "--json-bare")
    assert code == 1
    assert json.loads(out)["write"]["verdict"] == "refuse_dirty"
    code, out, _ = cli(capsys, "bom", source, "-o", str(target), "--force", "--json-bare")
    assert code == 0
    assert json.loads(out)["write"]["verdict"] == "allow_with_backup"
    assert (repo / "x.kicad_sch.bak").read_text(encoding="utf-8") == "(kicad_sch edited)\n"


def test_a_drc_refill_under_a_kicad_lock_is_refused_before_kicad_cli_runs(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-kicad-cli"))  # would fail with exit 2 if started
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)\n", encoding="utf-8")
    (tmp_path / "~b.kicad_pcb.lck").write_text(LOCK, encoding="utf-8")
    code, out, _ = cli(capsys, "drc", str(board), "--refill-zones", "--save-board", "--force", "--json")
    envelope = json.loads(out)
    assert code == 1
    assert envelope["command"] == "drc refill"
    assert envelope["data"]["write"]["verdict"] == "refuse_locked"


def _jobset(tmp_path: Path, *, save_board: bool) -> Path:
    job = {"type": "pcb_drc", "settings": {"refill_zones": True, "save_board": save_board}}
    path = tmp_path / "j.kicad_jobset"
    path.write_text(json.dumps({"jobs": [job], "outputs": []}), encoding="utf-8")
    return path


def test_a_jobset_that_saves_a_locked_board_is_refused_before_kicad_cli_runs(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-kicad-cli"))
    project = tmp_path / "b.kicad_pro"
    project.write_text("{}", encoding="utf-8")
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)\n", encoding="utf-8")
    (tmp_path / "~b.kicad_pro.lck").write_text(LOCK, encoding="utf-8")
    jobset = _jobset(tmp_path, save_board=True)
    code, out, _ = cli(capsys, "jobset", "run", str(project), "-f", str(jobset), "--json-bare")
    assert code == 1
    assert json.loads(out)["write"]["verdict"] == "refuse_locked"


def test_a_jobset_file_that_is_not_a_jobset_is_a_typed_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = tmp_path / "b.kicad_pro"
    project.write_text("{}", encoding="utf-8")
    jobset = tmp_path / "j.kicad_jobset"
    jobset.write_text('{"jobs": "not a list"}', encoding="utf-8")
    code, out, _ = cli(capsys, "jobset", "run", str(project), "-f", str(jobset), "--json")
    assert code == 2
    assert json.loads(out)["error"]["type"] == "JobsetError"


def test_text_output_states_the_answer_first(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, _ = cli(capsys, "netlist", "same", str(_net(tmp_path, "a.net")), str(_net(tmp_path, "b.net")))
    assert code == 0
    assert out.splitlines()[0] == "netlist same: yes"
