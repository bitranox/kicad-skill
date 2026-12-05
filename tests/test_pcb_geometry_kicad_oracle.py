"""The board geometry reader against KiCad's own exports of the same board file.

Three oracles, all from kicad-cli 10:

* ``pcb export pos --format csv --units mm``: each footprint's origin, angle and side. Calibrated
  on these boards: ``PosX`` is the file's x and ``PosY`` its y negated (the export is y-up), both
  from the file's origin (no ``--use-drill-file-origin``); ``Rot`` is the footprint's angle as
  written, on the bottom side too (no ``--bottom-negate-x``); footprints marked
  ``exclude_from_pos_files`` are left out.
* ``pcb export ipcd356``: every pad's board position, net, rotation and access side. Units are
  0.0001 inch (``UNITS CUST 0``), y negated as above; the rotation is the pad's absolute angle
  taken clockwise, ``(360 - angle) % 360``, on both sides; access ``A01`` is top, ``A02`` bottom,
  ``A00`` both (a drilled pad). Vias are listed under the reference ``VIA``, and a record without a pad
  number (a via, a mounting hole) has a blank where the ``-`` and the number go.
* ``pcb export svg`` of ``F.SilkS``: each reference text drawn as stroke segments under ``<g
  class="stroked-text"><desc>R1</desc>``; the ink is the segments' extent widened by half the pen.
  Turned back upright about its anchor, the text box must match the ink's box on every side.
* ``pcb export ipc2581``: every track, the only export listing them. Under ``<LayerFeature
  layerRef="F.Cu">`` each net's ``<Set net="A">`` holds a ``<Line>`` per straight track and an
  ``<Arc>`` (start, end, centre) per arc track, each followed by its ``<LineDesc lineWidth>``; mm,
  y negated. A set naming a ``componentRef`` holds a footprint's own copper, not a track.

The bottom-side boards are made by KiCad itself (``FOOTPRINT.Flip`` through ``KICAD_PYTHON``), so
the reader is judged on a bottom part as KiCad writes it, not as a test wrote it.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import pytest
from board_fixtures import (
    HAVE_REAL_BOARD,
    REAL_BOARD_SKIP_REASON,
    Placed,
    copy_real_board,
    needs_cli_and_footprints,
    ring_board,
    write_board,
)
from kicad_fixtures import HAVE_KICAD, KICAD_PYTHON, kicad_cli, run_tool

from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.geometry import BoardGeometry, Side, TrackView, read_board
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.placement import Pivot, move_footprint

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

pytestmark = needs_cli_and_footprints

SMD = "Resistor_SMD:R_0805_2012Metric"
SOIC = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
#: One IPC-D-356 unit (0.0001 inch) in mm; a coordinate is rounded to it.
IPC_UNIT = 0.00254
TOLERANCE = IPC_UNIT  # half a unit of rounding on each side
needs_pcbnew = pytest.mark.skipif(not HAVE_KICAD, reason="KiCad's Python (KICAD_PYTHON) with its board module missing")

FLIP = """
import sys
import pcbnew
board = pcbnew.LoadBoard(sys.argv[1])
for ref in sys.argv[3:]:
    fp = board.FindFootprintByReference(ref)
    fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
pcbnew.SaveBoard(sys.argv[2], board)
"""

_IPC_RECORD = re.compile(
    r"^(?P<code>3[1-6]7)(?P<net>.{14}).{3}(?P<ref>.{6})[- ](?P<pin>.{4}).*?A(?P<access>\d\d)"
    r"X(?P<x>[+-]\d{6})Y(?P<y>[+-]\d{6})X\d{4}Y\d{4}R(?P<rot>\d{3})"
)


@dataclass(frozen=True)
class IpcPad:
    """One IPC-D-356 record, in the board file's frame (mm, y down)."""

    ref: str
    pin: str
    net: str
    x: float
    y: float
    rotation: int
    access: str


