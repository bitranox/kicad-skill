"""What the schematic and footprint tests share: KiCad's presence, a netlist builder, a small footprint.

Tests that need KiCad itself (kicad-cli, the installed symbol or footprint libraries, or a Python
that imports pcbnew) carry the ``kicad`` marker and skip, naming what is missing,
on a machine without it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kicad_skill.schematic import Netlist, Part, PinRef

SYSTEM_SYMBOL_DIR = Path("/usr/share/kicad/symbols")
STOCK = Path(os.environ.get("KICAD10_FOOTPRINT_DIR", "/usr/share/kicad/footprints"))
TO220_FLAT = STOCK / "Package_TO_SOT_THT.pretty" / "TO-220-3_Horizontal_TabDown.kicad_mod"
KICAD_PYTHON = os.environ.get("KICAD_PYTHON", "/usr/bin/python3")
KICAD_CLI = shutil.which("kicad-cli") or ""


def run_tool(argv: list[str], *, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """Run kicad-cli, KiCad's Python, a KiCad editor or this package's CLI with arguments a test built.

    Output is captured as text.
    """
    # Trust boundary: argv[0] is kicad-cli (found by shutil.which), KICAD_PYTHON, `timeout` (found by
    # shutil.which) wrapping xvfb-run and a KiCad editor, or sys.executable running `-m kicad_skill`; every
    # other argument is a literal or a path the test built under tmp_path; no user input reaches it.
    return subprocess.run(  # noqa: S603 - argv[0] is kicad-cli, KICAD_PYTHON, timeout or sys.executable
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=timeout
    )


def kicad_cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run ``kicad-cli`` with ``args`` and require it to succeed."""
    done = run_tool([KICAD_CLI, *args])
    assert done.returncode == 0, f"kicad-cli {' '.join(args)} exited {done.returncode}: {done.stdout}{done.stderr}"
    return done


def _python_has_pcbnew() -> bool:
    return Path(KICAD_PYTHON).is_file() and run_tool([KICAD_PYTHON, "-c", "import pcbnew"], timeout=60).returncode == 0


HAVE_LIBRARY = (SYSTEM_SYMBOL_DIR / "Device.kicad_sym").is_file() or "KICAD10_SYMBOL_DIR" in os.environ
HAVE_KICAD_CLI = bool(KICAD_CLI)
HAVE_STOCK = TO220_FLAT.is_file()
HAVE_KICAD = HAVE_STOCK and HAVE_KICAD_CLI and _python_has_pcbnew()

needs_library = [
    pytest.mark.kicad,
    pytest.mark.skipif(not HAVE_LIBRARY, reason="no KiCad symbol libraries installed (set KICAD10_SYMBOL_DIR)"),
]
needs_kicad_cli = [
    pytest.mark.kicad,
    pytest.mark.skipif(not (HAVE_LIBRARY and HAVE_KICAD_CLI), reason="kicad-cli or the KiCad symbol libraries missing"),
]
needs_kicad = [
    pytest.mark.kicad,
    pytest.mark.skipif(
        not HAVE_KICAD,
        reason="kicad-cli, the stock footprint libraries or a Python importing pcbnew (KICAD_PYTHON) missing",
    ),
]


def make_netlist(parts: dict[str, tuple[str, str]], nets: dict[str, set[PinRef]]) -> Netlist:
    """A netlist from ``{ref: (lib_id, value)}`` and ``{net: {(ref, pin), ...}}``."""
    pins: dict[str, dict[str, str]] = {ref: {} for ref in parts}
    for net, members in nets.items():
        for ref, pin in members:
            pins[ref][pin] = net
    built = {ref: Part(ref, value, f"FP:{ref}", lib_id, pins[ref]) for ref, (lib_id, value) in parts.items()}
    return Netlist(built, {n: frozenset(m) for n, m in nets.items()})


def divider_netlist() -> Netlist:
    """VIN -> R1 -> OUT -> R2 -> GND, C1 from OUT to GND, U1 a 7805 fed from VIN."""
    return make_netlist(
        {
            "R1": ("Device:R", "10k"),
            "R2": ("Device:R", "4k7"),
            "C1": ("Device:C", "100n"),
            "U1": ("Regulator_Linear:L7805", "L7805"),
        },
        {
            "VIN": {("R1", "1"), ("U1", "1")},
            "OUT": {("R1", "2"), ("R2", "1"), ("C1", "1")},
            "GND": {("R2", "2"), ("C1", "2"), ("U1", "2")},
            "+5V": {("U1", "3")},
        },
    )


# A cut-down stock footprint: two leads, an unplated screw hole, silkscreen, courtyard and fab outlines.
SMALL = """(footprint "Small_TabDown"
	(version 20260206)
	(generator "kicad-footprint-generator")
	(layer "F.Cu")
	(descr "test part")
	(property "Reference" "REF**"
		(at 1 -12 0)
		(layer "F.SilkS")
		(uuid "11111111-1111-1111-1111-111111111111")
		(effects (font (size 1 1) (thickness 0.15)))
	)
	(property "Value" "Small_TabDown"
		(at 1 2 0)
		(layer "F.Fab")
		(uuid "22222222-2222-2222-2222-222222222222")
		(effects (font (size 1 1) (thickness 0.15)))
	)
	(attr through_hole)
	(fp_line (start -2 -10) (end 4 -10) (stroke (width 0.12) (type solid)) (layer "F.SilkS")
		(uuid "33333333-3333-3333-3333-333333333333"))
	(fp_line (start -2.2 -10.2) (end 4.2 -10.2) (stroke (width 0.05) (type solid)) (layer "F.CrtYd")
		(uuid "44444444-4444-4444-4444-444444444444"))
	(fp_rect (start -2 -10) (end 4 -2) (stroke (width 0.1) (type solid)) (fill no) (layer "F.Fab")
		(uuid "55555555-5555-5555-5555-555555555555"))
	(pad "" np_thru_hole circle (at 1 -8) (size 3 3) (drill 3) (layers "*.Cu" "*.Mask"))
	(pad "1" thru_hole rect (at 0 0) (size 1.5 1.5) (drill 0.8) (layers "*.Cu" "*.Mask"))
	(pad "2" thru_hole oval (at 2 0) (size 1.5 1.5) (drill 0.8) (layers "*.Cu" "*.Mask"))
	(embedded_fonts no)
)
"""
