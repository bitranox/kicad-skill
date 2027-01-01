"""``board move`` of a part of a routed block does what ``board apply-moves`` does for a list with that one move.

The two-block board (:mod:`routed_block_fixtures`) and the stand-in router, which joins the net ``A`` of ``left`` where
R2 stands 2 mm further down. :func:`crowded_r2_board` is better with R2 there; the plain board has open nets, which the
unmoved board closes as well, so there the same move is no gain.
"""

from __future__ import annotations

import json
from itertools import product
from typing import TYPE_CHECKING, Any

import pytest
from block_fixtures import BLOCKS, grouped_part, ident, segment
from board_fixtures import needs_cli_and_footprints
from click.testing import CliRunner
from mcp_helpers import ToolCall, mcp_session
from moves_bench import MovesBench, members, moves_bench
from role_fixtures import cap, ic, netlist_file, pad
from routed_block_fixtures import crowded_r2_board, outlined_blocks_board, places, track
from text_fixtures import with_printed_texts

from kicad_skill.adapters.cli import cli
from kicad_skill.adapters.cli.route_output import routing_lines
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.operations.placement import BlockPartMoveData, move_board_footprint
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.routing_inputs import Keep, RouteAgainInput
from kicad_skill.adapters.operations.routing_results import MoveData
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove, apply_moves, as_part_move
from kicad_skill.domain.placement import FootprintMove, Pivot, PlacementError, move_footprint

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

#: R2 from (10, 14) to where ``PartMove("R2", shift=(0, 2))`` puts it.
_DOWN = FootprintMove("R2", to=(10, 16))
_SAME = {"seconds", "write", "blocks", "board"}


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    tracks = {"A": [(9, 10, 9, 12.5), (9, 12.5, 9, 16)], "B": [(36, 10, 36, 16)], "LINK": [(11, 10, 34, 10)]}
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps(tracks))
    made = moves_bench(tmp_path, monkeypatch)
    made.pcb.write_text(outlined_blocks_board(), encoding="utf-8")
    return made


def _again(bench: MovesBench, keep: Keep = Keep.BETTER) -> RouteAgainInput:
    return RouteAgainInput(keep=keep, netlist=str(netlist_file(bench.folder / "b.net", BLOCKS)))


def _move(
    bench: MovesBench, move: FootprintMove = _DOWN, keep: Keep = Keep.BETTER
) -> tuple[Outcome, BlockPartMoveData]:
    outcome = move_board_footprint(bench.pcb, move=move, again=_again(bench, keep), settings=lambda: bench.settings)
    assert isinstance(outcome.data, BlockPartMoveData), outcome.data
    return outcome, outcome.data


def _no_router() -> KrtSettings:
    raise AssertionError("the router was asked for")


def _at(text: str, reference: str) -> tuple[float, float, float]:
    part = read_board(text).footprint(reference)
    return part.position.x, part.position.y, part.angle


@pytest.mark.parametrize(
    ("board", "keep", "written"),
    [
        (crowded_r2_board(), Keep.BETTER, True),
        (outlined_blocks_board(), Keep.BETTER, False),
        (outlined_blocks_board(), Keep.ALWAYS, True),
    ],
    ids=["better", "not better", "not better, kept"],
)
def test_it_comes_to_what_apply_moves_comes_to(bench: MovesBench, board: str, keep: Keep, *, written: bool) -> None:
    bench.pcb.write_text(board, encoding="utf-8")
    applied, listed = bench.apply(PartMove("R2", shift=(0, 2), caps_along=False), keep=keep)
    by_list, runs = bench.written, len(bench.runs())
    bench.pcb.write_text(board, encoding="utf-8")
    outcome, data = _move(bench, keep=keep)
    assert data.moves.model_dump(exclude=_SAME) == listed.model_dump(exclude=_SAME)
    assert data.not_written == listed.not_written
    assert (outcome.answer, outcome.skipped) == (applied.answer, applied.skipped)
    assert (data.kept, listed.kept, len(bench.runs())) == (written, written, 2 * runs)
    assert sorted(places(bench.written).values()) == sorted(places(by_list).values())
    assert _at(bench.written, "R2") == _at(by_list, "R2") == ((10, 16, 0) if written else (10, 14, 0))