def _ipc_pads(board: Path) -> list[IpcPad]:
    out = board.with_suffix(".ipc")
    kicad_cli("pcb", "export", "ipcd356", "-o", str(out), str(board))
    text = out.read_text(encoding="utf-8")
    assert "NNAME" not in text, "a net name too long for the record; these boards use short names"
    records = [m for line in text.splitlines() if (m := _IPC_RECORD.match(line))]
    assert records, "kicad-cli wrote no pad records"
    return [
        IpcPad(
            ref=m["ref"].strip(),
            pin=m["pin"].strip(),
            net="" if m["net"].strip() == "N/C" else m["net"].strip(),
            x=int(m["x"]) * IPC_UNIT,
            y=-int(m["y"]) * IPC_UNIT,
            rotation=int(m["rot"]),
            access=m["access"],
        )
        for m in records
    ]


_IPC2581_LAYER = re.compile(r'<LayerFeature layerRef="(?P<layer>[^"]+)"')
_IPC2581_SET = re.compile(r"<Set (?P<attrs>[^>]*)>")
_IPC2581_ATTR = re.compile(r'(\w+)="([^"]*)"')
_IPC2581_TRACK = re.compile(r"<(?P<kind>Line|Arc) (?P<attrs>[^>]*)>")
_IPC2581_WIDTH = re.compile(r'<LineDesc lineWidth="(?P<width>[-\d.]+)"')


@dataclass(frozen=True)
class TrackKey:
    """One track as both sides can state it: points and width in mm rounded to 1 um; ``centre`` only for an arc."""

    layer: str
    net: str
    start: tuple[float, float]
    end: tuple[float, float]
    width: float
    centre: tuple[float, float] | None


def _um(x: float, y: float) -> tuple[float, float]:
    return (round(x, 3), round(y, 3))


def _ipc2581_tracks(board: Path) -> Counter[TrackKey]:
    """KiCad's tracks from the IPC-2581 export, keyed like :func:`_track_keys`, in the board file's frame."""
    out = board.with_suffix(".xml")
    kicad_cli("pcb", "export", "ipc2581", "-o", str(out), str(board))
    layer, net, pending, found = "", None, None, Counter[TrackKey]()
    for row in out.read_text(encoding="utf-8").splitlines():
        if m := _IPC2581_LAYER.search(row):
            layer = m["layer"]
        if m := _IPC2581_SET.search(row):
            attrs = dict(_IPC2581_ATTR.findall(m["attrs"]))
            net = None if "componentRef" in attrs else attrs.get("net")
        if (m := _IPC2581_TRACK.search(row)) and layer.endswith(".Cu") and net is not None:
            pending = {k: float(v) for k, v in _IPC2581_ATTR.findall(m["attrs"]) if k.endswith(("X", "Y"))}
        if (m := _IPC2581_WIDTH.search(row)) and pending is not None:
            centre = _um(pending["centerX"], -pending["centerY"]) if "centerX" in pending else None
            start, end = _um(pending["startX"], -pending["startY"]), _um(pending["endX"], -pending["endY"])
            found[TrackKey(layer, net or "", start, end, round(float(m["width"]), 3), centre)] += 1
            pending = None
    return found


def _arc_centre(track: TrackView) -> Point:
    """The centre of the circle through an arc track's start, mid and end."""
    assert track.mid is not None
    (ax, ay), (bx, by), (cx, cy) = ((p.x, p.y) for p in (track.start, track.mid, track.end))
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    ux = ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d
    uy = ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d
    return Point(ux, uy)


def _track_keys(geometry: BoardGeometry) -> Counter[TrackKey]:
    keys = Counter[TrackKey]()
    for track in geometry.tracks:
        centre = _arc_centre(track) if track.is_arc else None
        start, end = _um(track.start.x, track.start.y), _um(track.end.x, track.end.y)
        tail = _um(centre.x, centre.y) if centre is not None else None
        keys[TrackKey(track.layer, track.net, start, end, round(track.width, 3), tail)] += 1
    return keys


