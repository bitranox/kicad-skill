# Review: schematic reference follows the placement, lint and write fixes

## references/schematic-readability.md

- [x] Changed text, each claim read against the code first (`lint.py`, `placement.py`, `placement_shapes.py`,
      `sheet.py`, `netlist.py`, `guarded_write.py`):
  - Rule 5: `decoupling-distance` names the served pins (`power_in` of any `U<n>`, `power_out` of any part), the
    ground-net test (`_is_ground`: a name holding `GND` or starting with `VSS`), passes a capacitor joined by wires to
    a served pin (`_wired`), measures a straight line from the capacitor's non-ground pin (`_too_far`), quotes the
    new message; `decouple` wires each capacitor to the pin.
  - Rule 14: `wire-through-body` covers sheet symbol boxes (`SheetGeometry.sheets`) and passes a wire leaving a pin
    straight outward (`_leads_out`).
  - Rule 16: `edge_label` draws a level label on a vertical stub (`_reading`).
  - Rule 21: `chain(..., flags=True)` (`_needs_flag`: a power input and no power output).
  - Rule 26: the net tie may be placed with `Layout.part()`.
  - Rule 28: `fields="corner"` and `"auto"` described (`field_spots`); Layout picks `"corner"` for a part with pins on
    all four sides (`fields_for`).
  - Drawing section: `Part.sheetpath` with a selecting expression; step 3 gives the full pin-type to shape mapping
    (`_SHAPE_OF_KIND`); step 6 and the `write` bullet say a missing folder is created once the guard allows the
    write (`guarded_write` runs `begin_write`, then `mkdir`); the example uses `chain(..., flags=True)` and
    `edge_label` without `shape=`; the helper table names `flags`, `Line.flags`, `shape=None`, `part()` without
    `facing`, `power_pin`'s step out and its new refusal; the paragraph below it says how a pin's facing is decided
    and that each unit is measured on its own.
- [x] SKILL.md unchanged: its pointer bullet names `edge_label` and the workflow, both still true; no SKILL.md text
      says the folder must exist.

## Executed

- [x] Every Python block of the page, extracted verbatim and run in an empty folder against the worktree package and
      KiCad 10.0.8, with a `board.net` holding the power and MCU blocks, J2 and an `LCSC` field per part:
  - The design example: exit 0, `design.problems()` empty, `design.lint()` printed nothing, `sheets/` created with
    `board`, `power` and `mcu` `.kicad_sch`. The netlist comparison block, with `after.net` from `kicad-cli sch export
    netlist` of the root, exit 0. ERC with `--severity-all`: only 17 `footprint_link_issues` warnings (fixture
    footprints), no `power_pin_not_driven`. `kicad-cli sch export pdf` and `pdftoppm` gave three PNGs, read: two
    `PWR_FLAG`s on the power sheet (VIN tee, ground bus left end), the `PWM_OUT` sheet pin on the mcu box's right
    edge.
  - The one-sheet example: `problems()` `[]`, lint `[('decoupling-distance', 'info')]`, written.
  - The `Part.sheetpath` expression on a netlist with `(sheetpath (names "/power1/"))` for R1 and `"/"` for R2:
    `['R1']`.
- [x] Behaviour probes behind the new sentences: `chain(flags=True)` returned `Line.flags`
      `((29.21, 0.0), (2.54, 24.13))` and an empty sheet lint; U2 pin 6 is `bidirectional` and its sheet pin sits on
      x 101.6, the box's right edge (box at 76.2, width 25.4); a capacitor reached through a `+5V` symbol 52.07 mm
      away: warning "C6 decouples +5V 52.07 mm from the nearest supply pin U2.8; wire it to the pin or keep it within
      12.7 mm"; a root wire across a sheet box: `wire-through-body` error "runs through the sheet symbol mcu"; a local
      label at the end of a downward stub: rotation 0, no `text-not-level`; `power_pin` on a `+5V` pin facing down:
      `ValueError` "faces down; turn the part so it faces up"; `Sheet.write` into a missing `out/deep/` wrote the file
      with mode 0664 (umask 002); `place(..., fields="corner")` accepted.

## Probes

- [x] RED (opus), old page, eleven questions: Q4 (output sheet pin) answered "left edge"; Q7 "chain() draws no
      PWR_FLAG", flags by hand; Q1 measurement point NOT STATED; Q2 info for a regulator output capacitor; Q3, Q5,
      Q6, Q8, Q9, Q10, Q11 NOT STATED.
- [x] GREEN (opus, haiku), new page, same questions: both answered Q1 to Q8 and Q10 from verbatim quotes (wired
      passes; power_out served; `wire-through-body` covers sheet boxes; right edge; rotation 0; folder created;
      `flags=True` and `Line.flags`; `"corner"`; `sheetpath`). Q9: opus answered `ValueError`, haiku NOT STATED.
- [x] Gaps reported and decided:
  - Where the 12.7 mm is measured (both tiers): closed (straight line from the non-ground pin to the nearest served
    pin).
  - `power_pin` on a pin facing down (haiku): closed in the table ("a supply pin facing down or a ground pin facing
    up").
  - Rule 21 and the table read differently on the ground bus (opus, then haiku and opus again): closed, both say
    "each net of the line, its ground bus included, that holds a power input and no power output".
  - "right corners" not tied to `fields="corner"` (opus): closed ("or `"corner"` for a part ...").
  - `fields="auto"` undescribed (RED and GREEN): closed in rule 28 from `field_spots`.
  - Rule 26 says `place()` while a Layout script uses `part()` (RED and GREEN): closed ("`place()` or
    `Layout.part()`").
  - `decouple` never said to wire each capacitor (opus): closed in rule 5 and the table.
  - `Line.flags` entries' type (opus): closed ("the points where a flag went").
  - `sheetpath` with no code (both): closed with the selecting expression.
  - "ICs `U<n>`" read as the capacitor's number (haiku): closed ("any IC (any reference `U<n>`)").
  - Pin-type to shape mapping only partly given, a free point's shape only in the table (opus, haiku): closed in
    step 3.
  - What counts as a ground net (opus): closed (`_is_ground`, lint.py).
  - The one-sheet example's comment "no IC on +5V here" against the new served-pin definition (opus): closed.
  - Declined, covered in SKILL.md ("Sheet.write ... write through the write guard ... a file outside git or
    untracked gets a .bak first"): what the guard does for a new file.
  - Declined, library data the page cannot hold: the orientation of `Device:NetTie_2`; whether a given regulator's
    output pin is typed `power_out`.
  - Declined, stated in the sentence: `decoupling-distance`'s two severities (warning, info) instead of one in
    parentheses; nets inside `hang()` columns are not nets of the line; an unknown pin type gives `"passive"`.
  - Declined, out of scope: whether `problems()` also reports a wire through a sheet box; nested SKiDL group paths;
    `facing=` keys by pin name (`help(Layout)`); a connector-fed rail's info finding meaning "no load".
- [x] Delta re-probes (opus, haiku) on the touched questions (served pins and `U<n>`, flags on the ground bus,
      shape per pin type and for a free point, where the distance is measured and the message), then a last haiku
      run on the final text (table and rule 21 agree, ground-net names, free point, the one-sheet info): every answer
      from a verbatim quote; its remaining remarks are declined above. No new undecided gap.

Tiers: opus and haiku. RED 1 cell (opus), GREEN 2 cells, re-probes 3 cells (opus 1, haiku 2).

Decisions: d-20261204-a6005552, d-20261204-bce307a9, d-20261204-c230c92e, d-20261204-b4c61d93
