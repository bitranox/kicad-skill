"""``board judge-moves`` on an unrouted copy: judged by the placement key, written only when better, no KiCad needed.

Boards are role_fixtures' 50 x 40 mm rectangle with 4 x 2 mm courtyards; a move list goes through the same
``moves_file`` and ``moves_request`` the CLI reads it with. The routed branch, which needs kicad-cli, is in
``test_board_judge_kicad.py``; a KiCad lock refuses either branch before anything is routed, so both are here.
"""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from role_fixtures import board, cap, ic, netlist_file, pad, part, track

from kicad_skill.adapters.cli.output import JOURNAL_VARIABLE
from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesRequest, moves_file, moves_request
from kicad_skill.adapters.operations.llm_runner import read_journal
from kicad_skill.adapters.operations.placement_review import journal_calls
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.routing_inputs import BlockMoveInput, Keep, PartMoveInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

#: Net A from R1 (10, 10) to R2 (30, 30) crosses net SIG from R3 (10, 30) to R4 (30, 10).
CROSSED = (
    part("R1", 10, 10, pad("1", 0, 0, "A")),
    part("R2", 30, 30, pad("1", 0, 0, "A")),
    part("R3", 10, 30, pad("1", 0, 0, "SIG")),
    part("R4", 30, 10, pad("1", 0, 0, "SIG")),
)
#: R2 to (20, 10): net A then runs along y = 10 and no longer crosses SIG.
UNCROSS = [{"reference": "R2", "shift": [-10, -20]}]


def _copy(tmp_path: Path, *items: str) -> Path:
    path = tmp_path / "copy.kicad_pcb"
    path.write_text(board(*items), encoding="utf-8")
    return path


def _request(tmp_path: Path, moves: object, *, roles: Path | None = None, netlist: Path | None = None) -> MovesRequest:
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps(moves), encoding="utf-8")
    named = {"roles": str(roles) if roles else None, "netlist": str(netlist) if netlist else None}
    return moves_request(moves_file(listed, **named, keep=Keep.BETTER))


def _judge(copy: Path, request: MovesRequest) -> tuple[Outcome, JudgeData]:
    outcome = judge_board_moves(copy, request, settings=KrtSettings(cache_dir=str(copy.parent / "krt")))
    assert isinstance(outcome.data, JudgeData), outcome.data
    return outcome, outcome.data


def _at(copy: Path, reference: str) -> tuple[float, float]:
    position = read_board(copy.read_text(encoding="utf-8")).footprint(reference).position
    return position.x, position.y