def _pos(board: Path) -> dict[str, tuple[float, float, float, str]]:
    out = board.with_suffix(".csv")
    kicad_cli("pcb", "export", "pos", "--format", "csv", "--units", "mm", "-o", str(out), str(board))
    rows = csv.DictReader(io.StringIO(out.read_text(encoding="utf-8")))
    return {r["Ref"]: (float(r["PosX"]), -float(r["PosY"]), float(r["Rot"]), r["Side"]) for r in rows}


def _same_angle(a: float, b: float) -> bool:
    return abs((a - b + 180) % 360 - 180) < 1e-3


def _assert_footprints_match(geometry: BoardGeometry, board: Path) -> int:
    kicad = _pos(board)
    excluded = {fp.reference for fp in geometry.footprints if "exclude_from_pos_files" in fp.attributes}
    assert set(kicad) == {fp.reference for fp in geometry.footprints} - excluded
    for ref, (x, y, rot, side) in kicad.items():
        fp = geometry.footprint(ref)
        assert math.isclose(fp.position.x, x, abs_tol=1e-6) and math.isclose(fp.position.y, y, abs_tol=1e-6), ref
        assert _same_angle(fp.angle, rot), (ref, fp.angle, rot)
        assert fp.side is {"top": Side.FRONT, "bottom": Side.BACK}[side], ref
    return len(kicad)


def _ours(geometry: BoardGeometry) -> list[IpcPad]:
    """Our pads in the oracle's terms, numbers cut to the record's 4 characters.

    A pad on no copper layer (a paste-only aperture under a thermal pad) has no IPC record.
    """
    pads: list[IpcPad] = []
    for fp in geometry.footprints:
        for pad in (p for p in fp.pads if any(layer.endswith(".Cu") for layer in p.layers)):
            access = "00" if pad.drill is not None else ("02" if fp.side is Side.BACK else "01")
            rotation = round((360 - pad.angle) % 360) % 360
            pads.append(
                IpcPad(fp.reference, pad.number[:4], pad.net[:14], pad.centre.x, pad.centre.y, rotation, access)
            )
    return pads


def _same(theirs: IpcPad, ours: IpcPad) -> bool:
    return (
        (theirs.net, theirs.rotation, theirs.access) == (ours.net, ours.rotation, ours.access)
        and abs(theirs.x - ours.x) <= TOLERANCE
        and abs(theirs.y - ours.y) <= TOLERANCE
    )


def _assert_pads_match(geometry: BoardGeometry, board: Path) -> int:
    """Every pad of ours has its own KiCad record (a part may repeat a pad number), and none is left over."""
    kicad = [p for p in _ipc_pads(board) if p.ref != "VIA"]
    ours = _ours(geometry)
    assert len(ours) == len(kicad)
    left: dict[tuple[str, str], list[IpcPad]] = defaultdict(list)
    for record in kicad:
        left[record.ref, record.pin].append(record)
    for pad in ours:
        candidates = left[pad.ref, pad.pin]
        match = next((record for record in candidates if _same(record, pad)), None)
        assert match is not None, f"no KiCad record for our pad {pad} among {candidates}"
        candidates.remove(match)
    return len(kicad)


def _rotated_ring(tmp_path: Path) -> Path:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    text = board.read_text(encoding="utf-8")
    for ref, angle in (("R2", 30.0), ("R3", 90.0), ("R4", 180.0)):
        text = move_footprint(text, ref, rotate=angle, about=Pivot.ORIGIN).text
    board.write_text(text, encoding="utf-8")
    return board


def _flipped(board: Path, *refs: str) -> Path:
    out = board.with_name(f"flipped-{board.name}")
    done = run_tool([KICAD_PYTHON, "-c", FLIP, str(board), str(out), *refs], timeout=120)
    assert done.returncode == 0, done.stderr
    return out


