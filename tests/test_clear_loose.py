"""``board route-blocks --clear-loose``: the copper the refusal of loose copper lists goes, and nothing else."""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ident, segment, two_blocks
from cli_helpers import cli_json
from role_fixtures import filled, netlist_file, via

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.block_guard import require_intact_groups, require_no_new_losses
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData
from kicad_skill.adapters.operations.route_blocks import route_blocks
from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.block_route import BlockTools

pytestmark = pytest.mark.os_agnostic


def _never() -> BlockTools:
    raise AssertionError("neither the router nor KiCad is needed to delete loose copper")


def _group(name: str, *members: str) -> str:
    held = " ".join(f'"{ident(member)}"' for member in members)
    return f'\t(group "{name}" (uuid "{ident(name)}") (members {held}))'


def _hole(net: str, name: str) -> str:
    return via(2, 1, net).replace("(net", f'(uuid "{ident(name)}") (net', 1)


#: Loose: a locked track and a via of A, a track of LINK in a user's group, a track on no net.
_LOOSE = (
    segment("A", "a1").replace("(layer", "(locked yes) (layer", 1),
    _hole("A", "a2"),
    segment("LINK", "l1"),
    segment("", "n1").replace(' (net "")', ""),
)
#: Kept: ground copper, one track of it in the user's group too, and block ``right`` with its track.
_KEPT = (segment("GND", "g1"), segment("GND", "g2"), segment("B", "b1"))
_GROUPS = (_group("mine", "R1", "l1", "g2"), _group("block:right", "R3", "R4", "b1"))


def _board(folder: Path, *items: str) -> Path:
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(two_blocks(*items), encoding="utf-8")
    return pcb


def _clear(pcb: Path, *, force: bool = False) -> Outcome:
    return route_blocks(pcb, RouteBlocksInput(clear_loose=True), tools=_never, force=force)


def _uuids(pcb: Path) -> list[str]:
    return [item.uuid for item in copper_items(pcb.read_text(encoding="utf-8"))]


def test_every_loose_track_and_via_goes_and_nothing_else(tmp_path: Path) -> None:
    pcb = _board(tmp_path, *_LOOSE, *_KEPT, *_GROUPS)
    before = pcb.read_text(encoding="utf-8")
    outcome = _clear(pcb)
    after = pcb.read_text(encoding="utf-8")
    assert (outcome.command, outcome.answer, outcome.skipped) == ("board route-blocks", Answer.YES, ())
    assert _uuids(pcb) == [ident("g1"), ident("g2"), ident("b1")]
    expected = before
    for item in _LOOSE:
        expected = expected.replace(item + "\n", "")
    assert after == expected.replace(f' "{ident("l1")}"', "")


def test_what_was_deleted_is_told_per_net(tmp_path: Path) -> None:
    data = _clear(_board(tmp_path, *_LOOSE, *_KEPT, *_GROUPS)).data.model_dump()
    assert data["deleted"] == [
        {"net": "", "tracks": 1, "vias": 0},
        {"net": "A", "tracks": 1, "vias": 1},
        {"net": "LINK", "tracks": 1, "vias": 0},
    ]
    assert (data["groups"], data["write"]["lines_added"]) == (["mine"], 1)


def test_a_users_group_keeps_its_name_its_id_and_its_other_members(tmp_path: Path) -> None:
    pcb = _board(tmp_path, *_LOOSE, *_KEPT, *_GROUPS)
    _clear(pcb)
    mine, right = board_groups(pcb.read_text(encoding="utf-8"))
    assert (mine.name, mine.uuid, mine.members) == ("mine", ident("mine"), (ident("R1"), ident("g2")))
    assert right.members == (ident("R3"), ident("R4"), ident("b1"))


def test_a_track_without_a_uuid_goes_too(tmp_path: Path) -> None:
    """The refusal lists it, and nothing on the board names it but its place in the text."""
    nameless = segment("A", "x").replace(f' (uuid "{ident("x")}")', "")
    pcb = _board(tmp_path, nameless, segment("GND", "g1"), _group("mine", "R1"))
    assert _clear(pcb).answer is Answer.YES
    assert _uuids(pcb) == [ident("g1")]


@pytest.mark.parametrize("net", ["GND", "/a{slash}GND", "GND_UNUSED"])
def test_ground_copper_is_no_loose_copper_for_either_command(tmp_path: Path, net: str) -> None:
    """A ground no pad is on counts by its name too, so both commands list the same copper."""
    pcb = _board(tmp_path, segment(net, "g"), segment("A", "a"))
    with pytest.raises(InputError, match=r"by net: A \(1\);"):
        route_blocks(pcb, RouteBlocksInput(netlist=str(netlist_file(tmp_path / "b.net", BLOCKS))), tools=_never)
    _clear(pcb)
    assert _uuids(pcb) == [ident("g")]


def test_the_refusal_of_loose_copper_names_the_command_that_deletes_it(tmp_path: Path) -> None:
    pcb = _board(tmp_path, segment("/a{slash}SIG", "s"))
    args = RouteBlocksInput(netlist=str(netlist_file(tmp_path / "b.net", BLOCKS)))
    with pytest.raises(InputError, match=r"by net: /a/SIG \(1\); route-blocks --clear-loose deletes .*route undo"):
        route_blocks(pcb, args, tools=_never)