def test_moves_that_uncross_two_nets_are_judged_better_and_written(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    outcome, data = _judge(copy, _request(tmp_path, UNCROSS))
    assert (outcome.answer.value, data.routed, data.kept, data.moved, data.misfits) == ("yes", False, True, ["R2"], [])
    assert data.before is not None
    assert data.after is not None
    assert (data.before.crossings, data.before.airwire_mm) == (1, 56.57)
    assert (data.after.crossings, data.after.airwire_mm) == (0, 38.28)
    assert data.after.key == [0, 0, 0, 0, 38.28]
    assert data.write is not None
    assert data.moves is None
    assert _at(copy, "R2") == (20.0, 10.0)


def test_the_moves_are_reported_as_the_call_named_them_for_the_review_to_take_from_the_journal(
    tmp_path: Path,
) -> None:
    moves = [{"reference": "R2", "shift": [-10, -20], "rotate": 90, "caps_along": False}]
    _, data = _judge(_copy(tmp_path, *CROSSED), _request(tmp_path, moves))
    assert data.requested == [PartMoveInput(reference="R2", shift=(-10.0, -20.0), rotate=90.0, caps_along=False)]


#: The netlist's blocks: R2 (30, 30) and R4 (30, 10) are ``right``. Their courtyards span y 9..31 about (30, 20), so a
#: half turn of the block swaps them, and both nets then run straight across without crossing.
SIDES = {"R1": "left", "R2": "right", "R3": "left", "R4": "right"}


def test_a_block_the_netlist_names_turns_as_one_group_and_is_reported_by_its_name(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    netlist = netlist_file(tmp_path / "copy.net", SIDES)
    outcome, data = _judge(copy, _request(tmp_path, [{"block": "right", "rotate": 180}], netlist=netlist))
    assert (outcome.answer.value, data.kept, data.moved, data.misfits) == ("yes", True, ["R2", "R4"], [])
    assert data.after is not None
    assert (data.after.crossings, data.after.airwire_mm) == (0, 40.0)
    assert (_at(copy, "R2"), _at(copy, "R4")) == ((30.0, 10.0), (30.0, 30.0))
    assert data.requested == [BlockMoveInput(block="right", rotate=180.0)]


def test_a_block_given_as_its_parts_needs_no_roles_and_is_reported_as_listed(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    _, data = _judge(copy, _request(tmp_path, [{"parts": ["R4", "R2"], "rotate": 180}]))
    assert (data.kept, data.moved) == (True, ["R4", "R2"])
    assert (_at(copy, "R2"), _at(copy, "R4")) == ((30.0, 10.0), (30.0, 30.0))
    assert data.requested == [BlockMoveInput(parts=("R4", "R2"), rotate=180.0)]


@pytest.mark.parametrize(
    ("blocks", "problem"),
    [
        (SIDES, "the board has no block 'middle'; its blocks are left, right"),
        (None, "the board names no blocks"),
    ],
    ids=["unknown-name", "no-blocks"],
)
def test_a_block_the_roles_do_not_name_is_refused_as_input_and_nothing_is_written(
    tmp_path: Path, blocks: dict[str, str] | None, problem: str
) -> None:
    copy = _copy(tmp_path, *CROSSED)
    before = copy.read_bytes()
    netlist = None if blocks is None else netlist_file(tmp_path / "copy.net", blocks)
    request = _request(tmp_path, [{"block": "middle", "shift": [1, 0]}], netlist=netlist)
    with pytest.raises(InputError, match=problem):
        judge_board_moves(copy, request, settings=KrtSettings(cache_dir=str(tmp_path / "krt")))
    assert copy.read_bytes() == before


def test_a_kept_block_call_reaches_the_reviews_change_list_through_the_journal_by_its_name(tmp_path: Path) -> None:
    """The review reads the agent's calls from the journal the command writes: the block stays a block there."""
    copy = _copy(tmp_path, *CROSSED)
    netlist = netlist_file(tmp_path / "copy.net", SIDES)
    assert _cli(tmp_path, copy, [{"block": "right", "rotate": 180}], "--netlist", str(netlist)) == 0
    envelopes = read_journal(tmp_path / "journal.jsonl", commands=("board judge-moves",))
    calls = journal_calls(envelopes, copy.resolve())
    assert calls.kept == (ChangeCall(moves=(BlockMoveInput(block="right", rotate=180.0),)),)
    assert '"parts"' not in encode_changes(calls.kept).decode("utf-8"), "a block by name is written by its name"


def test_a_key_equal_to_the_one_before_is_not_better_and_nothing_is_written(tmp_path: Path) -> None:
    """A board whose only net is ground: grounds are left out of the airwires, so moving a part changes no field."""
    copy = _copy(tmp_path, part("R1", 10, 10, pad("1", 0, 0, "GND")), part("R2", 30, 30, pad("1", 0, 0, "GND")))
    before = copy.read_bytes()
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "R2", "shift": [0, -5]}]))
    assert data.before is not None
    assert data.after is not None
    assert data.after.key == data.before.key == [0, 0, 0, 0, 0.0]
    assert (outcome.answer.value, data.kept, data.write) == ("no", False, None)
    assert copy.read_bytes() == before


def test_a_move_leaving_a_part_on_another_is_refused_though_the_key_got_better(tmp_path: Path) -> None:
    """R3 overlaps R2 before and after its half-millimetre move, which shortens net A's airwire from 17 to 16.5 mm."""
    copy = _copy(
        tmp_path, part("R2", 20, 20), part("R3", 23, 20, pad("1", 0, 0, "A")), part("R4", 40, 20, pad("1", 0, 0, "A"))
    )
    before = copy.read_bytes()
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "R3", "shift": [0.5, 0]}]))
    assert data.before is not None
    assert data.after is not None
    assert data.after.key < data.before.key, "the fixture's premise: the key alone would keep the move"
    assert (outcome.answer.value, data.misfits, data.kept) == ("no", ["R3"], False)
    assert copy.read_bytes() == before


