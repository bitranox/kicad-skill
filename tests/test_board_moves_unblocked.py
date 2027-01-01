"""``board apply-moves`` on a board without a routed block: only old ground tracks and cooling copper go before the run.

The router is the stand-in, which leaves each board it was given in a folder, so what it reads can be compared.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import grouped_part, ident
from board_fixtures import needs_cli_and_footprints
from cooled_board_fixtures import cooled_board
from krt_fixtures import fake_build
from role_fixtures import board, pad
from routed_block_fixtures import track

from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.cooling import cooling_layout
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

#: From R1's ground pad into the free, and its loose track of ``A``.
_GROUND = ((10.0, 12.0), (10.0, 16.0))
_ON_A = track("a", "A", (9, 10), (9, 30))
_KEPT = ["--max-ripup", "0", "--escalation", "off", "--no-fix-drc-settings"]
#: What the router was asked before moves took old ground tracks off: the undo, the nets, the ground.
_ASKED = [
    ["--nets", "A", "--undo"],
    ["--nets", "A", *_KEPT],
    ["--nets", "GND", "--power-nets", "GND", "--power-nets-widths", "0.6", *_KEPT],
]


def _board(*copper: str) -> str:
    return board(
        grouped_part("R1", 10, 10, pad("1", -1, 0, "A"), pad("2", 0, 2, "GND")),
        grouped_part("R2", 10, 30, pad("1", -1, 0, "A"), pad("2", 1, 0, "GND")),
        *copper,
    )


def _run(folder: Path, text: str, move: PartMove, *, heat: tuple[str, ...] = ()) -> tuple[Path, Outcome]:
    folder.mkdir()
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    request = MovesRequest(
        moves=(move,), order=OrderRequest(given=GivenRoles(heat_sources=frozenset(heat))), keep=Keep.ALWAYS
    )
    return pcb, apply_board_moves(pcb, request, settings=fake_build(folder / "cache"))


def _same(one: Box, other: Box) -> bool:
    sides = zip((one.x0, one.y0, one.x1, one.y1), (other.x0, other.y0, other.x1, other.y1), strict=True)
    return all(abs(a - b) < 0.01 for a, b in sides)


def _given(folder: Path) -> str:
    return (folder / "0.kicad_pcb").read_text(encoding="utf-8")


def test_the_router_is_asked_what_it_was_and_reads_the_board_without_the_old_ground_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    move, boards = PartMove("R1", shift=(5, 0)), {}
    for name, extra in (("with", (track("g", "GND", *_GROUND),)), ("without", ())):
        saved = tmp_path / f"{name}-given"
        saved.mkdir()
        monkeypatch.setenv("FAKE_KRT_SAVE", str(saved))
        monkeypatch.setenv("FAKE_KRT_LOG", str(tmp_path / f"{name}.log"))
        _, outcome = _run(tmp_path / name, _board(_ON_A, *extra), move)
        assert isinstance(outcome.data, MovesData)
        calls = (tmp_path / f"{name}.log").read_text(encoding="utf-8").splitlines()
        asked = [json.loads(line)["argv"][2:] for line in calls]
        assert asked == _ASKED
        boards[name] = _given(saved)
    assert boards["with"] == boards["without"]
    assert ident("a") in boards["with"], "the router's own undo takes the track of A"


def test_a_locked_ground_track_stays_and_is_named(tmp_path: Path) -> None:
    text = _board(_ON_A, track("g", "GND", *_GROUND, locked=True))
    pcb, outcome = _run(tmp_path / "b", text, PartMove("R1", shift=(5, 0)))
    assert ident("g") in {item.uuid for item in copper_items(pcb.read_text(encoding="utf-8"))}
    told = [(entry.what, entry.reason) for entry in outcome.skipped]
    assert told == [("net GND", "a track or via of it is locked and stays at the old place")]


def test_the_cooling_copper_of_a_moved_heat_part_is_at_its_new_place(tmp_path: Path) -> None:
    text = cooled_board()
    old = cooling_layout(read_board(text), ["Q1"])[0]
    pcb, outcome = _run(tmp_path / "b", text, PartMove("Q1", shift=(0, 12)), heat=("Q1",))
    written = pcb.read_text(encoding="utf-8")
    geo = read_board(written)
    new = cooling_layout(geo, ["Q1"])[0]
    assert isinstance(outcome.data, MovesData) and outcome.data.kept
    assert written.count("kicad_skill:cooling Q1") == text.count("kicad_skill:cooling Q1")
    boxes = [Box.around(piece.points) for zone in geo.zones if zone.net == "GND" for piece in zone.polygons]
    laid = [[box for box in boxes if _same(box, wanted)] for wanted in (old.box, new.box)]
    assert (laid[0], len(laid[1])) == ([], 2), "one zone per copper layer, at the new place"
    in_new = [via for via in geo.vias if new.box.contains(via.position)]
    in_old = [via for via in geo.vias if old.box.contains(via.position) and not new.box.contains(via.position)]
    assert (len(in_new) >= len(new.vias) > 0, in_old) == (True, [])
    assert [via for via in geo.vias if via.position == Point(45, 5)], "the stitch via outside the box stays"
