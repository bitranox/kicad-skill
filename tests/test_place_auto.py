"""What board place-auto refuses before it builds or runs the placer."""

from __future__ import annotations

import json
import shlex
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident, segment, two_blocks
from click.testing import CliRunner
from krt_fixtures import fake_build
from role_fixtures import netlist_file, pad, part
from shell_fixtures import UNPRINTABLE, needs_bash, needs_dash, read_by

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
from kicad_skill.adapters.operations.place_auto import PlaceData, place_board_auto, place_request
from kicad_skill.adapters.operations.place_guard import refuse_block_groups, tracks_in_the_way
from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput, RepairSearch
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind
from kicad_skill.domain.routing.scope_nets import run_nets
from kicad_skill.domain.sexpr import quoted

if TYPE_CHECKING:
    from pathlib import Path

OUTLINE = '\t(gr_rect (start 0 0) (end 40 20) (layer "Edge.Cuts"))'


def _board(folder: Path) -> Path:
    items = (OUTLINE, part("R1", 10, 10, pad("1", -1, 0, "A"), pad("2", 1, 0, "B")), part("R2", 30, 10))
    board = folder / "b.kicad_pcb"
    board.write_text("(kicad_pcb (version 20260206)\n" + "\n".join(items) + "\n)\n", encoding="utf-8")
    return board


def _roles(folder: Path, blocks: str) -> str:
    path = folder / "roles.toml"
    path.write_text(f"[blocks]\n{blocks}\n", encoding="utf-8")
    return str(path)


def test_a_board_with_no_part_in_a_block_is_refused_before_the_placer_is_built(tmp_path: Path) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(InputError, match="--netlist"):
        place_board_auto(board, request=place_request(PlaceAutoInput(), llm=LlmSettings()), settings=settings)
    assert board.read_bytes() == before
    assert not (tmp_path / "cache").exists()


def test_the_netlist_is_read_into_the_request_every_roles_derivation_of_the_run_reads(tmp_path: Path) -> None:
    net = netlist_file(tmp_path / "b.net", {"R1": "left", "R2": "right"})
    request = place_request(PlaceAutoInput(netlist=str(net)), llm=LlmSettings())
    geo = read_board(_board(tmp_path).read_text(encoding="utf-8"))
    assert derive_roles(geo, netlist=request.order.netlist).blocks == {"R1": "left", "R2": "right"}
    with pytest.raises(InputError, match="netlist"):
        place_request(PlaceAutoInput(netlist=str(tmp_path / "missing.net")), llm=LlmSettings())


def test_the_netlist_reaches_the_llm_repair_request(tmp_path: Path) -> None:
    net = netlist_file(tmp_path / "b.net", {"R1": "left"})
    request = place_request(PlaceAutoInput(netlist=str(net), repair_llm=True), llm=LlmSettings())
    assert request.llm is not None
    assert request.llm.netlist_file == str(net)


def test_a_board_whose_block_parts_are_all_fixed_is_refused(tmp_path: Path) -> None:
    board = _board(tmp_path)
    args = PlaceAutoInput(roles=_roles(tmp_path, 'R1 = "left"\nR2 = "left"'), fixed=("R1", "R2"))
    with pytest.raises(InputError, match="nothing to place"):
        place_board_auto(
            board, request=place_request(args, llm=LlmSettings()), settings=KrtSettings(cache_dir=str(tmp_path / "c"))
        )


def test_the_repair_search_reaches_the_request_and_defaults_to_the_first_clean_repair() -> None:
    assert place_request(PlaceAutoInput(), llm=LlmSettings()).repair_search is RepairSearch.FIRST_CLEAN
    assert (
        place_request(PlaceAutoInput(repair_search=RepairSearch.ALL), llm=LlmSettings()).repair_search
        is RepairSearch.ALL
    )


def test_the_cli_offers_every_repair_search_and_refuses_another() -> None:
    shown = CliRunner().invoke(cli, ["board", "place-auto", "--help"], obj=build_testing)
    assert "first-clean" in shown.output and "all" in shown.output and "none" in shown.output
    refused = CliRunner().invoke(
        cli, ["board", "place-auto", "b.kicad_pcb", "--repair-search", "best"], obj=build_testing
    )
    assert refused.exit_code == 2