def test_the_copy_after_the_moves_is_judged_with_the_roles_it_shows_as_board_problems_would(tmp_path: Path) -> None:
    """C1 serves U1 5.6 mm away (a warning); moved next to U2 it serves U2 6.5 mm away: still one warning, longer wires.

    Judged with the roles of the board before, C1 would still serve U1, now 30 mm away, past the 10 mm at which the
    distance rule leaves a capacitor alone: the warning would vanish and the move would read as better.
    """
    copy = _copy(tmp_path, ic("U1", 10, 20), ic("U2", 35, 20), cap("C1", 16, 23, "100n"))
    before = copy.read_bytes()
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "C1", "shift": [25, 0]}]))
    assert data.before is not None
    assert data.after is not None
    assert (data.before.lint_warnings, data.after.lint_warnings) == (1, 1)
    assert (outcome.answer.value, data.kept) == ("no", False)
    assert copy.read_bytes() == before


def test_a_second_call_starts_from_the_key_the_first_one_wrote(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    _, first = _judge(copy, _request(tmp_path, UNCROSS))
    _, second = _judge(copy, _request(tmp_path, [{"reference": "R4", "shift": [0, 5]}]))
    assert first.kept
    assert second.before == first.after


def test_a_moved_parts_decoupling_cap_goes_along(tmp_path: Path) -> None:
    copy = _copy(tmp_path, ic("U1", 25, 20), cap("C1", 25, 23, "100n"))
    _, data = _judge(copy, _request(tmp_path, [{"reference": "U1", "shift": [0, -8]}]))
    assert data.moved == ["U1", "C1"]


def test_the_roles_file_reaches_the_key(tmp_path: Path) -> None:
    """R1 sticks out past the right edge; the roles file names it as overhanging on purpose."""
    roles = tmp_path / "roles.toml"
    roles.write_text('overhang = ["R1"]\n', encoding="utf-8")
    copy = _copy(tmp_path, part("R1", 49, 20), *CROSSED[1:])
    moves = [{"reference": "R2", "shift": [0, -5]}]
    _, plain = _judge(copy, _request(tmp_path, moves))
    _, given = _judge(copy, _request(tmp_path, moves, roles=roles))
    assert plain.before is not None
    assert given.before is not None
    assert (plain.before.refused, given.before.refused) == (1, 0)


def test_a_part_the_roles_file_lets_overhang_is_judged_by_the_key_once_moved_along_the_edge(tmp_path: Path) -> None:
    """R1 sticks out past the right edge on purpose; moving it nearer R2 shortens net A's airwire. The key exempts
    it from the edge, so the fit does too: the move is judged better and written, not refused as a misfit."""
    roles = tmp_path / "roles.toml"
    roles.write_text('overhang = ["R1"]\n', encoding="utf-8")
    copy = _copy(tmp_path, part("R1", 49, 20, pad("1", 0, 0, "A")), *CROSSED[1:])
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "R1", "shift": [0, 5]}], roles=roles))
    assert (data.misfits, data.kept, outcome.answer) == ([], True, Answer.YES)


def test_a_part_the_roles_file_lets_overhang_moved_wholly_off_the_board_is_a_misfit_and_not_kept(
    tmp_path: Path,
) -> None:
    """Moving R1 off the board above R2 uncrosses net A from net B, so the key alone would call it better."""
    roles = tmp_path / "roles.toml"
    roles.write_text('overhang = ["R1"]\n', encoding="utf-8")
    parts = (
        part("R1", 10, 20, pad("1", 0, 0, "A")),
        part("R2", 40, 20, pad("1", 0, 0, "A")),
        part("R3", 25, 5, pad("1", 0, 0, "B")),
        part("R4", 25, 35, pad("1", 0, 0, "B")),
    )
    copy = _copy(tmp_path, *parts)
    before = copy.read_bytes()
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "R1", "shift": [30, -30]}], roles=roles))
    assert (data.misfits, data.kept, outcome.answer) == (["R1"], False, Answer.NO)
    assert copy.read_bytes() == before


