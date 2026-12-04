# Review: schematic reference follows the capacitor order, ByPin, Layout.wire and power_pin around

## references/schematic-readability.md

- [x] Rule 5: the smallest capacitor nearest the pin it serves on a regulator's input and output, why (the drawing
      says which connection must be shortest), how `Layout.chain` orders hung single capacitors, `keep_order=True`,
      and lint `decoupling-order` with the value notations it reads.
- [x] Rule 3 and the helper table: `layout.wire(*points)` for hand-made branches and bends, counted by `frame()`.
- [x] Rule 12 and the paragraph after the helper table: the helpers keep clear of parts and text, not of wires;
      read every lint finding, info included.
- [x] Rule 16: a local label sits above its wire, a hierarchical one is centred on it; on 2.54 mm pins move the
      hierarchical label past the local label's text on a longer stub, name its shape; example added.
- [x] Helper table: `part(..., at=ByPin(pin, point), unit=)`, `wire(*points)`, `power_pin(..., around=)`.
- [x] SKILL.md unchanged: no pointer changes.

## Executed

- [x] Every python block of the page, run against the worktree package with a fixture netlist: design example
      writes board, mcu and power sheets; power sheet x: C1 127.0, C2 144.78, U1 162.56, C4 190.5, C3 204.47 (100n
      nearest both regulator pins); one-sheet example `[]` and `[('decoupling-distance', 'info')]`.
- [x] Label snippet: label boxes apart, `problems()` `[]`; the same pins without the longer stub: boxes overlap and
      lint `text-overlap` reports nothing; the written label carries `(shape bidirectional)`.
- [x] Values read: `100n`, `4u7`, `47u/50V`, `0.1uF` read; `big` is None (not compared).
- [x] `hang("C2", "D2", "C1")`: D2 keeps its slot while the capacitors reorder.
- [x] Signatures read from the package: `Layout.wire(*points)`, `Layout.power_pin(ref, pin, *, around=None)`,
      `hang(*columns, keep_order=False)`, `Layout.part(ref, at: Point | ByPin, ...)`.

## Probes

- [x] RED/GREEN probes on the page text (opus and haiku) ran before the final reflow; a last re-probe on the final
      text was not run (the probing agent stopped on a usage limit). The edits after the probes are wording and
      table layout, verified by the executed examples above.

Decisions: d-20261204-2ea205b1, d-20261204-648c611e, d-20261204-453e1f28, d-20261204-4c5f3372
