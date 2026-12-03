"""KiCad itself reads a written footprint the way the model wrote it.

pcbnew runs in KiCad's own Python (a subprocess: its module binds to the interpreter it
links, not to this venv) and reports every pad as KiCad sees it; kicad-cli must load and
render the library.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypedDict, cast

import pytest
from kicad_fixtures import KICAD_CLI, KICAD_PYTHON, TO220_FLAT, needs_kicad, run_tool

from kicad_skill.footprint import Box, Footprint, Heatsink, ViaGrid, heatsink_pad, write_footprint

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad

_REPORT = """
import json, sys, pcbnew
lib, name = sys.argv[1], sys.argv[2]
fp = pcbnew.PCB_IO_MGR.FindPlugin(pcbnew.PCB_IO_MGR.KICAD_SEXP).FootprintLoad(lib, name)
pads = []
for p in fp.Pads():
    box = p.GetBoundingBox()
    pads.append({"number": p.GetNumber(), "attribute": int(p.GetAttribute()), "drill": pcbnew.ToMM(p.GetDrillSize().x),
                 "zone": int(p.GetLocalZoneConnection()),
                 "box": [pcbnew.ToMM(box.GetLeft()), pcbnew.ToMM(box.GetTop()),
                         pcbnew.ToMM(box.GetRight()), pcbnew.ToMM(box.GetBottom())]})
print(json.dumps({"name": fp.GetFPIDAsString(), "pads": pads,
                  "pth": int(pcbnew.PAD_ATTRIB_PTH), "full": int(pcbnew.ZONE_CONNECTION_FULL)}))
"""


class PadReport(TypedDict):
    number: str
    attribute: int
    drill: float
    zone: int
    box: list[float]


class Report(TypedDict):
    name: str
    pads: list[PadReport]
    pth: int
    full: int


TAB = Box(-2.46, -19.46, 7.54, -3.81)
COPPER = Box(TAB.x0 - 3.0, TAB.y0 - 3.0, TAB.x1 + 3.0, TAB.y1)


def _build(tmp_path: Path) -> Path:
    fp = Footprint.load(TO220_FLAT)
    fp.rename("TO-220-3_Horizontal_TabDown_Heatsink")
    heatsink_pad(
        fp,
        hole=fp.pad("", kind="np_thru_hole"),
        heatsink=Heatsink(number="2", copper=COPPER, vias=ViaGrid(drill=0.3, pad=0.6, pitch=1.5, keep_clear=2.5)),
    )
    return write_footprint(fp, tmp_path / "test.pretty")


def _pcbnew_report(path: Path) -> Report:
    done = run_tool([KICAD_PYTHON, "-c", _REPORT, str(path.parent), path.stem])
    assert done.returncode == 0, done.stdout + done.stderr
    return cast("Report", json.loads(done.stdout.strip().splitlines()[-1]))


def test_pcbnew_reads_the_heatsink_pad_as_plated_solid_gnd_copper_over_the_whole_box(tmp_path: Path) -> None:
    report = _pcbnew_report(_build(tmp_path))
    pads = report["pads"]
    big = [p for p in pads if p["drill"] == 3.5]
    assert len(big) == 1
    assert (big[0]["number"], big[0]["attribute"], big[0]["zone"]) == ("2", report["pth"], report["full"])
    assert big[0]["box"] == pytest.approx([COPPER.x0, COPPER.y0, COPPER.x1, COPPER.y1], abs=1e-4)  # KiCad's nm grid


def test_pcbnew_reads_every_via_as_a_plated_solid_pad_2(tmp_path: Path) -> None:
    report = _pcbnew_report(_build(tmp_path))
    pads = report["pads"]
    vias = [p for p in pads if p["drill"] == 0.3]
    assert len(vias) == 123
    assert {(v["number"], v["attribute"], v["zone"]) for v in vias} == {("2", report["pth"], report["full"])}


def test_kicad_cli_loads_and_renders_the_written_library(tmp_path: Path) -> None:
    path = _build(tmp_path)
    out = tmp_path / "svg"
    out.mkdir()  # kicad-cli does not create it, and exits 0 anyway when it cannot write the file
    done = run_tool([KICAD_CLI, "fp", "export", "svg", "--footprint", path.stem, "-o", str(out), str(path.parent)])
    assert done.returncode == 0, done.stdout + done.stderr
    assert [p.name for p in out.glob("*.svg")] == [f"{path.stem}.svg"]