def test_the_netlist_reaches_the_key_on_both_sides(tmp_path: Path) -> None:
    """Its sheet paths put all four parts in one block, spread over the board: one lint warning before and after."""
    net = netlist_file(tmp_path / "p.net", dict.fromkeys(("R1", "R2", "R3", "R4"), "ring"))
    copy = _copy(tmp_path, *CROSSED)
    _, data = _judge(copy, _request(tmp_path, UNCROSS, netlist=net))
    assert data.before is not None
    assert data.after is not None
    assert (data.before.lint_warnings, data.after.lint_warnings) == (1, 1)


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_a_copy_with_uncommitted_changes_is_written_without_asking_for_force(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "--", copy.name], ["commit", "-q", "-m", "init"]):
        assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=tmp_path).returncode == 0
    copy.write_text(copy.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    outcome, data = _judge(copy, _request(tmp_path, UNCROSS))
    assert (outcome.answer.value, data.kept) == ("yes", True)
    assert _at(copy, "R2") == (20.0, 10.0)


@pytest.mark.parametrize("routed", [False, True], ids=["unrouted", "routed"])
def test_a_kicad_lock_on_the_copy_refuses_before_any_judging_routed_or_not(tmp_path: Path, routed: bool) -> None:
    """The move makes net A longer, so only a refusal made before judging answers with the refused write."""
    copy = _copy(tmp_path, *CROSSED, *((track("A", (10, 10), (30, 30)),) if routed else ()))
    (tmp_path / "~copy.kicad_pcb.lck").write_text('{"hostname":"lab","username":"ann"}', encoding="utf-8")
    before = copy.read_bytes()
    worse = _request(tmp_path, [{"reference": "R2", "shift": [10, 5]}])
    outcome = judge_board_moves(copy, worse, settings=KrtSettings(cache_dir=str(tmp_path)))
    assert isinstance(outcome.data, RefusedData), outcome.data
    assert (outcome.command, outcome.answer.value, outcome.data.write.verdict.value) == (
        "board judge-moves",
        "no",
        "refuse_locked",
    )
    assert copy.read_bytes() == before


def test_a_move_naming_a_part_the_copy_lacks_is_refused_as_input(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    with pytest.raises(ValueError, match="R9") as refused:
        _judge(copy, _request(tmp_path, [{"reference": "R9", "shift": [1, 0]}]))
    assert type(refused.value) is InputError, "the CLI names the refusal InputError, as for any bad input"


def _cli(tmp_path: Path, copy: Path, moves: object, *extra: str) -> int:
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps(moves), encoding="utf-8")
    env = {JOURNAL_VARIABLE: str(tmp_path / "journal.jsonl")}
    args = ["board", "judge-moves", str(copy), "--moves", str(listed), "--json", *extra]
    return CliRunner().invoke(cli, args, obj=build_testing, env=env).exit_code


def test_the_cli_exits_0_when_written_1_when_not_and_2_when_it_cannot_judge(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    assert _cli(tmp_path, copy, UNCROSS) == 0
    assert _cli(tmp_path, copy, [{"reference": "R2", "shift": [10, 20]}]) == 1
    assert _cli(tmp_path, copy, []) == 2
    assert _cli(tmp_path, tmp_path / "missing.kicad_pcb", UNCROSS) == 2
    lines = [json.loads(line) for line in (tmp_path / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(line["command"], line["answer"]) for line in lines] == [
        ("board judge-moves", "yes"),
        ("board judge-moves", "no"),
        ("board judge-moves", None),
        ("board judge-moves", None),
    ]


def test_the_cli_reads_the_roles_file_it_is_given(tmp_path: Path) -> None:
    roles = tmp_path / "roles.toml"
    roles.write_text('overhang = ["R1"]\n', encoding="utf-8")
    copy = _copy(tmp_path, part("R1", 49, 20), *CROSSED[1:])
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps([{"reference": "R2", "shift": [0, -5]}]), encoding="utf-8")
    args = ["board", "judge-moves", str(copy), "--moves", str(listed), "--roles", str(roles), "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert json.loads(result.stdout)["before"]["refused"] == 0


def test_the_cli_refuses_a_moves_file_over_its_size_cap_before_reading_the_copy(tmp_path: Path) -> None:
    listed = tmp_path / "moves.json"
    listed.write_text("[" + " " * (1 << 20) + "]", encoding="utf-8")
    args = ["board", "judge-moves", str(tmp_path / "missing.kicad_pcb"), "--moves", str(listed), "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2
    assert "is larger than 1048576 bytes" in json.loads(result.stdout)["message"]


def test_the_cli_takes_the_netlist_to_the_judge(tmp_path: Path) -> None:
    net = netlist_file(tmp_path / "p.net", dict.fromkeys(("R1", "R2", "R3", "R4"), "ring"))
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps(UNCROSS), encoding="utf-8")
    args = ["board", "judge-moves", str(_copy(tmp_path, *CROSSED)), "--moves", str(listed), "--netlist", str(net)]
    result = CliRunner().invoke(cli, [*args, "--json-bare"], obj=build_testing)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["before"]["lint_warnings"] == 1