def test_the_llm_repair_reaches_the_request_only_when_asked_with_its_model_cap_and_roles(tmp_path: Path) -> None:
    assert place_request(PlaceAutoInput(), llm=LlmSettings()).llm is None
    roles = _roles(tmp_path, 'R1 = "left"')
    args = PlaceAutoInput(roles=roles, repair_llm=True, llm_model="claude-opus-5-5[1m]", llm_max_usd=2.5)
    llm = place_request(args, llm=LlmSettings()).llm
    assert llm is not None
    settings = llm.settings
    assert (llm.roles_file, settings.model, settings.max_usd) == (roles, "claude-opus-5-5[1m]", 2.5)
    assert (settings.timeout, settings.agent) == (AGENT_TIMEOUT, None)


def test_a_model_name_the_agent_would_read_as_an_option_is_refused() -> None:
    refused = CliRunner().invoke(
        cli,
        ["board", "place-auto", "b.kicad_pcb", "--repair-llm", "--llm-model", "--bare", "--json-bare"],
        obj=build_testing,
    )
    assert refused.exit_code == 2
    assert "llm_model" in refused.stdout


def test_with_the_llm_repair_asked_and_no_claude_command_the_run_is_refused_before_anything_is_placed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _board(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    args = PlaceAutoInput(roles=_roles(tmp_path, 'R1 = "left"\nR2 = "right"'), repair_llm=True)
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(ToolMissingError, match="claude"):
        place_board_auto(board, request=place_request(args, llm=LlmSettings()), settings=settings)
    assert not (tmp_path / "cache").exists(), "the router was built before the refusal"


def test_without_a_cap_of_its_own_the_run_takes_the_configured_one_and_its_own_cap_wins() -> None:
    configured = LlmSettings(max_usd=3.0)
    asked = place_request(PlaceAutoInput(repair_llm=True), llm=configured).llm
    capped = place_request(PlaceAutoInput(repair_llm=True, llm_max_usd=1.5), llm=configured).llm
    assert asked is not None
    assert capped is not None
    assert (asked.settings.max_usd, capped.settings.max_usd) == (3.0, 1.5)


def test_the_cli_reads_the_cap_from_the_configuration_and_refuses_a_bad_one_before_placing(tmp_path: Path) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    args = ["--set", "llm.max_usd=0", "board", "place-auto", str(board), "--repair-llm", "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2
    assert "llm.max_usd" in result.stdout
    assert board.read_bytes() == before


def test_place_only_reaches_the_request_and_is_off_by_default() -> None:
    assert place_request(PlaceAutoInput(), llm=LlmSettings()).place_only is False
    request = place_request(PlaceAutoInput(place_only=True), llm=LlmSettings())
    assert (request.place_only, request.llm, request.repair_search) == (True, None, RepairSearch.FIRST_CLEAN)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("repair_search", RepairSearch.NONE),
        ("repair_llm", True),
        ("llm_model", "claude-opus-5-5"),
        ("llm_max_usd", 2.0),
    ],
)
def test_place_only_refuses_each_routing_option_it_would_ignore(option: str, value: object) -> None:
    args = PlaceAutoInput.model_validate({"place_only": True, option: value})
    flag = "--" + option.replace("_", "-")
    with pytest.raises(InputError, match=f"--place-only .* {flag} \\({option}\\)"):
        place_request(args, llm=LlmSettings())
    assert place_request(PlaceAutoInput.model_validate({option: value}), llm=LlmSettings()).place_only is False


def test_the_routing_options_set_are_named_by_field_and_none_at_their_defaults() -> None:
    every = PlaceAutoInput(repair_search=RepairSearch.NONE, repair_llm=True, llm_model="sonnet", llm_max_usd=1.0)
    assert every.routing_options_set() == ("repair_search", "repair_llm", "llm_model", "llm_max_usd")
    assert PlaceAutoInput(jobs=2, seeds="0-1", place_only=True).routing_options_set() == ()