def test_a_better_one_is_written_with_the_block_routed_again(bench: MovesBench) -> None:
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    outcome = move_board_footprint(bench.pcb, move=_DOWN, again=_again(bench), settings=lambda: bench.settings)
    data = outcome.data
    assert isinstance(data, BlockPartMoveData), data
    assert (outcome.command, outcome.answer, data.not_written) == ("board move", Answer.YES, "")
    assert data.write is not None and data.write.written
    assert (data.before.y, data.after.y, _at(bench.written, "R2")) == (14, 16, (10, 16, 0))
    assert bench.cut_outs() == [["A"], ["A"]], "with the move, then without it to compare with"
    assert [block.written for block in data.moves.blocks] == [True]
    assert {ident("R1"), ident("R2")} < members(bench.written, "left")


def test_one_that_is_not_better_leaves_the_board_and_says_how_to_have_it(bench: MovesBench) -> None:
    before = bench.pcb.read_bytes()
    outcome, data = _move(bench)
    assert (outcome.answer, data.kept, data.write, bench.pcb.read_bytes()) == (Answer.NO, False, None, before)
    assert data.not_written.count("; keep always (--keep always) writes it all the same") == 1
    assert data.moves.before.told() in data.not_written
    assert data.moves.after is not None and data.moves.after.told() in data.not_written


@pytest.mark.parametrize("keep", list(Keep))
@pytest.mark.parametrize(("name", "value"), [("FAKE_KRT_FAIL", "A"), ("FAKE_KRT_LOSE", "(start 9 12.5) (end 9 16)")])
def test_a_block_lost_or_not_routed_is_never_written_nor_offered(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch, name: str, value: str, keep: Keep
) -> None:
    monkeypatch.setenv(name, value)
    before = bench.written
    outcome, data = _move(bench, keep=keep)
    assert (outcome.answer, data.kept, bench.written) == (Answer.NO, False, before)
    assert data.not_written == data.moves.not_written != ""


def test_a_place_where_the_part_does_not_fit_is_refused_and_keep_always_not_offered(bench: MovesBench) -> None:
    before = bench.written
    outcome, data = _move(bench, FootprintMove("R2", to=(10, 10)), Keep.ALWAYS)
    assert data.moves.misfits and data.not_written == data.moves.not_written != ""
    assert (outcome.answer, bench.runs(), bench.written) == (Answer.NO, [], before)


