"""Moves on a board with two grounds, as place-auto leaves it: one ground poured inside a traced ``place`` outline.

The outline is drawn by place-auto's own writer (:func:`with_ground_outlines`), so the fixture is the board the
tool meets in real use. The router is the stand-in, which adds one segment per net and needs no build.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from role_fixtures import board, pad, part, walled_grounds_board
from text_fixtures import with_printed_texts

from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.place_auto import with_ground_outlines
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.routing.judge import parts_outside_pour, traced_grounds
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

_PLACE = '"kicad_skill:place '


@pytest.mark.parametrize("written", ["/a{slash}GND", "/a/GND"])
def test_a_traced_outline_is_on_the_net_as_the_file_names_it(written: str) -> None:
    """KiCad writes ``/a/GND`` as ``/a{slash}GND``; a zone on the shown name would be on a net of its own."""
    text = board(
        part("R1", 10, 10, pad("1", -1, 0, written), pad("2", 1, 0, "A")),
        part("R2", 30, 10, pad("1", -1, 0, "GNDD"), pad("2", 1, 0, "A")),
    )
    placed, _ = with_ground_outlines(text, ("/a/GND",), frozenset({"/a/GND", "GNDD"}))
    zones = [line for line in placed.splitlines() if "(zone" in line]
    assert len(zones) == 2 and all(f'(net "{written}")' in zone for zone in zones), placed


def _placed(tmp_path: Path) -> tuple[Path, str]:
    """R1 on one ground, R2 on the other, joined by net A; the traced ground drawn as place-auto draws it."""
    text = board(
        part("R1", 10, 10, pad("1", -1, 0, "GNDA"), pad("2", 1, 0, "A")),
        part("R2", 30, 10, pad("1", -1, 0, "GNDD"), pad("2", 1, 0, "A")),
    )
    geo = read_board(text)
    roles = derive_roles(geo)
    traced = traced_grounds(geo, roles)
    assert len(traced) == 1, traced  # the fixture's premise: one ground traced, the other pours over the rest
    placed, _ = with_ground_outlines(text, traced, frozenset(roles.grounds))
    path = tmp_path / "b.kicad_pcb"
    path.write_text(placed, encoding="utf-8")
    return path, traced[0]


def test_a_move_on_a_board_with_a_traced_ground_is_routed_with_the_outline_drawn_anew(tmp_path: Path) -> None:
    pcb, traced = _placed(tmp_path)
    assert pcb.read_text(encoding="utf-8").count(f"{_PLACE}{traced}") == 2  # one per copper layer
    mover = "R1" if traced == "GNDA" else "R2"
    request = MovesRequest(moves=(PartMove(mover, shift=(0, 3)),), order=OrderRequest(), keep=Keep.ALWAYS)
    outcome = apply_board_moves(pcb, request, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, MovesData), data
    assert (data.after is not None, data.kept) == (True, True)
    after = read_board(pcb.read_text(encoding="utf-8"))
    outline = [zone for zone in after.zones if zone.net == traced]
    assert len(outline) == 2
    moved = next(fp for fp in after.footprints if fp.reference == mover)
    ground_pad = next(p for p in moved.pads if p.net == traced)
    assert all(any(piece.contains(ground_pad.centre) for piece in zone.polygons) for zone in outline)


@pytest.mark.parametrize("printed", [True, False])
def test_written_moves_say_that_the_printed_texts_need_another_run(tmp_path: Path, printed: bool) -> None:
    pcb, _ = _placed(tmp_path)
    if printed:
        pcb.write_text(with_printed_texts(pcb.read_text(encoding="utf-8")), encoding="utf-8")
    request = MovesRequest(moves=(PartMove("R1", shift=(0, 3)),), order=OrderRequest(), keep=Keep.ALWAYS)
    data = apply_board_moves(pcb, request, settings=fake_build(tmp_path / "cache")).data
    assert isinstance(data, MovesData), data
    assert data.write is not None
    assert ("board place-texts" in data.texts_note, bool(data.texts_note)) == (printed, printed)


def test_both_scores_of_a_move_name_the_parts_their_ground_leaves_off_its_pour(tmp_path: Path) -> None:
    """A move is kept only on a lower key, so a part pushed off its pour must count on both sides of it."""
    text = walled_grounds_board()
    expected = list(parts_outside_pour(text, derive_roles(read_board(text))))
    assert expected  # the fixture's premise: the wall leaves a part off its pour
    pcb = tmp_path / "w.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    request = MovesRequest(moves=(PartMove("D1", shift=(0, 1)),), order=OrderRequest(), keep=Keep.ALWAYS)
    data = apply_board_moves(pcb, request, settings=fake_build(tmp_path / "cache")).data
    assert isinstance(data, MovesData), data
    assert data.after is not None
    assert (data.before.outside_pour, data.after.outside_pour) == (expected, expected)
