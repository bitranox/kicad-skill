"""A stand-in for a user's schematic generator: draws a small design with kicad_skill and writes it beside ROOT.

The judge of a schematic review runs a user's program; the tests run this one in its place. It draws the chain
IN - R1 - MID - R2 - OUT on the root sheet with a resistor symbol of its own (no KiCad library needed), checks it,
and calls ``Schematic.write(ROOT)``, so the change list and the output folder reach it only through the two
variables, as they reach a real generator. A mode makes it misbehave the way a real one can::

    python stand_in_generator.py ROOT [MODE] [--pid-file FILE] [--noise LINES]

* ``honest`` (the default): draw and write;
* ``extra-part``: draw R3 as well, so its netlist differs from the chain's;
* ``crossing``: draw R3 below R2 with its X wire running under R2, so R2 moved 6 grid steps down crosses it twice;
* ``ignores-out``: drop both variables before writing, as a kicad_skill older than the change list would, so the
  sheets go beside ROOT and no receipt is written into the judge's folder;
* ``cleans-real``: delete every sheet beside ROOT, then write as ``honest`` does;
* ``no-receipt``: write, then delete the receipt;
* ``protocol-2``: write, then turn the receipt's protocol into 2;
* ``old-protocol``: as ``protocol-2``, the receipt also naming kicad_skill :data:`OTHER_VERSION` as its writer;
* ``old-shape``: write, then name :data:`OTHER_VERSION` as the writer and add a field this receipt lacks, as a
  kicad_skill of another version could;
* ``fails``: print ``--noise`` lines and a last line to stderr and exit 3;
* ``hangs``: start a child that sleeps (its pid written to ``--pid-file``), then sleep: the judge must stop both.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from kicad_skill.domain.schematic.symbols import SymbolLibrary
from kicad_skill.schematic import Netlist, Orientation, Part, Schematic

#: The resistor: Device:R's pins and body (pin 1 above, pin 2 below its centre), nothing else.
LIBRARY = """(kicad_symbol_lib
	(version 20241209)
	(symbol "R"
		(property "Reference" "R" (at 2.032 0 90))
		(property "Value" "R" (at 0 0 90))
		(symbol "R_0_1"
			(rectangle (start -1.016 -2.54) (end 1.016 2.54))
		)
		(symbol "R_1_1"
			(pin passive line (at 0 3.81 270) (length 1.27) (name "") (number "1"))
			(pin passive line (at 0 -3.81 90) (length 1.27) (name "") (number "2"))
		)
	)
)
"""

#: Where R2 sits; a change list moves it from here.
R2_AT = (76.2, 50.8)

#: The kicad_skill version the ``old-*`` modes name as the receipt's writer.
OTHER_VERSION = "0.0.1-other"

#: The last line a failing run prints to stderr.
FAILURE = "stand-in generator: the drawing failed"

MODES = (
    "honest",
    "extra-part",
    "crossing",
    "ignores-out",
    "cleans-real",
    "no-receipt",
    "protocol-2",
    "old-protocol",
    "old-shape",
    "fails",
    "hangs",
)

#: What the receipt-editing modes change in the receipt's JSON.
_RECEIPT_EDITS: dict[str, dict[str, object]] = {
    "protocol-2": {"protocol": 2},
    "old-protocol": {"protocol": 2, "kicad_skill": OTHER_VERSION},
    "old-shape": {"kicad_skill": OTHER_VERSION, "moved_by": "a later field"},
}


class _Source:
    """The symbol library, from the text above."""

    def library_text(self, library: str) -> str:
        if library != "Stand":
            raise LookupError(f"symbol library {library!r} not found")
        return LIBRARY


def _hang(pid_file: Path) -> None:
    # The child outlives its parent's own sleep, so only a kill of the whole tree ends it within a test.
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    pid_file.write_text(str(sleeper.pid), encoding="utf-8")
    time.sleep(120)


def _fail(noise: int) -> None:
    for line in range(noise):
        print(f"noise line {line}", file=sys.stderr)
    print(FAILURE, file=sys.stderr)
    raise SystemExit(3)


def _draw(mode: str) -> Schematic:
    pins = {"R1": {"1": "IN", "2": "MID"}, "R2": {"1": "MID", "2": "OUT"}}
    if mode == "extra-part":
        pins["R3"] = {"1": "OUT", "2": "IN"}
    if mode == "crossing":
        pins["R3"] = {"1": "X", "2": "Y"}
    parts = {ref: Part(ref, "1k", f"FP:{ref}", "Stand:R", nets) for ref, nets in pins.items()}
    nets: dict[str, set[tuple[str, str]]] = {}
    for ref, by_pin in pins.items():
        for pin, net in by_pin.items():
            nets.setdefault(net, set()).add((ref, pin))
    design = Schematic(Netlist(parts, {n: frozenset(m) for n, m in nets.items()}), SymbolLibrary(_Source()))
    sheet, flat = design.root, Orientation(rotation=90)
    r1, r2 = sheet.place("R1", (50.8, 50.8), orient=flat), sheet.place("R2", R2_AT, orient=flat)
    sheet.wire(r1["1"], (38.1, 50.8))
    sheet.label("IN", (38.1, 50.8), rotation=180)
    sheet.wire(r1["2"], r2["1"])
    sheet.label("MID", (63.5, 50.8))
    sheet.wire(r2["2"], (88.9, 50.8))
    sheet.label("OUT", (88.9, 50.8))
    if mode == "extra-part":
        r3 = sheet.place("R3", (101.6, 63.5))
        sheet.label("OUT", r3["1"])
        sheet.label("IN", r3["2"])
    if mode == "crossing":
        r3 = sheet.place("R3", (68.58, 63.5))
        sheet.wire(r3["1"], (68.58, 55.88), (83.82, 55.88))
        sheet.label("X", (83.82, 55.88))
        sheet.wire(r3["2"], (68.58, 71.12))
        sheet.label("Y", (68.58, 71.12))
    if problems := design.problems():
        raise SystemExit(f"stand-in generator: {problems}")
    return design


def _receipt() -> Path:
    return Path(os.environ["KICAD_SKILL_DESIGN_OUT"]) / "drag-receipt.json"


def main() -> None:
    """Draw and write, or misbehave as the mode says."""
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("mode", nargs="?", default="honest", choices=MODES)
    parser.add_argument("--pid-file", type=Path)
    parser.add_argument("--noise", type=int, default=0)
    args = parser.parse_args()
    if args.mode == "hangs":
        _hang(args.pid_file)
    if args.mode == "fails":
        _fail(args.noise)
    design = _draw(args.mode)
    if args.mode == "cleans-real":
        for sheet in args.root.parent.glob("*.kicad_sch"):
            sheet.unlink()
    if args.mode == "ignores-out":
        os.environ.pop("KICAD_SKILL_DESIGN_OUT", None)
        os.environ.pop("KICAD_SKILL_SHEET_CHANGES", None)
    design.write(args.root)
    if args.mode == "no-receipt":
        _receipt().unlink()
    if edits := _RECEIPT_EDITS.get(args.mode):
        held = json.loads(_receipt().read_text(encoding="utf-8"))
        _receipt().write_text(json.dumps({**held, **edits}), encoding="utf-8")


if __name__ == "__main__":
    main()