def test_place_only_takes_a_routing_option_given_at_its_default_value() -> None:
    """Asking for the default asks for nothing a run without the option would not do."""
    args = PlaceAutoInput(place_only=True, repair_search=RepairSearch.FIRST_CLEAN, repair_llm=False)
    assert place_request(args, llm=LlmSettings()).place_only is True


def test_the_cli_passes_place_only_on_and_refuses_it_with_the_llm_repair_before_reading_the_board() -> None:
    args = ["board", "place-auto", "missing.kicad_pcb", "--place-only", "--repair-llm", "--json-bare"]
    refused = CliRunner().invoke(cli, args, obj=build_testing)
    assert refused.exit_code == 2
    reply = json.loads(refused.stdout)
    assert reply["type"] == "InputError"
    assert "--place-only" in reply["message"] and "--repair-llm (repair_llm)" in reply["message"]


def test_the_cli_help_warns_that_a_placement_only_pick_can_route_worse() -> None:
    shown = CliRunner().invoke(cli, ["board", "place-auto", "--help"], obj=build_testing, terminal_width=400)
    assert "--place-only" in shown.output
    assert "549 to 1130" in shown.output


def _group(name: str, *members: str) -> str:
    return render_group(BoardGroup(name, ident(name), tuple(ident(member) for member in members)))


_LEFT, _RIGHT = _group("block:left", "R1", "R2", "a1"), _group("block:right", "R3", "R4")


@pytest.mark.parametrize(
    ("groups", "said"),
    [
        ((_LEFT, _RIGHT), r"routed blocks left, right.*route-blocks --remove left --remove right"),
        ((_group("block:left", "R1", "gone"),), r"broken block groups: .*block:left.*--remove"),
        ((_LEFT, _group("mine", "R3")), r"routed blocks left;.*route-blocks --remove left "),
    ],
    ids=["whole", "broken", "beside-a-users-group"],
)
def test_a_board_with_a_block_group_is_refused_before_anything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, groups: tuple[str, ...], said: str
) -> None:
    """No ``claude`` on the PATH and no block named: a refusal that came later would be one of those."""
    monkeypatch.setenv("PATH", str(tmp_path))
    board = tmp_path / "b.kicad_pcb"
    board.write_text(two_blocks(segment("A", "a1"), *groups), encoding="utf-8")
    before = board.read_bytes()
    request = place_request(PlaceAutoInput(repair_llm=True), llm=LlmSettings())
    with pytest.raises(InputError, match=said):
        place_board_auto(board, request=request, settings=KrtSettings(cache_dir=str(tmp_path / "cache")))
    assert board.read_bytes() == before
    assert not (tmp_path / "cache").exists()


@pytest.mark.os_posix
@pytest.mark.parametrize(
    ("copper", "named", "not_named"),
    [
        ((segment("A", "a1"),), ("route-blocks --clear-loose",), ("route undo",)),
        ((segment("GND", "g1"),), ("route undo BOARD GND",), ("--clear-loose",)),
        ((segment("A", "a1"), segment("GND", "g1")), ("route-blocks --clear-loose", "route undo BOARD GND"), ()),
        ((), (), ("tracks",)),
    ],
    ids=["loose", "ground", "both", "none"],
)
def test_beside_the_placers_refusal_the_tracks_on_the_board_and_what_deletes_them_are_named(
    tmp_path: Path, copper: tuple[str, ...], named: tuple[str, ...], not_named: tuple[str, ...]
) -> None:
    """The stand-in build has no placer, so its first step fails, as the placer's does on a board with tracks."""
    board = tmp_path / "b.kicad_pcb"
    board.write_text(two_blocks(*copper), encoding="utf-8")
    args = PlaceAutoInput(roles=_roles(tmp_path, 'R1 = "left"\nR2 = "left"\nR3 = "right"\nR4 = "right"'))
    outcome = place_board_auto(
        board, request=place_request(args, llm=LlmSettings()), settings=fake_build(tmp_path / "cache")
    )
    assert isinstance(outcome.data, PlaceData)
    assert outcome.data.steps[-1].returncode != 0
    assert all(text in outcome.data.not_placed for text in named)
    assert not any(text in outcome.data.not_placed for text in not_named)
    assert bool(outcome.data.not_placed) is bool(copper)