def _mixed_board(tmp_path: Path) -> Path:
    parts = [
        Placed("R1", 10, 10),
        Placed("R2", 30, 12),
        Placed("R5", 12, 30, SMD),
        Placed("U1", 30, 32, SOIC),
        Placed("U2", 45, 40, SOIC),
    ]
    board = write_board(tmp_path / "mixed.kicad_pcb", parts)
    text = board.read_text(encoding="utf-8")
    for ref, angle in (("R2", 30.0), ("R5", 90.0), ("U1", 180.0), ("U2", -60.0)):
        text = move_footprint(text, ref, rotate=angle, about=Pivot.CENTRE).text
    board.write_text(text, encoding="utf-8")
    return board


def test_footprint_origins_angles_and_sides_match_the_position_export(tmp_path: Path) -> None:
    board = _mixed_board(tmp_path)
    assert _assert_footprints_match(read_board(board.read_text(encoding="utf-8")), board) == 5


def test_pad_centres_nets_and_angles_match_the_ipc_netlist(tmp_path: Path) -> None:
    board = _rotated_ring(tmp_path)
    geometry = read_board(board.read_text(encoding="utf-8"))
    assert {p.net for fp in geometry.footprints for p in fp.pads} == {"A", "B", "C", "D"}
    assert _assert_pads_match(geometry, board) == 8


def test_smd_pads_turned_by_any_angle_match_the_ipc_netlist(tmp_path: Path) -> None:
    board = _mixed_board(tmp_path)
    assert _assert_pads_match(read_board(board.read_text(encoding="utf-8")), board) == 2 + 2 + 2 + 8 + 8


def test_control_a_pad_moved_by_one_tenth_mm_is_caught(tmp_path: Path) -> None:
    board = _rotated_ring(tmp_path)
    geometry = read_board(board.read_text(encoding="utf-8"))
    fp = geometry.footprints[1]
    moved = replace(fp.pads[1], centre=Point(fp.pads[1].centre.x + 0.1, fp.pads[1].centre.y))
    bent = replace(fp, pads=(fp.pads[0], moved))
    wrong = replace(geometry, footprints=(geometry.footprints[0], bent, *geometry.footprints[2:]))
    with pytest.raises(AssertionError, match="no KiCad record"):
        _assert_pads_match(wrong, board)


@needs_pcbnew
def test_bottom_side_parts_as_kicad_flips_them_match_both_exports(tmp_path: Path) -> None:
    board = _flipped(_mixed_board(tmp_path), "R1", "R2", "R5", "U2")
    geometry = read_board(board.read_text(encoding="utf-8"))
    sides = {fp.reference: fp.side for fp in geometry.footprints}
    assert sides == {"R1": Side.BACK, "R2": Side.BACK, "R5": Side.BACK, "U1": Side.FRONT, "U2": Side.BACK}
    assert _assert_footprints_match(geometry, board) == 5
    assert _assert_pads_match(geometry, board) == 22


@needs_pcbnew
def test_bottom_side_pad_nets_match_the_ipc_netlist(tmp_path: Path) -> None:
    board = _flipped(_rotated_ring(tmp_path), "R1", "R3")
    assert _assert_pads_match(read_board(board.read_text(encoding="utf-8")), board) == 8


KICAD9_HEADER = '(version 20241229)\n\t(generator "pcbnew")\n\t(generator_version "9.0")'


def test_a_kicad_9_board_reads_its_nets_by_number_like_kicad(tmp_path: Path) -> None:
    # The ring board rewritten in KiCad 9's form: a net table, numbered pad nets, a via naming its net by number.
    text = ring_board(tmp_path / "ring.kicad_pcb").read_text(encoding="utf-8")
    numbers = {"A": 1, "B": 2, "C": 3, "D": 4}
    for name, number in numbers.items():
        text = text.replace(f'(net "{name}")', f'(net {number} "{name}")')
    table = "".join(f'\t(net {n} "{name}")\n' for name, n in [("", 0), *numbers.items()])
    via = '\t(via (at 50 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 3) (uuid "v-1"))\n'
    text = re.sub(
        r"\(version \d+\)\n\t\(generator \"[^\"]*\"\)\n\t\(generator_version \"[^\"]*\"\)", KICAD9_HEADER, text
    )
    text = text.replace("\t(setup)\n", "\t(setup)\n" + table, 1).replace("\t(gr_rect", via + "\t(gr_rect", 1)
    assert "(version 20241229)" in text and '(net 1 "A")' in text
    board = tmp_path / "kicad9.kicad_pcb"
    board.write_text(text, encoding="utf-8")
    geometry = read_board(text)
    assert _assert_pads_match(geometry, board) == 8
    (kicad_via,) = [p for p in _ipc_pads(board) if p.ref == "VIA"]
    assert (geometry.vias[0].net, kicad_via.net) == ("C", "C")


