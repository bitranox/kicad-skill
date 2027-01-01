"""``board review-placement`` without an agent run: its brief, its fence, the calls it reads, its refusals up front.

The journal is a list of envelopes built here the way ``board judge-moves`` writes them; the runs that start an
agent are in ``test_placement_review_kicad.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from block_fixtures import BLOCKS, ident, two_blocks
from brief_helpers import board_arguments
from click.testing import CliRunner
from role_fixtures import board, netlist_file, pad, part

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.krt.router import ROUTE_TIMEOUT
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_judge import JudgeData
from kicad_skill.adapters.operations.board_moves import moves_file, moves_request
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT, RUNNER_RULES, TARGET_CHARS, JournalEnvelope
from kicad_skill.adapters.operations.placement_review import (
    ReviewRequest,
    agent_rules,
    journal_calls,
    review_brief,
    review_placement,
    review_request,
)
from kicad_skill.adapters.operations.proposal import MAX_CHANGE_CALLS, ChangeCall
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput, ReviewPlacementInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.placement_key import PlacementKey
from kicad_skill.domain.pcb.roles import RolesFileError

# Spelled as this OS spells a path: the judge records str() of a resolved Path, so Windows writes backslashes.
COPY = str(Path("/work") / "p.kicad_pcb")
R1 = PartMoveInput(reference="R1", shift=(-10.0, -10.0))
R2 = PartMoveInput(reference="R2", rotate=90.0)


def _judged(*, kept: bool, moves: tuple[PartMoveInput, ...] = (R1,), board: str = COPY) -> dict[str, object]:
    """``board judge-moves`` data for an unrouted copy, as the journal holds it."""
    key = PlacementKeyData.of(PlacementKey(0, 0, 0, 1, 10.0))
    data = JudgeData(
        board=board,
        routed=False,
        requested=list(moves),
        moved=[move.reference for move in moves],
        misfits=[],
        before=key,
        after=key,
        moves=None,
        kept=kept,
        seconds=0.1,
    )
    return data.model_dump(mode="json")


def _envelope(answer: Answer | None, data: object, *, error: object = None) -> JournalEnvelope:
    return JournalEnvelope.model_validate(
        {"command": "board judge-moves", "answer": answer, "data": data, "error": error}
    )


def test_the_brief_names_the_copy_its_roles_the_rules_page_and_the_judge_with_the_proposals_folder() -> None:
    brief = review_brief("p.kicad_pcb", roles="roles.toml", netlist=None, rules="pcb-placement.md")
    assert "kicad-skill board judge-moves p.kicad_pcb --moves proposals/<file>.json --roles roles.toml --json" in brief
    assert "kicad-skill board problems p.kicad_pcb --roles roles.toml --json" in brief
    assert "`pcb-placement.md`" in brief
    bare = review_brief("p.kicad_pcb", roles=None, netlist=None, rules="pcb-placement.md")
    assert "--roles" not in bare
    assert "roles file" not in bare
    assert "--netlist" not in bare


@pytest.mark.parametrize("name", ["my board.kicad_pcb", "it's; rm x.kicad_pcb", "-x.kicad_pcb"])
def test_each_command_of_the_brief_gives_the_boards_file_name_back_as_one_argument(name: str) -> None:
    brief = review_brief(name, roles=None, netlist=None, rules="r.md")
    assert board_arguments(brief) == {verb: Path(name) for verb in ("problems", "area", "judge-moves")}


def test_the_brief_passes_the_netlist_to_every_board_command_that_reads_roles() -> None:
    brief = review_brief("p.kicad_pcb", roles="roles.toml", netlist="p.net", rules="pcb-placement.md")
    assert "kicad-skill board problems p.kicad_pcb --roles roles.toml --netlist p.net --json" in brief
    assert "kicad-skill board area p.kicad_pcb --x X --y Y --roles roles.toml --netlist p.net --render PNG" in brief
    judge = "kicad-skill board judge-moves p.kicad_pcb --moves proposals/<file>.json --roles roles.toml --netlist p.net"
    assert judge in brief
    assert "its netlist `p.net`" in brief


def test_the_brief_shows_the_agent_a_part_move_and_a_block_by_its_name_and_by_its_parts_each_as_judge_moves_reads_it(
    tmp_path: Path,
) -> None:
    """Every JSON example in the brief is an entry ``board judge-moves`` takes, so the agent copies none it refuses."""
    brief = review_brief("p.kicad_pcb", roles=None, netlist=None, rules="pcb-placement.md")
    entries: list[dict[str, object]] = [json.loads(found) for found in re.findall(r"`\[?(\{.*?\})\]?`", brief)]
    assert [next(iter(entry)) for entry in entries] == ["reference", "block", "parts"]
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps(entries), encoding="utf-8")
    kinds = [type(move) for move in moves_request(moves_file(listed, roles=None, keep=Keep.BETTER)).moves]
    assert kinds == [PartMove, BlockMove, BlockMove]
    assert "make room for it with moves of the parts in its way in the same list" in brief


def test_the_brief_says_how_a_routed_block_moves_and_what_moving_one_part_of_it_costs() -> None:
    brief = review_brief("p.kicad_pcb", roles=None, netlist=None, rules="r.md")
    assert (
        "A routed block moves with its tracks when an entry names it (`block`) or lists all its parts. A move of one "
        "part of a routed block routes that whole block again, which takes longer."
    ) in brief
    assert "cannot move" not in brief


def test_a_broken_block_group_is_refused_before_the_agent_is_looked_for(tmp_path: Path) -> None:
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(two_blocks(render_group(BoardGroup("block:left", ident("g"), (ident("R1"), ident("no"))))))
    _refused(tmp_path, pcb, None, InputError, "broken block groups: .*names nothing")
    pcb.write_text(two_blocks(render_group(BoardGroup("block:left", ident("g"), (ident("R1"),)))))
    netlist = str(netlist_file(tmp_path / "p.net", BLOCKS))
    _refused(tmp_path, pcb, None, InputError, "R2 is in the block but not in its group", netlist=netlist)


def test_the_agent_may_run_the_three_reading_commands_its_judge_and_the_board_help_and_nothing_else() -> None:
    assert agent_rules() == (
        "Bash(kicad-skill board problems *)",
        "Bash(kicad-skill board area *)",
        "Bash(kicad-skill board nearest-fit *)",
        "Bash(kicad-skill board judge-moves *)",
        "Bash(kicad-skill board --help)",
        *RUNNER_RULES,
    )


def test_the_change_list_holds_only_the_calls_on_the_copy_its_judge_kept_in_their_order() -> None:
    envelopes = [
        _envelope(Answer.YES, _judged(kept=True)),
        _envelope(Answer.NO, _judged(kept=False, moves=(R2,))),
        _envelope(Answer.NO, {"write": {"path": COPY, "allowed": False}}),
        _envelope(None, None, error={"type": "InputError", "message": "no part R9"}),
        _envelope(Answer.YES, _judged(kept=True, board="/work/proposals/other.kicad_pcb")),
        _envelope(Answer.NO, _judged(kept=True, moves=(R2,))),
        _envelope(Answer.YES, _judged(kept=False, moves=(R2,))),
        _envelope(Answer.YES, _judged(kept=True, moves=(R2, R1))),
    ]
    calls = journal_calls(envelopes, Path(COPY))
    assert calls.judged == 7, "every call but the one on another file"
    assert calls.kept == (ChangeCall(moves=(R1,)), ChangeCall(moves=(R2, R1)))


def test_a_journal_without_a_judged_call_keeps_nothing() -> None:
    calls = journal_calls([], Path(COPY))
    assert (calls.judged, calls.kept, calls.errored, calls.first_error) == (0, (), 0, None)


def test_the_calls_that_ended_in_an_error_are_counted_with_the_first_ones_message() -> None:
    """A refused call ran (its write was refused); a call with an error in its envelope did not run at all."""
    envelopes = [
        _envelope(Answer.NO, {"write": {"path": COPY, "allowed": False}}),
        _envelope(None, None, error={"type": "InputError", "message": "no part R9"}),
        _envelope(Answer.YES, _judged(kept=True)),
        _envelope(None, None, error={"type": "KrtSourceError", "message": "cannot clone"}),
    ]
    calls = journal_calls(envelopes, Path(COPY))
    assert (calls.judged, calls.errored, calls.first_error) == (4, 2, "InputError: no part R9")


def test_the_first_error_message_is_cut_to_the_length_a_run_keeps_of_a_target() -> None:
    long = {"type": "InputError", "message": "x" * (3 * TARGET_CHARS)}
    calls = journal_calls([_envelope(None, None, error=long)], Path(COPY))
    assert calls.first_error is not None
    assert len(calls.first_error) == TARGET_CHARS


def test_the_first_kept_calls_up_to_the_proposal_s_cap_are_held_and_every_kept_call_is_counted() -> None:
    envelopes = (
        _envelope(Answer.YES, _judged(kept=True, moves=(R1,) * (1 + i % 2))) for i in range(MAX_CHANGE_CALLS + 3)
    )
    calls = journal_calls(envelopes, Path(COPY))
    assert (calls.judged, calls.kept_count, len(calls.kept)) == (
        MAX_CHANGE_CALLS + 3,
        MAX_CHANGE_CALLS + 3,
        MAX_CHANGE_CALLS,
    )
    assert calls.kept[:2] == (ChangeCall(moves=(R1,)), ChangeCall(moves=(R1, R1)))


def test_without_a_cap_of_its_own_the_review_takes_the_configured_one_and_its_own_cap_wins() -> None:
    configured = LlmSettings(max_usd=3.0)
    request = review_request(ReviewPlacementInput(roles="r.toml", llm_model="sonnet"), llm=configured)
    assert (request.roles_file, request.settings.model, request.settings.max_usd) == ("r.toml", "sonnet", 3.0)
    assert review_request(ReviewPlacementInput(llm_max_usd=0.5), llm=configured).settings.max_usd == 0.5
    assert review_request(ReviewPlacementInput(netlist="b.net"), llm=configured).netlist_file == "b.net"


def _board(tmp_path: Path) -> Path:
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 30, 30, pad("1", 0, 0, "A"))))
    return pcb


def _refused(
    tmp_path: Path,
    board_file: Path,
    roles: str | None,
    error: type[Exception],
    match: str,
    *,
    netlist: str | None = None,
) -> None:
    """The review of ``board_file`` is refused with ``error`` before anything is built, staged or claimed.

    ``PATH`` holds no ``claude``, so a refusal that came too late is refused for that instead.
    """
    before = sorted(path.name for path in tmp_path.iterdir())
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(error, match=match):
        review_placement(board_file, ReviewRequest(roles_file=roles, netlist_file=netlist), settings=settings)
    assert sorted(path.name for path in tmp_path.iterdir()) == before, "nothing is built or claimed"


@pytest.fixture(autouse=True)
def _no_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))


def test_a_missing_board_or_roles_file_is_refused_before_anything_else(tmp_path: Path) -> None:
    _refused(tmp_path, tmp_path / "gone.kicad_pcb", None, InputError, "board .* does not exist")
    _refused(tmp_path, _board(tmp_path), str(tmp_path / "gone.toml"), InputError, "roles file .* does not exist")
    gone = str(tmp_path / "gone.net")
    _refused(tmp_path, _board(tmp_path), None, InputError, "netlist .* does not exist", netlist=gone)


@pytest.mark.os_posix  # Windows refuses these names for the file itself, before any review could
@pytest.mark.parametrize("name", ["a:b.kicad_pcb", "a\\b.kicad_pcb", "a\x01b.kicad_pcb"], ids=["colon", "bs", "ctrl"])
def test_a_board_whose_name_a_proposal_report_cannot_hold_is_refused_before_anything_else(
    tmp_path: Path, name: str
) -> None:
    pcb = _board(tmp_path).rename(tmp_path / name)
    _refused(tmp_path, pcb, None, InputError, "a proposal report cannot name")


def test_the_cli_takes_a_netlist_and_refuses_a_missing_one_before_the_agent_starts(tmp_path: Path) -> None:
    args = ["board", "review-placement", str(_board(tmp_path)), "--netlist", str(tmp_path / "gone.net"), "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2, result.output
    reply = json.loads(result.stdout)
    assert (reply["type"], "netlist" in reply["message"]) == ("InputError", True)


def test_a_roles_file_that_does_not_read_as_roles_is_refused_before_the_agent_starts(tmp_path: Path) -> None:
    roles = tmp_path / "roles.toml"
    roles.write_text("heat_parts = 3\n", encoding="utf-8")
    _refused(tmp_path, _board(tmp_path), str(roles), RolesFileError, "heat_parts")


def test_without_claude_on_path_the_review_is_refused_before_the_router_is_built_or_a_folder_claimed(
    tmp_path: Path,
) -> None:
    _refused(tmp_path, _board(tmp_path), None, ToolMissingError, "claude")


@pytest.mark.parametrize(("roles", "error"), [(None, "InputError"), ("heat_parts = 3\n", "RolesFileError")])
def test_the_cli_answers_exit_2_naming_the_refusal_of_its_board_or_its_roles_file(
    tmp_path: Path, roles: str | None, error: str
) -> None:
    args = ["board", "review-placement", str(tmp_path / "gone.kicad_pcb"), "--json-bare"]
    if roles is not None:
        (tmp_path / "roles.toml").write_text(roles, encoding="utf-8")
        args = [
            "board",
            "review-placement",
            str(_board(tmp_path)),
            "--roles",
            str(tmp_path / "roles.toml"),
            "--json-bare",
        ]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["type"] == error


def _help(*command: str) -> str:
    result = CliRunner().invoke(cli, ["board", *command, "--help"], obj=build_testing, terminal_width=200)
    assert result.exit_code == 0, result.output
    unboxed = re.sub("[\u2500-\u257f]", " ", result.output)  # rich-click's box borders break wrapped help lines
    return " ".join(unboxed.split())


def test_the_review_help_states_when_the_agent_stops_and_how_long_a_routed_re_judge_may_take() -> None:
    text = _help("review-placement")
    assert f"stops at its timeout ({AGENT_TIMEOUT:.0f} s) or at its cost cap and proposes what it reached" in text
    assert f"up to {MAX_CHANGE_CALLS} kept calls" in text
    assert f"each router run up to {ROUTE_TIMEOUT:.0f} s" in text
    assert "--netlist" in text


def test_the_apply_review_help_names_the_netlist_among_the_inputs_it_checks() -> None:
    assert "the roles file or the netlist changed since the review" in _help("apply-review")


def test_the_place_only_help_says_only_a_routing_option_away_from_its_default_is_refused() -> None:
    assert "--llm-max-usd set away from their defaults" in _help("place-auto")


@pytest.mark.parametrize("command", ["review-placement", "place-auto"])
def test_the_cost_cap_help_names_its_configured_default_without_a_number(command: str) -> None:
    text = _help(command)
    assert "default: [llm] max_usd in the configuration" in text
    assert "(10)" not in text