def test_a_failed_router_run_is_named_and_the_way_to_keep_the_result(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KRT_FAIL", "LINK")
    data = _move(bench)[1]
    assert data.not_written.startswith("the nets of the moved parts could not be routed again: route.py run ")
    assert data.not_written.endswith("; keep always (--keep always) writes it all the same")
    outcome, data = _move(bench, keep=Keep.ALWAYS)
    assert data.kept and "routing of the moved parts" in [entry.what for entry in outcome.skipped]


@pytest.mark.parametrize(
    ("rotate", "about", "to"),
    [
        (180, Pivot.ORIGIN, None),
        (90, Pivot.CENTRE, None),
        (90, Pivot.ORIGIN, (12.3456, 25.4321)),
        (33, Pivot.CENTRE, (12, 25)),
    ],
)
def test_the_part_ends_where_the_same_move_puts_one_outside_the_blocks(
    bench: MovesBench, rotate: float, about: Pivot, to: tuple[float, float] | None
) -> None:
    """R2's courtyard reaches further to one side, so its centre is not its origin."""
    lines = bench.written.splitlines(keepends=True)
    (at,) = [at for at, line in enumerate(lines) if '"R2"' in line]
    lines[at] = lines[at].replace("(start -2 -1) (end 2 1)", "(start -1.5 -1) (end 2.5 1)")
    bench.pcb.write_text("".join(lines), encoding="utf-8")
    centre, origin = (move_footprint(bench.written, "R2", rotate=90, about=pivot).pivot for pivot in Pivot)
    assert centre != origin, "the premise"
    move = FootprintMove("R2", to=to, rotate=rotate, about=about)
    outside = move_footprint(bench.written, "R2", to=to, rotate=rotate, about=about).after
    data = _move(bench, move, Keep.ALWAYS)[1]
    assert data.kept, data.not_written
    assert _at(bench.written, "R2") == pytest.approx((outside.x, outside.y, outside.angle), abs=1e-6)
    assert (data.after.x, data.after.y, data.after.angle) == (outside.x, outside.y, outside.angle)


def test_the_entry_of_a_list_places_every_item_of_the_part_as_the_move_does() -> None:
    """The courtyard's centre and the origin are two points, so what the part turns about shows."""
    part = grouped_part("U7", 30.1234, 30.4321, pad("1", 1, 0.5, "N"), pad("2", 3, 2, "M"))
    text = outlined_blocks_board(part.replace("(start -2 -1) (end 2 1)", "(start -1 -1) (end 5 3)"))
    centre, origin = (move_footprint(text, "U7", rotate=90, about=about).pivot for about in Pivot)
    assert centre != origin, "the premise"
    for rotate, about, to in product((0, 90, 180, 33, -47.5), Pivot, (None, (25.234567, 26.765433))):
        if rotate or to:
            alone = move_footprint(text, "U7", to=to, rotate=rotate, about=about)
            entry, asked = as_part_move(text, FootprintMove("U7", to=to, rotate=rotate, about=about))
            assert apply_moves(text, [entry], caps={}).text == alone.text, (rotate, about, to)
            assert asked == alone


def test_a_part_already_there_is_refused_before_the_router(bench: MovesBench) -> None:
    before = bench.written
    with pytest.raises(InputError, match="the move of R2 turns and shifts nothing"):
        _move(bench, FootprintMove("R2", to=(10, 14)))
    assert (bench.runs(), bench.written) == ([], before)


def test_a_locked_part_of_a_routed_block_is_refused(bench: MovesBench) -> None:
    lines = bench.written.splitlines(keepends=True)
    locked = "".join(
        line.replace("(footprint ", "(footprint ", 1).replace('(layer "F.Cu")', '(locked yes) (layer "F.Cu")', 1)
        if f'(uuid "{ident("R2")}")' in line and "(footprint" in line
        else line
        for line in lines
    )
    assert locked != bench.written, "the premise"
    bench.pcb.write_text(locked, encoding="utf-8")
    with pytest.raises(InputError, match=r"R2.*locked"):
        _move(bench)
    assert (bench.runs(), bench.written) == ([], locked)


def test_its_capacitor_stays(bench: MovesBench) -> None:
    """U1 and its capacitor are one routed block with R7, so taking the capacitor along would be the default."""
    parts = tuple(map(ident, ("U1", "C1", "R7", "supply")))
    text = outlined_blocks_board(
        ic("U1", 20, 28).replace('(layer "F.Cu")', f'(layer "F.Cu") (uuid "{ident("U1")}")', 1),
        cap("C1", 14.5, 28, "100n").replace('(layer "F.Cu")', f'(layer "F.Cu") (uuid "{ident("C1")}")', 1),
        grouped_part("R7", 14.5, 32, pad("1", -1, 0, "+5V"), pad("2", 1, 0, "X")),
        track("supply", "+5V", (13.5, 28), (13.5, 32), locked=True),
        render_group(BoardGroup("block:cap", ident("group-cap"), parts)),
    )
    bench.pcb.write_text(text, encoding="utf-8")
    again = RouteAgainInput(keep=Keep.ALWAYS)
    move = FootprintMove("U1", to=(20, 26))
    outcome = move_board_footprint(bench.pcb, move=move, again=again, settings=lambda: bench.settings)
    assert isinstance(outcome.data, BlockPartMoveData)
    assert outcome.data.moves.moved == ["U1"]


def test_a_block_of_one_part_takes_its_copper_along(bench: MovesBench) -> None:
    alone = render_group(BoardGroup("block:alone", ident("group-alone"), (ident("U9"), ident("n"))))
    text = outlined_blocks_board(grouped_part("U9", 40, 30, pad("1", 0, 0, "N")), segment("N", "n"), alone)
    bench.pcb.write_text(text, encoding="utf-8")
    old = places(text)[ident("n")]
    again = RouteAgainInput(keep=Keep.ALWAYS)
    outcome = move_board_footprint(
        bench.pcb, move=FootprintMove("U9", to=(41, 31)), again=again, settings=lambda: bench.settings
    )
    assert outcome.answer is Answer.YES, outcome.data
    assert places(bench.written)[ident("n")] == tuple((x + 1, y + 1) for x, y in old)
    assert bench.cut_outs() == []


def test_a_board_edited_during_the_run_is_not_written_and_the_report_stays(bench: MovesBench) -> None:
    def edited_meanwhile() -> KrtSettings:
        """The board is read by now, and the router has not run."""
        bench.pcb.write_text(bench.written + "\n", encoding="utf-8")
        return bench.settings

    edited = bench.written + "\n"
    outcome = move_board_footprint(
        bench.pcb, move=_DOWN, force=True, again=_again(bench, Keep.ALWAYS), settings=edited_meanwhile
    )
    data = outcome.data
    assert isinstance(data, BlockPartMoveData) and data.write is not None
    assert (data.write.verdict, data.kept, data.not_written) == ("refuse_changed", False, data.write.reason)
    assert data.moves.after is not None and bench.runs()
    assert (outcome.answer, bench.written) == (Answer.NO, edited)


def test_a_board_opened_in_kicad_during_the_run_is_not_written(
    bench: MovesBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KRT_TOUCH", str(bench.folder / "~b.kicad_pcb.lck"))
    before = bench.written
    outcome, data = _move(bench, keep=Keep.ALWAYS)
    assert data.write is not None and data.write.verdict == "refuse_locked"
    assert (outcome.answer, data.kept, bench.written) == (Answer.NO, False, before)
    assert data.not_written == data.moves.not_written != ""


def _outside(bench: MovesBench) -> str:
    text = outlined_blocks_board(grouped_part("R9", 25, 30, pad("1", 0, 0, "N")))
    bench.pcb.write_text(text, encoding="utf-8")
    return text


def test_a_part_outside_the_blocks_moves_at_once_without_a_router_onto_whatever_is_there(bench: MovesBench) -> None:
    text = _outside(bench)
    outcome = move_board_footprint(bench.pcb, move=FootprintMove("R9", to=(10, 10)), settings=_no_router)
    assert isinstance(outcome.data, MoveData)
    assert set(outcome.data.model_dump()) == {
        *("board", "reference", "before", "after", "pivot", "about", "write"),
        "texts_note",
    }
    assert (outcome.answer, bench.runs()) == (Answer.YES, [])
    assert "routed block" not in " ".join(entry.reason for entry in outcome.skipped)
    assert bench.written == move_footprint(text, "R9", to=(10, 10)).text


def test_the_routing_options_have_no_effect_on_a_part_outside_and_it_says_so(bench: MovesBench) -> None:
    text = _outside(bench)
    again = RouteAgainInput(keep=Keep.BETTER, roles="no-such-roles.toml")
    move = FootprintMove("R9", to=(10, 10))
    outcome = move_board_footprint(bench.pcb, move=move, again=again, settings=_no_router)
    said = {entry.what: entry.reason for entry in outcome.skipped}
    why = "without effect: R9 is in no routed block, so nothing was routed again or judged"
    assert said.get("roles, keep") == why
    assert (outcome.answer, bench.written) == (Answer.YES, move_footprint(text, "R9", to=(10, 10)).text)


def test_a_part_that_is_not_there_is_refused_as_before(bench: MovesBench) -> None:
    with pytest.raises(PlacementError, match="R99"):
        move_board_footprint(bench.pcb, move=FootprintMove("R99", rotate=90), settings=_no_router)


def _cli(bench: MovesBench, *args: str) -> tuple[int, str]:
    prefix = ["--set", f"krt.cache_dir={bench.folder / 'cache'}", "board", "move", str(bench.pcb)]
    result = CliRunner().invoke(cli, [*prefix, *args], obj=build_testing)
    return result.exit_code, result.stdout


def test_the_command_tells_both_scores_and_that_the_part_stays(bench: MovesBench) -> None:
    netlist = str(netlist_file(bench.folder / "b.net", BLOCKS))
    before = bench.written
    code, out = _cli(bench, "R2", "--x", "10", "--y", "16", "--netlist", netlist)
    assert (code, bench.written) == (1, before)
    flat = " ".join(out.split())
    assert "R2 stays at (10, 14, 0), asked for (10, 16, 0)" in flat
    assert "->" not in flat
    for name in ("before: ", "after: ", "without the move: ", "not written: "):
        assert name in flat
    assert "--keep always" in flat


def test_the_command_writes_with_keep_always_and_reads_the_roles(bench: MovesBench) -> None:
    code, out = _cli(bench, "R2", "--x", "10", "--y", "16", "--keep", "always", "--json")
    assert code == 0, out
    assert json.loads(out)["data"]["kept"] and _at(bench.written, "R2") == (10, 16, 0)
    for option in ("--roles", "--netlist"):
        code, out = _cli(bench, "R2", "--rotate", "90", option, str(bench.folder / "missing"), "--json")
        assert code == 2 and "missing" in out, option


def test_a_broken_router_configuration_does_not_stop_a_part_outside(bench: MovesBench) -> None:
    _outside(bench)
    args = ["--set", "krt.no_such_key=1", "board", "move", str(bench.pcb)]
    outside = CliRunner().invoke(cli, [*args, "R9", "--rotate", "90"], obj=build_testing)
    assert outside.exit_code == 0, outside.output
    inside = CliRunner().invoke(cli, [*args, "R2", "--rotate", "90"], obj=build_testing)
    assert inside.exit_code == 2 and "no_such_key" in inside.output


def test_the_tool_does_the_same(bench: MovesBench) -> None:
    netlist = str(netlist_file(bench.folder / "b.net", BLOCKS))
    before = bench.written
    base: dict[str, Any] = {"reference": "R2", "x": 10, "y": 16}
    moves = [
        {**base, "netlist": netlist},
        {**base, "roles": str(bench.folder / "missing.toml")},
        {**base, "keep": "always", "netlist": netlist},
    ]
    calls = [ToolCall("footprint_move", {"board": str(bench.pcb), "move": move}) for move in moves]
    env = {
        "KICAD_SKILL___KRT__CACHE_DIR": str(bench.folder / "cache"),
        "FAKE_KRT_TRACKS": json.dumps({"A": [(9, 10, 9, 16)]}),
        "FAKE_KRT_SAVE": str(bench.folder / "given"),
        "FAKE_KRT_LOG": str(bench.folder / "krt.log"),
    }
    _, (refused, unread, kept) = mcp_session(calls, errlog=bench.folder / "server.err", extra_env=env)
    assert not refused.is_error, refused.text
    assert (refused.envelope["answer"], refused.envelope["data"]["kept"]) == ("no", False)
    assert refused.envelope["data"]["not_written"].endswith("writes it all the same")
    assert unread.is_error and "missing.toml" in unread.text
    assert (kept.envelope["answer"], kept.envelope["data"]["kept"]) == ("yes", True), kept.text
    assert bench.written != before and _at(bench.written, "R2") == (10, 16, 0)
    assert bench.runs(), "the router of the server's configuration"


def test_force_reaches_the_write(bench: MovesBench) -> None:
    """Refused before the router without it, written with it: git holds the board and it has uncommitted changes."""

    def git(*args: str) -> None:
        config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=bench.folder).returncode == 0

    git("init", "-q")
    git("add", bench.pcb.name)
    git("commit", "-q", "-m", "board")
    bench.pcb.write_text(crowded_r2_board(), encoding="utf-8")
    refused = move_board_footprint(bench.pcb, move=_DOWN, again=_again(bench), settings=_no_router)
    assert (refused.answer, bench.runs()) == (Answer.NO, [])
    done = move_board_footprint(bench.pcb, move=_DOWN, force=True, again=_again(bench), settings=lambda: bench.settings)
    assert done.answer is Answer.YES, done.data


@pytest.mark.parametrize("printed", [True, False])
def test_the_plain_answer_tells_of_printed_texts(bench: MovesBench, printed: bool) -> None:
    if printed:
        bench.pcb.write_text(with_printed_texts(bench.written), encoding="utf-8")
    _, data = _move(bench, keep=Keep.ALWAYS)
    assert data.kept
    lines = routing_lines(data, write_lines=lambda write: [write.path]) or []
    assert [line.startswith("printed texts: the board holds texts") for line in lines[-1:]] == [printed]
