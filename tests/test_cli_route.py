"""``kicad-skill route ...`` and ``kicad-skill board move``: one shared operation each, JSON envelope, exit 0/1/2.

The router is the stand-in ``fake_krt_route.py`` laid out as a finished build; ``--set
krt.cache_dir=...`` points the command at it the way a user's configuration would.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from krt_fixtures import fake_build
from test_footprint_move import BOARD
from test_route_operation import routed_board_file

from kicad_skill.adapters.cli.root import cli
from kicad_skill.composition import build_testing
from kicad_skill.domain.routing.krt import DRAW_PATCH, ROWS_PATCH, LeftOutCause
from kicad_skill.domain.routing.rules import PowerNet, RouteRequestError, parse_power_net

if TYPE_CHECKING:
    from pathlib import Path


def _invoke(args: list[str], *, cache: Path | None = None) -> tuple[int, Any]:
    prefix = ["--set", f"krt.cache_dir={cache}"] if cache is not None else []
    result = CliRunner().invoke(cli, [*prefix, *args], obj=build_testing)
    return result.exit_code, json.loads(result.stdout) if result.stdout.strip().startswith("{") else result.stdout


def test_the_route_group_offers_setup_all_nets_component_and_undo() -> None:
    code, text = _invoke(["route", "--help"])
    assert code == 0
    for name in ("setup", "all", "nets", "component", "undo"):
        assert name in text


@pytest.mark.os_posix
def test_setup_reports_the_configured_build(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    fake_build(cache)
    code, envelope = _invoke(["route", "setup", "--json"], cache=cache)
    assert code == 0
    assert envelope["command"] == "route setup"
    assert envelope["data"]["reused"] is True


@pytest.mark.os_posix
@pytest.mark.parametrize(
    ("cause", "words"),
    [
        (LeftOutCause.DOES_NOT_FIT, "does not fit this source"),
        (LeftOutCause.DOES_NOT_COMPILE, "does not compile with this source"),
    ],
)
def test_setup_says_in_words_what_a_build_without_an_own_patch_cannot_do(
    tmp_path: Path, cause: LeftOutCause, words: str
) -> None:
    cache = tmp_path / "cache"
    fake_build(cache, left_out="lib.rs: no match", cause=cause)
    code, text = _invoke(["route", "setup"], cache=cache)
    assert code == 0
    assert " (reused): " in text
    for patch, lost in (
        (DRAW_PATCH, "drawing a board's tracks anew"),
        (ROWS_PATCH, "putting a board's parts into rows"),
    ):
        assert (
            f"left out: {patch} {words} (lib.rs: no match). Routing works; {lost} does not."
            " For that, use the default krt.repository and krt.commit.\n"
        ) in text


@pytest.mark.os_posix
def test_a_reroute_whose_router_run_fails_answers_no_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    fake_build(cache)
    board = routed_board_file(tmp_path / "p")
    before = board.read_bytes()
    monkeypatch.setenv("FAKE_KRT_FAIL", "--track-width")
    args = ["route", "nets", str(board), "A", "B", "--reroute", "--track-width", "0.5", "--power-net", "VCC*=0.8"]
    code, envelope = _invoke([*args, "--json"], cache=cache)
    assert (code, envelope["command"]) == (1, "route reroute")
    data = envelope["data"]
    assert [run["args"] for run in data["runs"]] == [
        ["--nets", "A", "B", "--undo"],
        [
            "--nets",
            "A",
            "B",
            "--track-width",
            "0.5",
            "--power-nets",
            "VCC*",
            "--power-nets-widths",
            "0.8",
            "--max-ripup",
            "0",
            "--escalation",
            "off",
            "--no-fix-drc-settings",
        ],
    ]
    assert data["rules"]["power_nets"] == [{"pattern": "VCC*", "width": 0.8}]
    assert board.read_bytes() == before


@pytest.mark.parametrize("command", ["all", "nets", "component"])
def test_every_route_command_offers_keep_partial(command: str) -> None:
    code, text = _invoke(["route", command, "--help"])
    assert code == 0
    assert "--keep-partial" in text


def test_a_board_open_in_kicad_is_refused_with_exit_1(tmp_path: Path) -> None:
    board = routed_board_file(tmp_path / "p")
    (board.parent / "~b.kicad_pcb.lck").write_text("{}", encoding="utf-8")
    code, envelope = _invoke(
        ["route", "undo", str(board), "U1", "--components", "--force", "--json"], cache=tmp_path / "c"
    )
    assert code == 1
    assert envelope["data"]["write"]["verdict"] == "refuse_locked"
    assert not (tmp_path / "c").exists()


def test_a_bad_rule_is_an_error_with_exit_2(tmp_path: Path) -> None:
    board = routed_board_file(tmp_path / "p")
    code, error = _invoke(["route", "all", str(board), "--power-net", "VCC", "--json-bare"], cache=tmp_path / "c")
    assert code == 2
    assert error["type"] == "RouteRequestError"


def test_a_power_net_is_written_pattern_equals_width() -> None:
    assert parse_power_net("+3V3=0.6") == PowerNet(pattern="+3V3", width=0.6)
    assert parse_power_net("A=B=1") == PowerNet(pattern="A=B", width=1.0)
    for bad in ("VCC", "VCC=", "=1", "VCC=wide"):
        with pytest.raises(RouteRequestError, match="PATTERN=WIDTH"):
            parse_power_net(bad)


def test_board_move_turns_a_part_and_reports_where_it_went(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text(BOARD, encoding="utf-8")
    code, envelope = _invoke(["board", "move", str(board), "R1", "--rotate", "90", "--json"])
    assert code == 0
    assert envelope["command"] == "board move"
    assert envelope["data"]["after"] == {"x": 11.0, "y": 21.0, "angle": 90.0}
    code, text = _invoke(["board", "move", str(board), "R1", "--x", "5", "--y", "6", "--about", "origin"])
    assert code == 0
    assert "R1: (11, 21, 90) -> (5, 6, 90)" in text


def test_board_move_without_a_move_is_an_error(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text(BOARD, encoding="utf-8")
    code, error = _invoke(["board", "move", str(board), "R1", "--x", "5", "--json-bare"])
    assert code == 2
    assert (error["type"], "x and y together" in error["message"]) == ("PlacementError", True)
