"""The window picture against KiCad: a board place lands on the pixel it should, read back from the PNG itself.

The ring board's R4 pad 1 is a round THT pad (1.6 mm, drill 0.8 mm) at (40, 40). A window of radius 5 is 800 px
wide, so 80 px per mm: a window centred 1 mm right of the pad shows its white drill hole 80 px left of the centre,
one centred 1 mm below it 80 px above. The pixels are decoded with the standard library (zlib and the PNG filters),
so the test reads what a viewer would show, not the SVG that produced it.
"""

from __future__ import annotations

import json
import struct
import zlib
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board

from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.operations.board_area import AreaData, report_board_area

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

RGBA = tuple[int, int, int, int]

HOLE: RGBA = (255, 255, 255, 255)
CROSS: RGBA = (255, 0, 255, 255)
BACKGROUND: RGBA = (16, 16, 16, 255)
BACK_COPPER: RGBA = (77, 127, 196, 255)

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RGBA_COLOUR = 6
_BYTES = 4
_SUB, _UP, _AVERAGE, _PAETH = 1, 2, 3, 4


def _rows(png: bytes) -> list[bytes]:
    """The RGBA rows of an 8-bit RGBA PNG, unfiltered."""
    assert png[:8] == _SIGNATURE
    pos, width, data = 8, 0, b""
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos : pos + 8])
        body = png[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, _, depth, colour = struct.unpack(">IIBB", body[:10])
            assert (depth, colour) == (8, _RGBA_COLOUR)
        elif kind == b"IDAT":
            data += body
    raw = zlib.decompress(data)
    stride = width * _BYTES
    rows: list[bytes] = []
    above = bytes(stride)
    for start in range(0, len(raw), stride + 1):
        above = _unfilter(raw[start], bytearray(raw[start + 1 : start + 1 + stride]), above)
        rows.append(above)
    return rows


def _unfilter(kind: int, line: bytearray, above: bytes) -> bytes:
    for x in range(len(line)):
        left = line[x - _BYTES] if x >= _BYTES else 0
        corner = above[x - _BYTES] if x >= _BYTES else 0
        line[x] = (line[x] + _predict(kind, left, above[x], corner)) & 0xFF
    return bytes(line)


def _predict(kind: int, left: int, up: int, corner: int) -> int:
    if kind == _SUB:
        return left
    if kind == _UP:
        return up
    if kind == _AVERAGE:
        return (left + up) // 2
    if kind == _PAETH:
        guess = left + up - corner
        near = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))
        return near[2]
    return 0


def _pixel(rows: list[bytes], x: int, y: int) -> RGBA:
    red, green, blue, alpha = rows[y][x * _BYTES : (x + 1) * _BYTES]
    return (red, green, blue, alpha)


@pytest.mark.parametrize(
    ("centre", "hole"),
    [((41.0, 40.0), (320, 400)), ((40.0, 41.0), (400, 320)), ((39.0, 39.0), (480, 480))],
    ids=["pad-left", "pad-above", "pad-below-right"],
)
def test_the_window_shows_a_board_place_on_its_own_pixel(
    tmp_path: Path, centre: tuple[float, float], hole: tuple[int, int]
) -> None:
    board = ring_board(tmp_path / "p.kicad_pcb")
    outcome = report_board_area(board, centre, radius=5.0, render=tmp_path / "w.png")
    assert isinstance(outcome.data, AreaData)
    assert outcome.data.render == str(tmp_path / "w.png")
    rows = _rows((tmp_path / "w.png").read_bytes())
    assert (len(rows), len(rows[0]) // _BYTES) == (800, 800)
    assert _pixel(rows, *hole) == HOLE
    assert _pixel(rows, 400, 400) == CROSS
    assert _pixel(rows, 0, 0) == BACKGROUND


def test_the_colours_are_kicads_own_whatever_theme_the_users_editor_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user theme with green copper, planted in a config folder kicad-cli reads, does not reach the picture."""
    version = run_kicad_cli(["version"]).checked().stdout.strip()
    config = tmp_path / "config" / ".".join(version.split(".")[:2])
    (config / "colors").mkdir(parents=True)
    editor = {"appearance": {"color_theme": "planted"}}
    green = {
        "meta": {"name": "planted", "version": 5},
        "board": {"copper": {"f": "rgb(0, 255, 0)", "b": "rgb(0, 200, 0)"}},
    }
    (config / "pcbnew.json").write_text(json.dumps(editor), encoding="utf-8")
    (config / "colors" / "planted.json").write_text(json.dumps(green), encoding="utf-8")
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "config"))
    board = ring_board(tmp_path / "p.kicad_pcb")
    report_board_area(board, (39.0, 39.0), radius=5.0, render=tmp_path / "w.png")
    rows = _rows((tmp_path / "w.png").read_bytes())
    assert _pixel(rows, 480 + 48, 480) == BACK_COPPER