def _printed(message: str, start: str, end: str) -> list[str]:
    """The arguments a shell reads in the command ``message`` prints between ``start`` and ``end``."""
    return shlex.split(message.partition(start)[2].partition(end)[0])


def test_the_undo_place_auto_names_gives_each_ground_net_back_as_one_argument() -> None:
    names = ["GND; rm -r x", "-GND", "GND's"]
    said = tracks_in_the_way(two_blocks(*(segment(name, f"t{at}") for at, name in enumerate(names))))
    assert _printed(said, "route undo ", " deletes") == ["BOARD", "--", *sorted(names)]


def test_an_option_end_is_printed_only_for_a_net_that_reads_as_an_option() -> None:
    assert "route undo BOARD GND deletes" in tracks_in_the_way(two_blocks(segment("GND", "g1")))


def test_the_undo_place_auto_names_picks_no_net_but_the_grounds_with_tracks() -> None:
    """``route undo`` reads its nets as patterns: ``GND*`` takes ``GND/SIG`` along, ``GND[1]`` does not match itself."""
    grounds = ("GND*", "/PWR{slash}GND", "GND[1]")
    text = two_blocks(*(segment(net, net) for net in (*grounds, "GND/SIG", "GND1/SIG")))
    printed = _printed(tracks_in_the_way(text), "route undo ", " deletes")
    scope = RouteScope(kind=ScopeKind.NETS, names=tuple(printed[1:]))
    (args,) = RouteRequest(action=RouteAction.UNDO, scope=scope).runs()
    assert run_nets(args, text) == set(grounds)
    assert "/PWR/GND" in printed  # as KiCad shows it, where that is enough


#: Ground nets whose name does not print; the router trims a name, so each ends in a letter.
_UNPRINTABLE_GROUNDS = [f"GND{name}x" for name in UNPRINTABLE]


def _undo_words(ground: str) -> tuple[str, str]:
    """The board with one track of the net ``ground``, and the words of the undo its refusal prints."""
    text = two_blocks(segment(quoted(ground)[1:-1], "g1"))
    said = tracks_in_the_way(text)
    assert said.isprintable(), "one line, whatever the net's name holds"
    return text, said.partition("route undo ")[2].rpartition(" deletes")[0]


@needs_bash
@pytest.mark.parametrize("ground", _UNPRINTABLE_GROUNDS)
def test_bash_reads_the_undo_of_a_ground_net_that_does_not_print_as_that_net(ground: str) -> None:
    text, words = _undo_words(ground)
    board, name, rest = read_by("bash", words).split("|")
    (args,) = RouteRequest(action=RouteAction.UNDO, scope=RouteScope(kind=ScopeKind.NETS, names=(name,))).runs()
    assert (board, run_nets(args, text), rest) == ("BOARD", {ground}, "")


@needs_dash
@pytest.mark.parametrize("ground", _UNPRINTABLE_GROUNDS)
def test_a_shell_that_knows_no_escape_quotes_runs_nothing_of_a_ground_nets_name(ground: str) -> None:
    _, words = _undo_words(ground)
    assert read_by("dash", words) == "BOARD|$" + words.removeprefix("BOARD $'")[:-1] + "|"


def test_a_ground_net_no_name_picks_is_left_out_of_the_undo_and_named_for_kicad() -> None:
    """The router trims a name, so ``GND `` would pick the net ``GND`` or none at all."""
    said = tracks_in_the_way(two_blocks(segment("GND", "g1"), segment("GND ", "g2")))
    assert _printed(said, "route undo ", " deletes") == ["BOARD", "GND"]
    assert said.endswith("; no command takes the net 'GND ': delete its tracks and vias in KiCad")
    alone = tracks_in_the_way(two_blocks(segment("GND ", "g2")))
    assert "route undo" not in alone and "the net 'GND '" in alone


def test_the_remove_place_auto_names_gives_each_block_back_as_one_argument() -> None:
    text = two_blocks(_group("block:left hand's", "R1", "R2"), _group("block:-right", "R3", "R4"))
    with pytest.raises(InputError) as refused:
        refuse_block_groups(text)
    assert _printed(str(refused.value), "route-blocks ", " takes") == ["--remove", "-right", "--remove", "left hand's"]