def test_a_board_with_windows_line_ends_is_cleared_and_written_as_kicad_writes_it(tmp_path: Path) -> None:
    pcb = _board(tmp_path, *_LOOSE, *_KEPT)
    pcb.write_bytes(pcb.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
    assert _clear(pcb).answer is Answer.YES
    assert b"\r" not in pcb.read_bytes() and _uuids(pcb) == [ident("g1"), ident("g2")]


def test_a_board_with_nothing_loose_is_left_as_it_is(tmp_path: Path) -> None:
    pcb = _board(tmp_path, *_KEPT, *_GROUPS)
    before = pcb.read_bytes()
    outcome = _clear(pcb)
    data = outcome.data.model_dump()
    assert (outcome.answer, data["deleted"], data["groups"], data["write"]) == (Answer.YES, [], [], None)
    assert pcb.read_bytes() == before and not list(tmp_path.glob("*.bak"))


def test_the_pours_that_keep_gaps_are_named(tmp_path: Path) -> None:
    outcome = _clear(_board(tmp_path, *_LOOSE, filled("F.Cu", (0, 0, 50, 40))))
    assert [one.what for one in outcome.skipped] == ["zone refill"]


def test_a_board_open_in_kicad_keeps_its_loose_copper(tmp_path: Path) -> None:
    pcb = _board(tmp_path, *_LOOSE)
    before = pcb.read_bytes()
    (tmp_path / "~b.kicad_pcb.lck").write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    outcome = _clear(pcb, force=True)
    assert outcome.answer is Answer.NO and isinstance(outcome.data, RefusedData)
    assert pcb.read_bytes() == before


def test_the_other_options_are_refused_beside_it_and_named(tmp_path: Path) -> None:
    pcb = _board(tmp_path, *_LOOSE)
    before = pcb.read_bytes()
    args = RouteBlocksInput(clear_loose=True, remove=("right",), blocks=("left",), margin=1.0)
    with pytest.raises(InputError, match=r"clear-loose .* leave out remove, block, margin, keep-partial"):
        route_blocks(pcb, args, tools=_never, keep_partial=True)
    assert pcb.read_bytes() == before


def test_the_command_line_takes_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pcb = _board(tmp_path, *_LOOSE, *_KEPT, *_GROUPS)
    code, envelope = cli_json(capsys, "board", "route-blocks", str(pcb), "--clear-loose")
    assert (code, envelope["answer"], len(envelope["data"]["deleted"])) == (0, "yes", 3)
    code, envelope = cli_json(capsys, "board", "route-blocks", str(pcb), "--clear-loose", "--keep-partial")
    assert (code, "leave out keep-partial" in envelope["error"]["message"]) == (2, True)


@pytest.mark.os_posix
@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
@pytest.mark.parametrize("asked", [{"remove": ("right",)}, {"clear_loose": True}])
@pytest.mark.parametrize("force", [False, True])
def test_a_board_edited_between_the_read_and_the_write_keeps_the_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: dict[str, object], force: bool
) -> None:
    """The guard asks git after the board was read, so a git that edits the board is an edit in just that window."""
    folder, programs = tmp_path / "board", tmp_path / "bin"
    folder.mkdir()
    programs.mkdir()
    pcb = _board(folder, *_LOOSE, *_KEPT, *_GROUPS)
    before = pcb.read_bytes()
    git = programs / "git"
    git.write_text(f'#!/bin/sh\necho >> "{pcb}"\nexec "{shutil.which("git")}" "$@"\n', encoding="utf-8")
    git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    outcome = route_blocks(pcb, RouteBlocksInput.model_validate(asked), tools=_never, force=force)
    assert outcome.answer is Answer.NO and isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict is Verdict.REFUSE_CHANGED
    after = pcb.read_bytes()
    assert after.startswith(before) and len(after) > len(before)
    assert [path.name for path in folder.iterdir()] == ["b.kicad_pcb"]


def test_a_block_that_was_broken_before_does_not_bar_the_way_out(tmp_path: Path) -> None:
    """R3 is in a user's group too, which every other command refuses; clearing changes nothing about that."""
    pcb = _board(tmp_path, segment("A", "a1"), segment("B", "b1"), _group("mine", "R3"), _GROUPS[1])
    with pytest.raises(InputError, match="broken block groups"):
        require_intact_groups(pcb.read_text(encoding="utf-8"), None)
    assert _clear(pcb).answer is Answer.YES
    assert _uuids(pcb) == [ident("b1")]


def test_only_what_a_block_lost_anew_is_refused() -> None:
    block = _group("block:right", "R3", "R4", "b1")
    before = two_blocks(segment("B", "b1"), _group("mine", "R3"), block)
    require_no_new_losses(before, before)
    with pytest.raises(InputError, match=r"block right: the track or via .* of net B is gone; nothing was written"):
        require_no_new_losses(before, two_blocks(_group("mine", "R3"), block))