_SVG_TEXT = re.compile(r'<g class="stroked-text"><desc>(?P<text>[^<]*)</desc>(?P<body>.*?)</g>', re.DOTALL)
_SVG_POINT = re.compile(r"(?P<x>-?\d+(?:\.\d+)?) (?P<y>-?\d+(?:\.\d+)?)")
#: Font height, width, pen, justify, angle and side of each text the ink test draws (one footprint each).
TEXT_STYLES = [
    (1.0, 1.0, 0.15, "", 0, "F"),
    (1.27, 0.8, 0.2, "", 90, "F"),
    (2.0, 1.5, 0.3, "", 0, "F"),
    (1.0, 1.0, 0.15, "left", 0, "F"),
    (2.0, 1.5, 0.3, "right", 0, "F"),
    (1.0, 1.0, 0.3, "top", 0, "F"),
    (2.0, 1.5, 0.3, "bottom", 90, "F"),
    (1.0, 1.0, 0.15, "left top", 30, "F"),
    (1.0, 1.0, 0.15, "mirror", 0, "B"),
    (1.27, 1.0, 0.2, "left mirror", 90, "B"),
]
INK_WORDS = ["U3", "C10", "RV1", "J5"]
#: How far a text box may miss KiCad's ink, mm: the SVG's 4 decimals and the 1 nm rounding of the box.
INK_SLACK = 0.002


def _ink(svg: str) -> dict[str, list[tuple[float, float]]]:
    """Each stroked text's segment ends in the SVG, keyed by its text; mm, the board's own frame."""
    return {
        match["text"]: [(float(m["x"]), float(m["y"])) for m in _SVG_POINT.finditer(match["body"])]
        for match in _SVG_TEXT.finditer(svg)
    }


def _upright_box(points: Iterable[tuple[float, float]], anchor: Point, angle: float) -> Box:
    """The box around ``points`` in the text's own frame: turned back by its angle about its anchor."""
    upright = (turn((x - anchor.x, y - anchor.y), -angle) for x, y in points)
    return Box.around(Point(x, y) for x, y in upright)


def test_reference_text_boxes_hold_kicads_ink(tmp_path: Path) -> None:
    parts: list[str] = []
    pens: dict[str, tuple[float, float]] = {}
    for n, (height, width, pen, justify, angle, side) in enumerate(TEXT_STYLES):
        for m, word in enumerate(INK_WORDS):
            name = f"{word}{'ABCDEFGHKP'[n]}"  # a capital suffix: an underscore would reach below the line
            pens[name] = (pen, width)
            just = f" (justify {justify})" if justify else ""
            parts.append(
                f'\t(footprint "Lib:X" (layer "F.Cu") (at {15 + 12 * m} {8 + 10 * n})'
                f' (property "Reference" "{name}" (at 0 0 {angle}) (layer "{side}.SilkS")'
                f" (effects (font (size {height} {width}) (thickness {pen})){just})) (attr smd))\n"
            )
    board = tmp_path / "texts.kicad_pcb"
    board.write_text(
        ring_board(tmp_path / "base.kicad_pcb")
        .read_text(encoding="utf-8")
        .replace("\t(gr_rect", "".join(parts) + "\t(gr_rect", 1),
        encoding="utf-8",
    )
    kicad_cli(
        "pcb",
        "export",
        "svg",
        "--mode-single",
        "--layers",
        "F.SilkS,B.SilkS",
        "--exclude-drawing-sheet",
        "-o",
        str(tmp_path / "texts.svg"),
        str(board),
    )
    ink = _ink((tmp_path / "texts.svg").read_text(encoding="utf-8"))
    geometry = read_board(board.read_text(encoding="utf-8"))
    assert set(pens) <= set(ink)
    for name, (pen, width) in pens.items():
        text = geometry.footprint(name).reference_text
        assert text is not None
        box = _upright_box(((p.x, p.y) for p in text.outline.points), text.position, text.angle)
        strokes = _upright_box(ink[name], text.position, text.angle)
        drawn = (strokes.x0 - pen / 2, strokes.y0 - pen / 2, strokes.x1 + pen / 2, strokes.y1 + pen / 2)
        gaps = (box.x0 - drawn[0], box.y0 - drawn[1], drawn[2] - box.x1, drawn[3] - box.y1)
        assert all(abs(gap) <= INK_SLACK for gap in gaps), (name, width, [round(g, 3) for g in gaps])


