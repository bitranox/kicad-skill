"""Boards for the kicad-cli tests: a small board built from stock footprints, and copies of a real one.

The small board is written as text from KiCad's stock footprint library (no pcbnew): parts at
chosen positions, any number of copper layers, an outline. The real board is a routed two-layer THT
board of a real project, frozen in ``tests/fixtures/pwm_attiny_tht`` with its schematics, project,
rules, netlist and footprint library, so every checkout and worktree runs the same tests against the
same board. ``KICAD_SKILL_REAL_THT_BOARD`` names another folder of that shape (one ``.kicad_pcb``
with a ``.net`` of the same name) to run them against a live board instead. Tests copy the board
into ``tmp_path`` and never write into the original.
"""

from __future__ import annotations

import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from kicad_fixtures import HAVE_KICAD_CLI, kicad_cli

from kicad_skill.domain.sexpr import Span, Symbol, dumps, head, loads, spans
from kicad_skill.footprint import default_footprint_dirs

if TYPE_CHECKING:
    from collections.abc import Sequence

STOCK_DIRS = default_footprint_dirs()
AXIAL = "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal"
REAL_BOARD_ENV = "KICAD_SKILL_REAL_THT_BOARD"
FROZEN_BOARD_DIR = Path(__file__).parent / "fixtures" / "pwm_attiny_tht"
REAL_BOARD_DIR = Path(_folder) if (_folder := os.environ.get(REAL_BOARD_ENV)) else FROZEN_BOARD_DIR


def _stock_file(fp_id: str) -> Path | None:
    lib, name = fp_id.split(":", 1)
    found = [d / f"{lib}.pretty" / f"{name}.kicad_mod" for d in STOCK_DIRS]
    return next((p for p in found if p.is_file()), None)


def real_board_stem(folder: Path) -> str:
    """Return the stem of the folder's only board when its netlist sits beside it, else ``""``."""
    boards = list(folder.glob("*.kicad_pcb"))
    if len(boards) != 1 or not boards[0].with_suffix(".net").is_file():
        return ""
    return boards[0].stem


def _real_board_skip_reason() -> str:
    return f"{REAL_BOARD_DIR} holds no single .kicad_pcb with a .net of the same name"


HAVE_STOCK_AXIAL = _stock_file(AXIAL) is not None
REAL_BOARD_STEM = real_board_stem(REAL_BOARD_DIR)
HAVE_REAL_BOARD = bool(REAL_BOARD_STEM)
REAL_BOARD_SKIP_REASON = _real_board_skip_reason()

needs_cli_and_footprints = [
    pytest.mark.kicad,
    pytest.mark.skipif(
        not (HAVE_KICAD_CLI and HAVE_STOCK_AXIAL), reason="kicad-cli or the stock footprint libraries missing"
    ),
]
needs_real_board = [
    pytest.mark.kicad,
    pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing"),
    pytest.mark.skipif(not HAVE_REAL_BOARD, reason=REAL_BOARD_SKIP_REASON),
]


@dataclass(frozen=True)
class Placed:
    """A stock footprint to put on the small board: reference, position in mm, footprint id."""

    ref: str
    x: float
    y: float
    fp_id: str = AXIAL


