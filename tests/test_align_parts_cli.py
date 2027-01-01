"""``board align-parts`` and ``board_align_parts`` as a user meets them: options, fields, exit codes and printed lines.

What the operation decides is tested in ``test_align_parts.py``; here its answers are printed, and the two front ends
are held against each other. Some runs go through the real engine, from the command line to the written board.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from typing import TYPE_CHECKING, Any

import click
import pytest
from click.testing import CliRunner
from krt_fixtures import cargo_missing, fake_build
from mcp_helpers import ToolCall, mcp_session
from role_fixtures import pad, part, track
from test_align_parts import LITTLE, LONG_STAIR, Bench, MakeBench, bench, failed_board, finished_board, two_layers
from test_align_search import NO_PAIR, ONE_PAIR, STAIR, TWO_PAIRS

from kicad_skill.adapters.cli.output import OutputMode, render
from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.mcp_server.server import build_server
from kicad_skill.adapters.operations.align_finish import FinishedBoard, FinishStep, SilkOverlap
from kicad_skill.adapters.operations.align_parts import align_board_parts
from kicad_skill.adapters.operations.align_report import AlignPartsData, FiguresData, PlugData
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.routing_inputs import AlignPartsInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.edge_gaps import EdgeGap
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.row_judge import WORTH_PERCENT

if TYPE_CHECKING:
    from pathlib import Path

    from click.testing import Result

    from kicad_skill.adapters.krt.settings import KrtSettings

__all__ = ["bench"]  # the fixture

_PRINTED = (
    '\t(gr_text "IN" (at 5 30) (layer "F.SilkS") (uuid "x1"))',
    '\t(group "kicad_skill:texts" (uuid "g") (members "x1"))',
)


def _command() -> click.Command:
    context = click.Context(cli)
    group = cli.get_command(context, "board")
    assert isinstance(group, click.Group)
    command = group.get_command(context, "align-parts")
    assert command is not None
    return command


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(cli, ["board", "align-parts", *args], obj=build_testing)


def _written(tmp_path: Path, *items: str) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(two_layers(*items), encoding="utf-8", newline="")
    return pcb


class TestTheTwoFrontEnds:
    def test_every_field_is_an_option_with_the_same_default(self) -> None:
        options = {one.name: one for one in _command().params if isinstance(one, click.Option)}
        apart = {"force", "json_out", "json_bare"}
        assert set(options) - apart == set(AlignPartsInput.model_fields)
        shown = {name: value for name, value in AlignPartsInput() if value}  # an empty one has no default to show
        assert {name: options[name].default for name in shown} == shown
        # empty as well, and yet a default that decides: without a number the table of the types holds
        assert (options["plug_room"].default, AlignPartsInput().plug_room) == (None, None)

    @pytest.mark.parametrize(
        ("options", "field", "asked"),
        [((), {}, None), ((), {"plug_room": None}, None), (("--plug-room", "2"), {"plug_room": 2}, 2.0)],
        ids=["left out", "null", "a number"],
    )
    def test_without_a_number_for_the_plug_room_both_take_the_one_of_each_type(
        self, tmp_path: Path, options: tuple[str, ...], field: dict[str, float | None], asked: float | None
    ) -> None:
        """One part alone makes no row, so the answer comes before anything is searched."""
        pcb = _written(tmp_path, *STAIR)
        fixed = [one.reference for one in read_board(pcb.read_text(encoding="utf-8")).footprints][1:]
        args = [word for name in fixed for word in ("--fixed", name)]
        printed = json.loads(_invoke(str(pcb), *args, *options, "--json-bare").stdout)
        request = {"board": str(pcb), "request": {"fixed": fixed, **field}}
        _, (told,) = mcp_session([ToolCall("board_align_parts", request)], errlog=tmp_path / "mcp.err")
        assert not told.is_error, told.text
        assert (printed["plug_room_asked"], told.envelope["data"]["plug_room_asked"]) == (asked, asked)

    def test_the_tool_takes_the_same_fields(self) -> None:
        tools = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}
        schema: dict[str, Any] = tools["board_align_parts"].input_schema
        assert set(schema["properties"]) == {"board", "request", "force"}
        assert set(schema["$defs"]["AlignPartsInput"]["properties"]) == set(AlignPartsInput.model_fields)

    @pytest.mark.parametrize("text", ["5 to 20 minutes", "2.5 to 10 minutes", "10 to 60 minutes", "about a third"])
    def test_both_say_how_long_it_takes(self, text: str) -> None:
        tools = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}
        assert text in " ".join((tools["board_align_parts"].description or "").split())
        assert text in " ".join((_command().help or "").split())

    def test_the_overview_of_the_server_names_the_same_time(self) -> None:
        line = (build_server().instructions or "").split("board_align_parts puts")[1].split(";")[0]
        assert "10 to 60 minutes" in line


class TestOptions:
    @pytest.mark.parametrize(
        "args",
        [
            ("--seeds", "0"), ("--jobs", "0"), ("--finish-at-most", "13"), ("--plug-room", "10.5"),
            ("--row-gap", "nan"), ("--keep-start", "inf"),
        ],
        ids=lambda args: args[0],
    )  # fmt: skip
    def test_a_number_out_of_range_exits_2_and_names_the_option(self, tmp_path: Path, args: tuple[str, str]) -> None:
        result = _invoke(str(_written(tmp_path, *STAIR)), *args, "--json-bare")
        assert result.exit_code == 2
        assert f"{args[0]} (MCP request." in json.loads(result.stdout)["message"]

    @pytest.mark.parametrize(
        ("args", "words"),
        [
            (("--fixed", "R1", "--fixed", "R98"), "R98"),
            (("--row", "R1,R2", "--row", "R3, R99"), "no row can hold R99"),
            (
                ("--row", "R1,,R2"),
                "--row (MCP request.rows) takes two parts or more, as R1,R2,R3: number 2 has no name",
            ),
            (("--row", "R1"), "--row (MCP request.rows) takes two parts or more, as R1,R2,R3: it names one part only"),
            (("--roles", "gone.toml"), "gone.toml"),
            (("--netlist", "gone.net"), "gone.net"),
        ],
    )
    def test_each_name_reaches_the_board(self, tmp_path: Path, args: tuple[str, ...], words: str) -> None:
        result = _invoke(str(_written(tmp_path, *STAIR)), *args, "--json-bare")
        assert result.exit_code == 2
        assert words in json.loads(result.stdout)["message"]

    @pytest.mark.os_posix  # fake_build is a POSIX build
    def test_the_router_comes_from_the_configuration(self, tmp_path: Path) -> None:
        settings = fake_build(tmp_path / "krt", left_out="hunk 2 does not fit")
        pcb = _written(tmp_path, *STAIR)
        cache = f"krt.cache_dir={settings.cache_dir}"
        args = ["--set", cache, "board", "align-parts", str(pcb), "--place-only", "--json-bare"]
        result = CliRunner().invoke(cli, args, obj=build_testing)
        assert (result.exit_code, json.loads(result.stdout)["type"]) == (2, "KrtBuildError")

    def test_a_board_on_which_nothing_moves_exits_1(self, tmp_path: Path) -> None:
        fixed = [arg for n in range(1, 6) for arg in ("--fixed", f"R{n}")]
        result = _invoke(str(_written(tmp_path, *STAIR)), *fixed)
        assert result.exit_code == 1
        assert "board align-parts: no" in result.stdout
        assert "5 part(s) stay (fixed by the caller): R1, R2, R3, R4, R5" in result.stdout
        assert "not written: no part can move" in result.stdout


@pytest.fixture
def uncommitted(tmp_path: Path) -> Path:
    """A board with changes git does not know."""
    pcb = _written(tmp_path, *STAIR)
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "--", pcb.name], ["commit", "-q", "-m", "init"]):
        assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=tmp_path).returncode == 0
    pcb.write_text(pcb.read_text(encoding="utf-8") + "\n", encoding="utf-8", newline="")
    return pcb


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
class TestForce:
    """Both front ends pass on what stays and whether uncommitted changes may go; here nothing is left to move."""

    _ALL = tuple(f"R{n}" for n in range(1, 6))

    @pytest.mark.parametrize(("force", "words"), [(False, "uncommitted changes"), (True, "no part can move")])
    def test_from_the_command_line(self, uncommitted: Path, force: bool, words: str) -> None:
        fixed = [arg for name in self._ALL for arg in ("--fixed", name)]
        result = _invoke(str(uncommitted), *fixed, *(["--force"] if force else []))
        assert (result.exit_code, words in result.stdout) == (1, True), result.stdout

    def test_it_holds_until_the_write(self, uncommitted: Path) -> None:
        one = Bench(uncommitted, {0: TWO_PAIRS})
        assert one.run().answer is Answer.NO
        assert one.asked == []
        assert one.run(force=True).answer is Answer.YES

    @pytest.mark.parametrize(("force", "words"), [(False, "uncommitted changes"), (True, "no part can move")])
    def test_over_mcp(self, uncommitted: Path, force: bool, words: str) -> None:
        asked = {"board": str(uncommitted), "request": {"fixed": list(self._ALL)}, "force": force}
        told = asyncio.run(build_server().call_tool("board_align_parts", asked))
        assert words in str(told)


def test_both_front_ends_say_when_a_placement_is_worth_it() -> None:
    tools = asyncio.run(build_server().list_tools())
    texts = [
        next(tool.description or "" for tool in tools if tool.name == "board_align_parts"),
        _invoke("--help").output,
    ]
    for text in (" ".join(one.split()) for one in texts):
        assert f"at least {WORTH_PERCENT} % lower" in text
        assert "data.edge_gap" in text


class TestPrintedLines:
    def _lines(self, one: Bench, capsys: pytest.CaptureFixture[str], **asked: Any) -> str:
        render(one.run(**asked), OutputMode.TEXT)
        return capsys.readouterr().out

    @pytest.mark.parametrize("place_only", [False, True])
    def test_a_written_board_tells_what_is_left_to_do(
        self, bench: MakeBench, capsys: pytest.CaptureFixture[str], place_only: bool
    ) -> None:
        text = two_layers(*STAIR, *_PRINTED, track("OUT", (30, 30), (35, 30)))
        out = self._lines(bench(text), capsys, place_only=place_only)
        assert "board align-parts: yes" in out
        assert "figure 9 -> 5 (lower is calmer)" in out
        assert "row: R1 R4" in out
        assert "in no row: R3, no row took it" in out
        assert "names without a place: " in out
        assert ", before " in out
        assert "printed texts: the board holds texts printed by board place-texts" in out
        assert "old routing gone: 1 track(s) and 0 via(s) of 1 net(s)" in out
        assert "wrote " in out
        assert ("skipped silk overlaps" in out) is place_only
        assert ("new silk overlaps: 0" in out) is not place_only

    def test_every_name_left_and_each_overlap_once(self, bench: MakeBench, capsys: pytest.CaptureFixture[str]) -> None:
        twice = (SilkOverlap(first="text 'A'", second="line of R1"),) * 2
        one = bench(ends=lambda text, turn: finished_board(text, overlaps=twice))
        out = self._lines(one, capsys)
        assert "new silk overlaps: 2" in out
        assert out.count("text 'A' with line of R1") == 1

    def test_no_calmer_placement(self, bench: MakeBench, capsys: pytest.CaptureFixture[str]) -> None:
        out = self._lines(bench(says={0: NO_PAIR}), capsys)
        assert "board align-parts: no" in out
        assert "1 seed(s), 0 within all conditions, 0 different placement(s)" in out
        assert "not written: the board is already as calm" in out

    @pytest.mark.parametrize("gap", [EdgeGap(before=2.5, after=12.5, start=(5, 1), end=(17.5, 1)), None])
    def test_a_gap_the_edge_row_got_is_told_with_its_place(
        self, bench: MakeBench, capsys: pytest.CaptureFixture[str], gap: EdgeGap | None
    ) -> None:
        one = bench(ends=lambda text, turn: finished_board(text, edge_gap=gap))
        said = "ground vias along the edge: 12.5 mm without one from (5, 1) to (17.5, 1), 2.5 mm at the start"
        assert (said in self._lines(one, capsys)) is (gap is not None)

    def test_a_board_calm_enough_tells_the_figure_found_beside_its_own(
        self, bench: MakeBench, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out = self._lines(bench(two_layers(*LONG_STAIR), says={0: LITTLE}), capsys)
        assert "board align-parts: no" in out
        assert "seed 0, the best one: 1 part(s) moved" in out
        assert "figure 21 -> 19 (lower is calmer)" in out
        assert "not written: the board is already as calm" in out
        assert "worth it" not in out

    def test_a_written_board_says_what_made_it_worth_it(
        self, bench: MakeBench, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert "  worth it: the figure is at least 10 % lower" in self._lines(bench(), capsys)

    def test_the_reason_of_one_that_ended_stands_beside_it_when_another_was_written(
        self, bench: MakeBench, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def ends(text: str, turn: int) -> FinishedBoard:
            return failed_board(FinishStep.PRINT, "text K on pad 1 of R6") if turn == 0 else finished_board(text)

        out = self._lines(bench(says={0: ONE_PAIR, 1: TWO_PAIRS}, ends=ends), capsys)
        assert "seed 1, figure 5: ended at silk print: text K on pad 1 of R6 (silk print 1 s)" in out
        assert "seed 0, figure 7: whole (route all 1 s)" in out

    def test_the_reason_of_one_that_ended_stays_when_the_project_changed(
        self, bench: MakeBench, capsys: pytest.CaptureFixture[str]
    ) -> None:
        one = bench(says={0: ONE_PAIR, 1: TWO_PAIRS})

        def ends(text: str, turn: int) -> FinishedBoard:
            if turn == 0:
                return failed_board(FinishStep.PRINT, "text K on pad 1 of R6")
            one.pcb.with_suffix(".kicad_pro").write_text("{ }", encoding="utf-8")
            return finished_board(text)

        one.ends = ends
        out = self._lines(one, capsys)
        assert "ended at silk print: text K on pad 1 of R6" in out
        assert "not written: b.kicad_pro changed during the run" in out

    def test_every_name_without_a_place_is_listed(self, capsys: pytest.CaptureFixture[str]) -> None:
        def figures(*names: str) -> FiguresData:
            return FiguresData(
                figure=5, lines=3, more_lines=2, turned=[], uneven=[], crossings=0, airwires=1.0, empty=1.0,
                plug_room_missing=0.0, names_left=list(names),
            )  # fmt: skip

        data = AlignPartsData(
            board="b", place_only=True, standing=[], before=figures("R9"), after=figures("R1", "R2"), seed=0
        )
        render(Outcome(command="board align-parts", answer=Answer.YES, data=data), OutputMode.TEXT)
        assert "names without a place: 2, before 1: R1, R2" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("asked", "rule"),
        [
            (None, "plug room: by the type of each connector"),
            (2.5, "plug room: 2.5 mm at every connector and switch, as asked"),
        ],
    )
    def test_a_pair_without_plug_room_tells_type_and_room(
        self, capsys: pytest.CaptureFixture[str], asked: float | None, rule: str
    ) -> None:
        figures = FiguresData(
            figure=5, lines=3, more_lines=2, turned=[], uneven=[], crossings=0, airwires=1.0, empty=1.0,
            plug_room_missing=0.5, names_left=[],
        )  # fmt: skip
        pair = PlugData(first="C1", second="J2", missing=0.5, wanted=2.5, plug="J2", family="D-Sub, upright")
        still = pair.model_copy(update={"first": "J1"})
        data = AlignPartsData(
            board="b", place_only=True, standing=[], before=figures, after=figures, seed=0,
            plug_room_asked=asked, plug_room=[pair], plug_room_standing=[still],
        )  # fmt: skip
        render(Outcome(command="board align-parts", answer=Answer.YES, data=data), OutputMode.TEXT)
        out = " ".join(capsys.readouterr().out.split())
        assert rule in out
        wants = "J2 (D-Sub, upright) wants 2.5 mm there"
        assert f"0.5 mm of plug room missing between C1 and J2: move one by hand. {wants}" in out
        assert f"0.5 mm of plug room missing between J1 and J2: both parts stay. {wants}" in out

    def test_a_refused_write_is_told_once(self, bench: MakeBench, capsys: pytest.CaptureFixture[str]) -> None:
        one = bench()

        def ends(text: str, turn: int) -> FinishedBoard:
            one.pcb.write_text(two_layers(*STAIR, "\n"), encoding="utf-8")
            return finished_board(text)

        one.ends = ends
        out = self._lines(one, capsys)
        assert "board align-parts: no" in out
        assert (out.count("changed since it was read"), "not written:" in out) == (1, False)

    def test_none_finished_tells_step_and_reason_of_each(
        self, bench: MakeBench, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out = self._lines(
            bench(ends=lambda text, turn: failed_board(FinishStep.CHECK, "1 connection stays open")), capsys
        )
        assert "seed 0, figure 5: ended at drc (drc 1 s)" in out
        assert out.count("1 connection stays open") == 1
        assert "seed 0, the best one: 2 part(s) moved" in out
        assert "not written: none of the 1 placements tried could be finished" in out


@pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}")
@pytest.mark.krt
def test_the_real_engine_puts_a_stair_into_a_row(krt: KrtSettings, tmp_path: Path) -> None:
    """From the command line to the written board, placing alone: the parts come into fewer lines."""
    pcb = _written(tmp_path, *STAIR, track("OUT", (30, 30), (35, 30)))
    args = ["--set", f"krt.cache_dir={krt.cache_dir}", "board", "align-parts", str(pcb), "--place-only", "--seeds", "2"]
    result = CliRunner().invoke(cli, [*args, "--json"], obj=build_testing)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    assert data["after"]["figure"] < data["before"]["figure"] == 9
    board = read_board(pcb.read_text(encoding="utf-8"))
    assert (len(board.footprints), board.tracks) == (5, ())
    again = align_board_parts(pcb, AlignPartsInput(place_only=True, seeds=2), settings=krt, force=True)
    assert isinstance(again.data, AlignPartsData)
    assert again.data.before is not None
    assert again.data.before.figure == data["after"]["figure"]


@pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}")
@pytest.mark.krt
@pytest.mark.parametrize("x", [1, -10], ids=["over the edge", "outside"])
def test_the_real_engine_works_round_a_part_over_the_edge(krt: KrtSettings, tmp_path: Path, x: int) -> None:
    over = part("R9", x, 12, pad("1", -1, 0, "N9"), pad("2", 1, 0, "OUT"), fp_id="Lib:R")
    pcb = _written(tmp_path, *STAIR, over)
    told = align_board_parts(pcb, AlignPartsInput(place_only=True, seeds=2), settings=krt, force=True)
    assert isinstance(told.data, AlignPartsData)
    assert told.answer is Answer.YES, told.data.not_written
    assert [one.reference for one in told.data.standing] == ["R9"]
    assert "R9" not in [move.reference for move in told.data.moves]
