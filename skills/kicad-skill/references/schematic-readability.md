# Schematic readability

How a schematic drawn from code should look so a person can follow the circuit, and the procedure to turn a
netlist-style schematic (every pin on its own net label) into a readable one without changing a single connection.

KiCad does not care how a schematic looks; people do. A sheet where every pin ends in a label is electrically correct
and unreadable. The goal is a page where each functional block is drawn as a circuit and only the connections between
blocks use labels.

## Conventions

1. One block per function. Examples: power input with protection; regulator; MCU with its decoupling, crystal and
   reset; programming header; each analog front end; each output driver; LEDs and buttons.
   - Each block sits in its own area of the sheet with a title: `sheet.frame(top_left, bottom_right, "Power input")`.
   - When a page gets crowded (more than about 60 symbols, or A3 is full), split it into one sheet per block.
2. Inside a block, use wires. Draw the circuit as it works: input on the left, output on the right, higher voltage at
   the top, GND at the bottom. Feedback dividers, gate networks, switching loops and filter chains are wired, never
   drawn as pairs of labels.
3. Rails use power symbols. GND, +5V, +3V3 and the like are `power:` symbols (`sheet.power("GND", at)`), pointing up
   for supplies and down for ground, not net labels. A rail made inside a block (the regulator's output) gets a power
   symbol at that output, so the rail reads the same everywhere.
4. Labels only between blocks.
   - On one sheet: local labels (`sheet.label(name, at)`), at the block edge on a short wire, not at the pin.
   - Name them by function (`ADC_IN`, `PWM_OUT`, `ISP_SCK`), not by pin.
   - Never give a label the name of a power net: it joins that net and confuses the reader.
5. MCU and connector pins may carry labels directly at the pin, because that is where blocks meet. Group them by
   function (programming, analog, PWM) along the pin side.
6. Decoupling at the pin it serves: the 100 nF capacitor is drawn next to its supply pin with a wire, then the bulk
   capacitor, then the GND symbol. One capacitor per supply pin, in pin order.
7. Pull-ups, series resistors and RC filters sit at the pin or label they belong to, wired, not in a corner.
8. Grid and geometry:
   - Everything on the 1.27 mm grid. `Sheet` refuses a point off the grid (`ValueError`).
   - Wires are orthogonal; `sheet.wire(a, b, first="h")` adds one corner between two points not in line.
   - A junction dot at every T. `Sheet` adds one wherever three wire ends meet or a wire ends on the middle of another.
   - No wire runs through a pin; `Sheet` reports a pin lying on the middle of a wire as a problem.
   - No four-way junctions: offset them into two T junctions.
   - Text never overlaps a wire or another part. Choose the side of each part's reference and value with
     `place(..., fields="right" | "left" | "above" | "below" | "auto")`.
9. Every unused pin gets a no-connect flag (`sheet.no_connect(u3["7"])`), and ERC must pass with 0 errors; every ERC
   warning that stays is explained in the notes. A rail that enters through a connector gets a `PWR_FLAG`
   (`sheet.power_flag(at)`): only a power-output pin drives a rail for ERC, and a connector's passive pin does not, so
   without the flag ERC reports `power_pin_not_driven` there.
10. Values stay visible: the value, plus the voltage rating or the 1 % tolerance where it matters. Ordering numbers
    (LCSC, MPN) are hidden fields. Part selection: see `fab-jlcpcb.md`.
11. Explanations that do not belong to one part (operating range, why a value was chosen) go in the notes area left of
    the title block: `sheet.notes("Notes", [...])`.

## Drawing a sheet from code

`kicad_skill.schematic.Sheet` draws one sheet from the board's netlist. Each part's reference, value, footprint and
symbol come from the netlist and the installed KiCad symbol libraries; you choose positions and wires.

```python
from pathlib import Path

from kicad_skill.schematic import Orientation, Sheet, read_netlist

sheet = Sheet(read_netlist(Path("board.net")), project="board", title="Power input", paper="A4")
r1 = sheet.place("R1", (50.8, 50.8), orient=Orientation(0))
sheet.wire(r1["1"], (50.8, 40.64))
sheet.power("+5V", (50.8, 40.64))
sheet.wire(r1["2"], (50.8, 60.96))
sheet.power("GND", (50.8, 60.96))
sheet.frame((38.1, 33.02), (63.5, 66.04), "Power input")
sheet.position_on_page()
for problem in sheet.problems():
    print(problem)
sheet.write(Path("power.kicad_sch"))  # raises SheetError while problems() is not empty
```

- `place(ref, at, orient=Orientation(rotation, mirror), unit=1, fields="auto")` returns the placed pins by number;
  `r1["1"]` is the sheet position of pin 1. Rotation is counterclockwise in quarter turns; `mirror` is KiCad's
  left-right flip, applied after the turn. Do not compute pin positions by hand.
- `wire(*points, first="h")`, `label(name, at, rotation=0)`, `power(name, at, rotation=0)` and
  `frame(top_left, bottom_right, title)` add drawing items.
- `no_connect(at)` puts a no-connect flag on the pin at `at` (`u3["7"]`); the netlist must leave that pin open (in no
  net, or alone in its net).
- `power_flag(at, rotation=0)` puts KiCad's `power:PWR_FLAG` at `at`, which must be a wire end, a pin, a label or a
  power symbol on the rail. The flag names no net. Use it, never `power("PWR_FLAG", at)`: `power()` names a net after
  its symbol.
- `position_on_page()` moves the whole drawing above the title block, centred, on the grid; call it after drawing.
- `problems()` lists every way the drawing disagrees with the netlist: a wire joining two nets, a net drawn in two
  pieces, a pin left unconnected that the netlist connects (a pin the netlist leaves open is no problem), a label
  naming the wrong net, a part placed twice, a loose wire end, a no-connect flag on no pin or on a connected pin, a
  power flag that touches nothing or sits on the middle of a wire.
- `write(path, force=False)` writes the `.kicad_sch` through the write guard and raises `SheetError` with every
  problem while the list is not empty. An unchanged file is left untouched; a changed one is refused while KiCad has
  it open, or while it holds uncommitted changes and `force` is not set (`WriteRefusedError`).

What `Sheet` does not do yet: hierarchical sheets, hierarchical and global labels. A design that needs them is split
by hand or finished in KiCad.

## Restructuring a netlist-style schematic

1. Baseline.
   - Keep the old schematic (it is in git; otherwise copy it).
   - Export its netlist: `kicad-cli sch export netlist -o before.net old.kicad_sch`. This netlist is the truth the new
     drawing must reproduce, and the input `Sheet` reads.
2. Plan the blocks from the netlist and the design notes: which parts belong together, and which nets cross blocks
   (only those keep labels). Write the plan (blocks, page areas, signal flow) and show it to the user before drawing
   anything.
3. Draw one block at a time in code, as above. Run `problems()` after each block; fix every line before the next.
4. Prove that nothing changed electrically. `Sheet`'s own check is not the proof; KiCad's netlist is.
   - `kicad-cli sch export netlist -o after.net new.kicad_sch`
   - Compare the joined pin groups of both netlists, net names ignored:

     ```python
     from pathlib import Path

     from kicad_skill.schematic import read_netlist


     def joined(path: str) -> set[frozenset[tuple[str, str]]]:
         return {pins for pins in read_netlist(Path(path)).nets.values() if len(pins) > 1}


     assert joined("before.net") == joined("after.net")
     ```

   - `kicad-cli sch erc --format json --severity-all --exit-code-violations -o erc.json new.kicad_sch`: 0 errors;
     every remaining warning explained.
   - The user opens the sheet, checks it visually, and runs Update PCB from Schematic (F8). The board must show no
     changes except, at most, net names.
5. Repeat per block. Small steps keep each diff reviewable.

## Rules when touching schematic files

- KiCad must be closed while a schematic is written by code or edited as text. An open schematic editor overwrites the
  file on its next save, and the edit is lost without a warning.
- Never change a symbol's UUID or reference when rearranging: the board links footprints to symbols through them.
- Every `(uuid ...)` in a file must be unique.
- Power symbols are global: two GND symbols on different sheets are one net.
- Multi-unit parts (an op-amp package) are one instance per unit (`place(..., unit=n)`); the power pins belong to a
  unit of their own or to every unit, depending on the library symbol.
- Library pins are in y-up coordinates and the schematic is y-down; `place` does that conversion. A symbol's
  `(at x y angle)` turns it counterclockwise on screen, `(mirror x)` flips it vertically and `(mirror y)` horizontally.

Adapted from the `kicad-schematic` skill of forstnernoqq/kicad-claude-skills (Unlicense); see `THIRD_PARTY_NOTICES.md`.