def footprint_uuid(ref: str) -> str:
    """The UUID the small board gives the footprint ``ref``, so tests can name it."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"kicad_skill-test/{ref}"))


def _footprint(part: Placed) -> list[Any]:
    stock = _stock_file(part.fp_id)
    assert stock is not None, f"stock footprint {part.fp_id} not installed"
    tree = cast("list[Any]", loads(stock.read_text(encoding="utf-8")))
    body = [c for c in tree[2:] if head(c) not in ("version", "generator", "generator_version")]
    for child in body:
        if head(child) == "property" and child[1] == "Reference":
            child[2] = part.ref
    layer, rest = body[0], body[1:]
    placed = [[Symbol("uuid"), footprint_uuid(part.ref)], [Symbol("at"), part.x, part.y]]
    return [Symbol("footprint"), part.fp_id, layer, *placed, *rest]


def _layers(inner: int) -> list[Any]:
    copper = [[0, "F.Cu", Symbol("signal")]]
    copper += [[4 + 2 * i, f"In{i + 1}.Cu", Symbol("signal")] for i in range(inner)]
    copper.append([2, "B.Cu", Symbol("signal")])
    user = [
        (1, "F.Mask"),
        (3, "B.Mask"),
        (13, "F.Paste"),
        (15, "B.Paste"),
        (5, "F.SilkS"),
        (7, "B.SilkS"),
        (25, "Edge.Cuts"),
        (31, "F.CrtYd"),
        (29, "B.CrtYd"),
        (35, "F.Fab"),
        (33, "B.Fab"),
    ]
    return [Symbol("layers"), *copper, *[[number, name, Symbol("user")] for number, name in user]]


def board_text(parts: list[Placed], *, inner_layers: int = 0) -> str:
    """A ``.kicad_pcb`` holding ``parts`` inside a 60 x 50 mm outline, with ``inner_layers`` inner copper layers.

    Written in KiCad 10's form: no board-level net table (KiCad 10 names a net on each pad), since a
    reader given KiCad 9's ``(net 0 "")`` table in a KiCad 10 board can take the pads' nets wrong.
    """
    outline = [
        Symbol("gr_rect"),
        [Symbol("start"), 0, 0],
        [Symbol("end"), 60, 50],
        [Symbol("stroke"), [Symbol("width"), 0.05], [Symbol("type"), Symbol("default")]],
        [Symbol("fill"), Symbol("no")],
        [Symbol("layer"), "Edge.Cuts"],
        [Symbol("uuid"), str(uuid.uuid5(uuid.NAMESPACE_URL, "kicad_skill-test/outline"))],
    ]
    board = [
        Symbol("kicad_pcb"),
        [Symbol("version"), 20260206],
        [Symbol("generator"), "kicad_skill_tests"],
        [Symbol("generator_version"), "10.0"],
        [Symbol("general"), [Symbol("thickness"), 1.6]],
        [Symbol("paper"), "A4"],
        _layers(inner_layers),
        [Symbol("setup")],
        *[_footprint(part) for part in parts],
        outline,
    ]
    return dumps(board) + "\n"


def write_board(path: Path, parts: list[Placed], *, inner_layers: int = 0) -> Path:
    """Write :func:`board_text` to ``path`` and return it."""
    path.write_text(board_text(parts, inner_layers=inner_layers), encoding="utf-8")
    return path


#: A ring of four nets over four axial resistors: R1.2-R2.1 is A, R2.2-R3.1 B, R3.2-R4.1 C, R4.2-R1.1 D.
RING_NETS: dict[tuple[str, str], str] = {
    ("R1", "2"): "A",
    ("R2", "1"): "A",
    ("R2", "2"): "B",
    ("R3", "1"): "B",
    ("R3", "2"): "C",
    ("R4", "1"): "C",
    ("R4", "2"): "D",
    ("R1", "1"): "D",
}


def _reference(footprint: Span) -> str:
    return next(i.items[2].text for i in footprint.items if i.head == "property" and i.items[1].text == "Reference")


def ring_board(path: Path, *, nets: dict[tuple[str, str], str] | None = None, extra: Sequence[Placed] = ()) -> Path:
    """Four stock resistors on a 60 x 50 mm board, their pads joined in a ring of four nets.

    ``nets`` names each pad's net by (reference, pad number); by default :data:`RING_NETS`. ``extra`` parts
    (a mounting hole, say) are placed too, their pads on no net.
    """
    names = RING_NETS if nets is None else nets
    ring = [Placed("R1", 10, 10), Placed("R2", 25, 22), Placed("R3", 10, 34), Placed("R4", 40, 40)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(with_nets(board_text([*ring, *extra]), names), encoding="utf-8")
    return path


def with_nets(text: str, nets: dict[tuple[str, str], str]) -> str:
    """The board text with each pad on the net ``nets`` names by (reference, pad number), the others on none."""
    inserts = [
        (pad.end - 1, f' (net "{nets[key]}")')
        for footprint in spans(text).items
        if footprint.head == "footprint"
        for pad in footprint.items
        if pad.head == "pad" and (key := (_reference(footprint), pad.items[1].text)) in nets
    ]
    for at, insert in sorted(inserts, reverse=True):
        text = text[:at] + insert + text[at:]
    return text


def move_pin(netlist_text: str, ref: str, pin: str) -> str:
    """The netlist text with pin ``pin`` of ``ref`` renamed to ``999``, so its net loses that pin.

    KiCad writes a node over one line or several, so the match allows any whitespace between its parts.
    """
    pattern = rf'(\(node\s*\(ref "{re.escape(ref)}"\)\s*\(pin )"{re.escape(pin)}"\)'
    moved, count = re.subn(pattern, r'\1"999")', netlist_text)
    assert count == 1, f"node {ref}.{pin} found {count} times"
    return moved


def copy_real_board(dest: Path) -> Path:
    """Copy the real THT board, its schematics, project, rules, netlist and footprint libraries into ``dest``.

    Returns the copied board.
    """
    assert HAVE_REAL_BOARD, REAL_BOARD_SKIP_REASON
    dest.mkdir(parents=True, exist_ok=True)
    patterns = ("*.kicad_pcb", "*.kicad_sch", "*.kicad_pro", "*.kicad_dru", "*.net", "fp-lib-table")
    for pattern in patterns:
        for source in REAL_BOARD_DIR.glob(pattern):
            shutil.copy2(source, dest / source.name)
    for library in REAL_BOARD_DIR.glob("*.pretty"):
        shutil.copytree(library, dest / library.name, dirs_exist_ok=True)
    return dest / f"{REAL_BOARD_STEM}.kicad_pcb"


def pad_nets(board: Path) -> list[str]:
    """The net name on every pad of every footprint of ``board``, as the file writes it."""
    return [
        net.items[1].text
        for footprint in spans(board.read_text(encoding="utf-8")).items
        if footprint.head == "footprint"
        for pad in footprint.items
        if pad.head == "pad"
        for net in pad.items
        if net.head == "net"
    ]


def resaved(board: Path) -> Path:
    """A copy of ``board`` that kicad-cli has loaded and saved again (``pcb upgrade --force``)."""
    copy = board.with_name(f"resaved-{board.name}")
    copy.write_bytes(board.read_bytes())
    kicad_cli("pcb", "upgrade", "--force", str(copy))
    return copy