def _arc_board(tmp_path: Path) -> Path:
    board = ring_board(tmp_path / "arcs.kicad_pcb")
    tracks = (
        '\t(arc (start 20 20) (mid 20.707107 20.292893) (end 21 21) (width 0.5) (layer "F.Cu") (net "A") (uuid "t1"))\n'
        '\t(arc (start 30 30) (mid 32 32) (end 30 34) (width 0.3) (layer "B.Cu") (net "B") (uuid "t2"))\n'
        '\t(segment (start 21 21) (end 25 21) (width 0.5) (layer "F.Cu") (net "A") (uuid "t3"))\n'
    )
    text = board.read_text(encoding="utf-8")
    assert text.count("\t(gr_rect") == 1
    board.write_text(text.replace("\t(gr_rect", tracks + "\t(gr_rect", 1), encoding="utf-8")
    return board


def test_tracks_and_arc_tracks_match_the_ipc2581_export(tmp_path: Path) -> None:
    board = _arc_board(tmp_path)
    geometry = read_board(board.read_text(encoding="utf-8"))
    theirs = _ipc2581_tracks(board)
    assert sum(theirs.values()) == 3
    assert _track_keys(geometry) == theirs
    for arc in (t for t in geometry.tracks if t.is_arc):
        centre = _arc_centre(arc)
        radius = math.hypot(arc.start.x - centre.x, arc.start.y - centre.y)
        assert all(math.isclose(math.hypot(p.x - centre.x, p.y - centre.y), radius, abs_tol=1e-5) for p in arc.points)


def test_control_a_track_moved_by_one_tenth_mm_is_caught(tmp_path: Path) -> None:
    board = _arc_board(tmp_path)
    geometry = read_board(board.read_text(encoding="utf-8"))
    first, *rest = geometry.tracks
    moved = replace(first, end=Point(first.end.x + 0.1, first.end.y))
    assert _track_keys(replace(geometry, tracks=(moved, *rest))) != _ipc2581_tracks(board)


@pytest.mark.skipif(not HAVE_REAL_BOARD, reason=REAL_BOARD_SKIP_REASON)
def test_a_real_board_matches_its_exports(tmp_path: Path) -> None:
    board = copy_real_board(tmp_path / "real")
    geometry = read_board(board.read_text(encoding="utf-8"))
    assert _assert_footprints_match(geometry, board) > 30
    assert _assert_pads_match(geometry, board) > 200
    kicad_vias = [p for p in _ipc_pads(board) if p.ref == "VIA"]
    assert len(kicad_vias) == len(geometry.vias)
    ours = Counter((v.net[:14], round(v.position.x / IPC_UNIT), round(v.position.y / IPC_UNIT)) for v in geometry.vias)
    theirs = Counter((v.net, round(v.x / IPC_UNIT), round(v.y / IPC_UNIT)) for v in kicad_vias)
    assert ours == theirs
    tracks = _ipc2581_tracks(board)
    assert sum(tracks.values()) > 100
    assert _track_keys(geometry) == tracks
