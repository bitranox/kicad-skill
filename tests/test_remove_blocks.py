"""``board route-blocks --remove`` and the command line of ``board route-blocks``: what each option reaches."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Any

import pytest
from block_fixtures import BLOCKS, FakeKicad, FakeRouter, ident, segment, two_blocks
from cli_helpers import cli_json
from role_fixtures import filled, netlist_file, via

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.operations.block_guard import require_intact_groups
from kicad_skill.adapters.operations.block_route import BlockTools
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.route_blocks import route_blocks
from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.copper_lock import copper_items

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic


def _never() -> BlockTools:
    raise AssertionError("neither the router nor KiCad is needed to take a block away")


def _group(name: str, *members: str) -> str:
    held = " ".join(f'"{ident(member)}"' for member in members)
    return f'\t(group "{name}" (uuid "{ident(name)}") (members {held}))'


def _routed(folder: Path, *extra: str) -> Path:
    """The two-block board with block ``left`` (a track and a via) and block ``right`` (a track) routed."""
    pcb = folder / "b.kicad_pcb"
    hole = via(2, 1, "A").replace("(net", f'(uuid "{ident("v")}") (net', 1)
    copper = (segment("A", "a"), hole, segment("B", "b"), segment("GND", "g"))
    groups = (_group("block:left", "R1", "R2", "a", "v"), _group("block:right", "R3", "R4", "b"))
    pcb.write_text(two_blocks(*copper, *groups, *extra), encoding="utf-8")
    return pcb


def test_a_removed_block_loses_its_group_and_its_copper_and_nothing_else(tmp_path: Path) -> None:
    pcb = _routed(tmp_path)
    before = pcb.read_text(encoding="utf-8")
    outcome = route_blocks(pcb, RouteBlocksInput(remove=("left",)), tools=_never)
    after = pcb.read_text(encoding="utf-8")
    assert (outcome.command, outcome.answer, outcome.skipped) == ("board route-blocks", Answer.YES, ())
    removed = outcome.data.model_dump()["removed"]
    assert removed == [{"name": "left", "tracks": 1, "vias": 1}]
    gone = [line for line in before.splitlines() if line not in after.splitlines()]
    assert len(gone) == 3 and all(ident(name) in "".join(gone) for name in ("a", "v", "block:left"))


def test_a_removed_block_can_be_routed_again(tmp_path: Path) -> None:
    pcb = _routed(tmp_path)
    route_blocks(pcb, RouteBlocksInput(remove=("left",)), tools=_never)
    net = str(netlist_file(tmp_path / "b.net", BLOCKS))
    outcome = route_blocks(
        pcb,
        RouteBlocksInput(netlist=net, blocks=("left",)),
        tools=lambda: BlockTools(router=FakeRouter(), refill=FakeKicad()),
        force=True,
    )
    assert outcome.answer is Answer.YES
    assert ident("A") in pcb.read_text(encoding="utf-8")


@pytest.mark.parametrize("asked", [{}, {"clear_loose": True}, {"remove": ("left",)}, {"remove": ("right",)}], ids=str)
@pytest.mark.parametrize(("inner", "said"), [("inner", "group inner"), ("", "an unnamed group")])
def test_a_group_inside_a_block_group_refuses_all_three_and_nothing_is_written(
    tmp_path: Path, asked: dict[str, object], inner: str, said: str
) -> None:
    """Its copper reads as loose to one command and stays behind for the other, so each would lose or strand it."""
    pcb = _routed(tmp_path)
    text = pcb.read_text(encoding="utf-8").replace(f' "{ident("a")}"', f' "{ident(inner)}"')
    pcb.write_text(text.rstrip()[:-1] + _group(inner, "a") + "\n)\n", encoding="utf-8")
    before = pcb.read_bytes()
    named = {} if asked else {"netlist": str(netlist_file(tmp_path / "b.net", BLOCKS))}  # only a routing run reads it
    args = RouteBlocksInput.model_validate({**named, **asked})
    with pytest.raises(InputError, match=rf"group block:left \(.*holds {said} \(.*ungroup the inner .* save"):
        route_blocks(pcb, args, tools=_never, force=True)
    assert pcb.read_bytes() == before and not list(tmp_path.glob("*.bak"))


def _shared(folder: Path) -> Path:
    """:func:`_routed` with the track and the via of ``left`` in the group of ``right`` too, the track locked."""
    pcb = _routed(folder)
    text = pcb.read_text(encoding="utf-8")
    listed = text.replace(f'"{ident("b")}"))', f'"{ident("b")}" "{ident("a")}" "{ident("v")}"))')
    pcb.write_text(listed.replace('(layer "F.Cu") (net "A") (uuid', '(locked yes) (layer "F.Cu") (net "A") (uuid'))
    return pcb


def test_copper_a_block_that_stays_holds_too_stays_with_it_and_is_named(tmp_path: Path) -> None:
    pcb = _shared(tmp_path)
    before = pcb.read_text(encoding="utf-8")
    with pytest.raises(InputError, match="broken block groups"):
        require_intact_groups(before, None)
    outcome = route_blocks(pcb, RouteBlocksInput(remove=("left",)), tools=_never)
    after = pcb.read_text(encoding="utf-8")
    assert outcome.answer is Answer.YES
    assert outcome.data.model_dump()["removed"] == [{"name": "left", "tracks": 0, "vias": 0}]
    assert [(one.what, one.reason) for one in outcome.skipped] == [
        ("1 track and 1 via of block left", "not deleted: block right held the same copper too and keeps it")
    ]
    assert copper_items(after) == copper_items(before)
    assert [(group.name, len(group.members)) for group in board_groups(after)] == [("block:right", 5)]
    require_intact_groups(after, None)  # what the next command asks first


def test_shared_copper_goes_when_every_block_that_holds_it_does(tmp_path: Path) -> None:
    pcb = _shared(tmp_path)
    outcome = route_blocks(pcb, RouteBlocksInput(remove=("left", "right")), tools=_never)
    assert (outcome.answer, outcome.skipped) == (Answer.YES, ())
    assert [item.uuid for item in copper_items(pcb.read_text(encoding="utf-8"))] == [ident("g")]


def test_a_group_of_the_users_does_not_keep_the_copper_of_a_removed_block(tmp_path: Path) -> None:
    pcb = _routed(tmp_path, _group("mine", "a", "g"))
    outcome = route_blocks(pcb, RouteBlocksInput(remove=("left",)), tools=_never)
    assert outcome.data.model_dump()["removed"] == [{"name": "left", "tracks": 1, "vias": 1}]
    assert [one.what for one in outcome.skipped] == ["group mine"]


def test_the_pours_a_removal_leaves_with_gaps_are_named(tmp_path: Path) -> None:
    pcb = _routed(tmp_path, filled("F.Cu", (0, 0, 50, 40)))
    outcome = route_blocks(pcb, RouteBlocksInput(remove=("left",)), tools=_never)
    assert [(one.what, "drc --refill-zones --save-board" in one.reason) for one in outcome.skipped] == [
        ("zone refill", True)
    ]


def test_a_block_without_a_group_refuses_the_whole_removal(tmp_path: Path) -> None:
    pcb = _routed(tmp_path)
    before = pcb.read_bytes()
    with pytest.raises(InputError, match="no group block:power"):
        route_blocks(pcb, RouteBlocksInput(remove=("left", "power")), tools=_never)
    assert pcb.read_bytes() == before


def test_a_board_open_in_kicad_keeps_its_blocks(tmp_path: Path) -> None:
    pcb = _routed(tmp_path)
    before = pcb.read_bytes()
    (tmp_path / "~b.kicad_pcb.lck").write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    outcome = route_blocks(pcb, RouteBlocksInput(remove=("left",)), tools=_never, force=True)
    assert outcome.answer is Answer.NO and isinstance(outcome.data, RefusedData)
    assert pcb.read_bytes() == before


def test_routing_options_beside_remove_are_refused_and_named(tmp_path: Path) -> None:
    pcb = _routed(tmp_path)
    before = pcb.read_bytes()
    args = RouteBlocksInput(remove=("left",), blocks=("right",), margin=1.0)
    with pytest.raises(InputError, match="leave out block, margin, keep-partial"):
        route_blocks(pcb, args, tools=_never, keep_partial=True)
    assert pcb.read_bytes() == before


def test_the_command_line_removes_every_block_it_names(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pcb = _routed(tmp_path)
    code, envelope = cli_json(capsys, "board", "route-blocks", str(pcb), "--remove", "right", "--remove", "left")
    assert (code, envelope["ok"], envelope["command"], envelope["answer"]) == (0, True, "board route-blocks", "yes")
    assert [one["name"] for one in envelope["data"]["removed"]] == ["left", "right"]
    text = pcb.read_text(encoding="utf-8")
    assert "block:" not in text and ident("g") in text


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_the_command_line_overwrites_uncommitted_changes_only_with_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pcb = _routed(tmp_path)
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "board"]):
        assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=tmp_path).returncode == 0
    pcb.write_text(pcb.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    call = ("board", "route-blocks", str(pcb), "--remove", "left")
    assert cli_json(capsys, *call)[0] == 1
    assert cli_json(capsys, *call, "--force")[0] == 0
    assert pcb.with_name("b.kicad_pcb.bak").is_file()


@pytest.mark.parametrize(
    ("options", "says"),
    [
        (["--block", "left", "--block", "power"], "no block power"),
        (["--block", "right"], "routed already: right"),
        (["--margin", "0.01"], "below the board's floor"),
        (["--remove", "left", "--keep-partial"], "leave out keep-partial"),
    ],
)
def test_each_option_reaches_the_operation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], options: list[str], says: str
) -> None:
    pcb = _routed(tmp_path)
    if "--margin" in options:
        pcb.write_text(two_blocks(), encoding="utf-8")
    named = [] if "--remove" in options else ["--netlist", str(netlist_file(tmp_path / "b.net", BLOCKS))]
    envelope: dict[str, Any]
    code, envelope = cli_json(capsys, "board", "route-blocks", str(pcb), *named, *options)
    assert (code, envelope["ok"]) == (2, False)
    assert envelope["error"]["type"] == "InputError"
    assert says in envelope["error"]["message"]


@pytest.mark.parametrize(
    ("asked", "way_out"),
    [({"remove": ("left",)}, "route in a call of its own"), ({"clear_loose": True}, "do that in a call of its own")],
)
@pytest.mark.parametrize("read", ["netlist", "roles"])
def test_a_file_that_names_the_blocks_is_refused_where_nothing_reads_it(
    tmp_path: Path, asked: dict[str, object], way_out: str, read: str
) -> None:
    pcb = _routed(tmp_path)
    before = pcb.read_bytes()
    args = RouteBlocksInput.model_validate({read: str(tmp_path / "not-there"), **asked})
    with pytest.raises(InputError, match=rf"leave out {read} and {way_out}"):
        route_blocks(pcb, args, tools=_never)
    assert pcb.read_bytes() == before


def test_the_roles_file_names_the_blocks_too(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pcb = _routed(tmp_path)
    roles = tmp_path / "roles.toml"
    roles.write_text("[blocks]\n" + "".join(f'{ref} = "{name}"\n' for ref, name in BLOCKS.items()), encoding="utf-8")
    code, envelope = cli_json(capsys, "board", "route-blocks", str(pcb), "--roles", str(roles))
    assert (code, "every block is routed already" in envelope["error"]["message"]) == (2, True)
