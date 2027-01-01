"""``board redraw-tracks`` and ``board_redraw_tracks``: what they hand on, what they refuse, and that both say the same.

The engine is the stand-in of :mod:`redraw_fixtures`; a refused request never gets as far as a router.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from kicad_fixtures import needs_kicad_cli
from mcp_helpers import ToolCall, mcp_session
from redraw_fixtures import StandIn, written
from test_redraw_tracks import JOINT, LONG_WAY, TWO_GROUNDS, A, B, lines

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.composition import build_testing

if TYPE_CHECKING:
    from pathlib import Path

    from click.testing import Result

#: The engine with its options written down, beside the calls the fixture counts.
_TELLS_OPTIONS = """
_drawn = calm_draw


def calm_draw(grid, shapes, pads, nets, starts, options):
    CALLS.with_name("options.json").write_text(json.dumps(dict(options)))
    return _drawn(grid, shapes, pads, nets, starts, options)
"""

_WIDTHS = "--width (MCP request.widths) takes a number of mm from the board's least track width to 10"
_PRICES = "--via-price (MCP request.via_price) takes a number of mm from 0 to 1000"


def _redraw(board: Path, *options: str, cache: Path) -> Result:
    args = ["--set", f"krt.cache_dir={cache}", "board", "redraw-tracks", str(board), *options]
    return CliRunner().invoke(cli, args, obj=build_testing)


def _refused(tmp_path: Path, *options: str) -> str:
    """What the command says to ``options`` on a board of nets A and B, which it leaves alone; no router is built."""
    board = written(tmp_path, JOINT, *A, *B, rules={"min_track_width": 0.2})
    before, cache = board.read_bytes(), tmp_path / "cache"
    result = _redraw(board, *options, cache=cache)
    assert board.read_bytes() == before
    assert not cache.exists()
    assert result.exit_code == 2
    return " ".join(result.output.split())


@pytest.mark.parametrize("width", ["0", "-1", "inf", "nan", "50", "10.1"])
def test_a_width_out_of_range_is_refused_with_the_option_and_its_range(tmp_path: Path, width: str) -> None:
    said = _refused(tmp_path, "--width", f"A={width}")
    assert _WIDTHS in said
    assert "widths.A: " in said, "the net is named"


def test_a_width_below_the_boards_least_is_refused_with_the_option_and_both_ends(tmp_path: Path) -> None:
    said = _refused(tmp_path, "--width", "A=0.15")
    assert "the width 0.15 for A is below the board's least track width, 0.2 mm" in said
    assert "--width (MCP request.widths) takes 0.2 to 10 mm" in said


@pytest.mark.parametrize("pair", ["A", "A=", "=0.5", "A=wide", " =0.5"])
def test_a_width_that_is_no_pair_is_refused_with_the_option_and_the_form(tmp_path: Path, pair: str) -> None:
    assert f"--width takes NET=MM, such as +5V=0.6; got {pair!r}" in _refused(tmp_path, "--width", pair)


def test_two_widths_for_one_net_are_refused(tmp_path: Path) -> None:
    said = _refused(tmp_path, "--width", "A=0.5", "--width", "A=0.6")
    assert "--width names A twice" in said


@pytest.mark.parametrize(
    ("options", "words"),
    [
        (("--width", "Q=0.5"), "no pad of the board is on a net Q"),
        (("--width", "B=0.5", "--net", "A"), "net B is not drawn"),
    ],
)
def test_a_width_for_a_net_that_gets_none_is_refused_with_the_option(
    tmp_path: Path, options: tuple[str, ...], words: str
) -> None:
    said = _refused(tmp_path, *options)
    assert words in said
    assert "(--width, MCP request.widths)" in said


@pytest.mark.parametrize("price", ["-1", "nan", "inf", "1001"])
def test_a_price_out_of_range_is_refused_with_the_option_and_its_range(tmp_path: Path, price: str) -> None:
    assert _PRICES in _refused(tmp_path, "--via-price", price)


def test_an_unknown_net_is_refused_by_name(tmp_path: Path) -> None:
    assert "the board has no net Q (--net, MCP request.nets)" in _refused(tmp_path, "--net", "A", "--net", "Q")


def test_the_tool_refuses_what_the_command_refuses_in_the_same_words(tmp_path: Path) -> None:
    board = written(tmp_path, JOINT, *A, *B, rules={"min_track_width": 0.2})
    before, cache = board.read_bytes(), tmp_path / "cache"
    requests: list[tuple[dict[str, Any], str]] = [
        ({"widths": {"A": 50}}, _WIDTHS),
        ({"widths": {"A": 0}}, _WIDTHS),
        ({"widths": {"A": 0.15}}, "--width (MCP request.widths) takes 0.2 to 10 mm"),
        ({"widths": {"Q": 0.5}}, "(--width, MCP request.widths)"),
        ({"via_price": -1}, _PRICES),
        ({"via_price": 1001}, _PRICES),
        ({"nets": ["Q"]}, "the board has no net Q (--net, MCP request.nets)"),
    ]
    calls = [ToolCall("board_redraw_tracks", {"board": str(board), "request": request}) for request, _ in requests]
    env = {"KICAD_SKILL___KRT__CACHE_DIR": str(cache)}
    _, replies = mcp_session(calls, errlog=tmp_path / "server.log", extra_env=env)
    for (request, words), reply in zip(requests, replies, strict=True):
        assert words in " ".join(reply.text.split()), request
        assert reply.is_error
    assert board.read_bytes() == before
    assert not cache.exists()


@pytest.mark.os_posix
class TestWithTheEngine:
    """The stand-in build links this interpreter, which needs a POSIX symlink."""

    pytestmark = needs_kicad_cli

    def test_the_command_and_the_tool_give_the_same_data(self, tmp_path: Path) -> None:
        boards: list[Path] = []
        engines: list[StandIn] = []
        for name in ("a", "b"):
            (tmp_path / name).mkdir()
            boards.append(written(tmp_path / name, JOINT, *A, *B))
            engines.append(StandIn(tmp_path / name, boards[-1], _TELLS_OPTIONS))
        options = ["--net", "A", "--net", "B", "--width", "A=0.6", "--via-price", "30", "--json"]
        result = _redraw(boards[0], *options, cache=tmp_path / "a" / "krt")
        assert result.exit_code == 0, result.output
        request = {"nets": ["A", "B"], "widths": {"A": 0.6}, "via_price": 30}
        call = ToolCall("board_redraw_tracks", {"board": str(boards[1]), "request": request})
        env = {"KICAD_SKILL___KRT__CACHE_DIR": str(tmp_path / "b" / "krt")}
        _, (reply,) = mcp_session([call], errlog=tmp_path / "server.log", extra_env=env)
        assert not reply.is_error, reply.text
        said, told = json.loads(result.stdout), reply.envelope
        for envelope in (said, told):
            assert (envelope["ok"], envelope["command"], envelope["answer"]) == (True, "board redraw-tracks", "yes")
            assert envelope["data"]["write"]["verdict"] == "allow_with_backup"
            assert [(one["net"], one["wanted"]) for one in envelope["data"]["widths"]] == [("A", 0.6)]
            for own in ("board", "seconds", "write"):
                del envelope["data"][own]
        assert said == told
        assert lines(boards[0]) == lines(boards[1])
        for name in ("a", "b"):
            assert json.loads((tmp_path / name / "options.json").read_text(encoding="utf-8"))["via"] == 30
        assert engines[0].drawings == engines[1].drawings

    def test_a_ground_pour_that_shrank_has_a_line_of_its_own_and_is_in_the_tools_answer(self, tmp_path: Path) -> None:
        for name in ("a", "b"):
            (tmp_path / name).mkdir()
            board = written(tmp_path / name, *TWO_GROUNDS, pour=False)
            StandIn(tmp_path / name, board, LONG_WAY.format(down=28))
        board = tmp_path / "a" / board.name
        printed = _redraw(board, cache=tmp_path / "a" / "krt")
        assert printed.exit_code == 0, printed.output
        call = ToolCall("board_redraw_tracks", {"board": str(tmp_path / "b" / board.name)})
        env = {"KICAD_SKILL___KRT__CACHE_DIR": str(tmp_path / "b" / "krt")}
        _, (reply,) = mcp_session([call], errlog=tmp_path / "server.log", extra_env=env)
        assert [one["net"] for one in reply.envelope["data"]["shrunk_pours"]] == ["GNDA"]
        _, *dump, last = printed.stdout.splitlines()
        (told,) = json.loads("\n".join(dump))["shrunk_pours"]
        assert last == (
            f"warning: the ground pour of {told['net']} keeps {told['percent']:.1f}% of its area, "
            f"{told['after']:.1f} of {told['before']:.1f} mm2"
        )

    def test_only_the_nets_named_are_drawn_and_uncommitted_changes_need_force(self, tmp_path: Path) -> None:
        board = written(tmp_path, JOINT, *A, *B)
        StandIn(tmp_path, board)
        for words in (["init", "-q"], ["add", board.name]):
            assert run_git(words, cwd=tmp_path).returncode == 0
        held = _redraw(board, "--net", "A", "--json-bare", cache=tmp_path / "krt")
        assert (held.exit_code, json.loads(held.stdout)["write"]["verdict"]) == (1, "refuse_dirty")
        result = _redraw(board, "--net", "A", "--force", "--json-bare", cache=tmp_path / "krt")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["nets"] == ["A"]

    def test_the_tool_writes_over_uncommitted_changes_only_with_force(self, tmp_path: Path) -> None:
        board = written(tmp_path, JOINT, *A, *B)
        StandIn(tmp_path, board)
        for words in (["init", "-q"], ["add", board.name]):
            assert run_git(words, cwd=tmp_path).returncode == 0
        asked: dict[str, Any] = {"board": str(board), "request": {"nets": ["A"]}}
        calls = [ToolCall("board_redraw_tracks", asked), ToolCall("board_redraw_tracks", {**asked, "force": True})]
        env = {"KICAD_SKILL___KRT__CACHE_DIR": str(tmp_path / "krt")}
        _, (held, forced) = mcp_session(calls, errlog=tmp_path / "server.log", extra_env=env)
        assert (held.envelope["answer"], held.envelope["data"]["write"]["verdict"]) == ("no", "refuse_dirty")
        assert forced.envelope["answer"] == "yes"
        assert forced.envelope["data"]["nets"] == ["A"]
