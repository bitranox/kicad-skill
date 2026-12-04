# Review: schematic reference covers hierarchy, lint and the Layout helpers

## references/schematic-readability.md

- [x] Changed text: two new tags, **lint()** `rule-id` (severity) and **Layout** (the named helper), beside
      refused, problems(), built in, ERC and drawer. Rule tags re-read from `lint.py` (`RULES`, eleven ids),
      `placement.py`, `sheet.py`, `hierarchy.py` and `connectivity.py`: lint now tags rules 4 (`flow-direction`), 5
      (`decoupling-distance`), 12 (`crossings`), 13 (`four-way-junction`), 14 (`wire-through-body`), 16
      (`label-anchor`, `hierarchical-label-once`, `text-not-level`), 19 (`power-orientation`), 23 (`net-name-case`),
      28 (`text-overlap`); Layout tags rules 3 (`frame`), 4 (`chain`), 5 (`decouple`), 6 (`pull`), 16 (`edge_label`),
      19 and 28. Rule 1 draws the split as a `Schematic`; rule 17 adds the dangling-label problems; rule 28 says the
      netlist's other fields reach the sheet as hidden properties. New section "Drawing a design from code" with the
      workflow (Schematic, new_sheet, Layout helpers, add_sheet, problems() empty, lint() reviewed, write, PDF render)
      and a helper table; the `problems()` bullet lists the dangling-label and sheet-pin checks and what
      `design.problems()` adds; "does not do yet" names global labels, more than two levels and the KiCad 10 file
      format (the builder writes 20250114).
- [x] Tag counts (rules carrying each tag, of the 28, counted by script over the rule section): before, drawer 19,
      problems() 7, refused 6, built in 4, ERC 2, lint() 0, Layout 0; after, drawer 15, problems() 8, refused 6, built
      in 4, ERC 2, lint() 9 (11 rule ids, every id of `RULES`), Layout 7.

## SKILL.md

- [x] Changed text: the entry-point row names one sheet or a root with child sheets; one bullet names `Schematic`,
      `Layout` and `lint()`; the reference row and pointer bullet name the workflow. SKILL.md stays under the
      20,000-character compaction limit (16,296 characters).

## Executed

- [x] Every Python block of the page, extracted verbatim and run against the installed package and KiCad 10.0.8 with a
      `board.net` holding the two example blocks and an `LCSC` field per part:
  - The design example: exit 0, `design.problems()` empty, seven lint findings printed (one `wire-through-body`
    error on the LED column, four `decoupling-distance` warnings, two infos); three files written. `kicad-cli sch
    export netlist` of the root joined the same 9 pin groups as `board.net` (the page's comparison block asserted
    it); ERC reported only `footprint_link_issues` (fixture footprints); `kicad-cli sch export pdf` gave one page per
    sheet and `pdftoppm` three PNGs, read. `kicad-cli sch export bom --fields Reference,Value,LCSC` listed every LCSC
    number.
  - The one-sheet example: `problems()` `[]`, lint `[('decoupling-distance', 'info')]`, written.
- [x] Measured while writing the example: `edge_label` with the default `shape="input"` put the `PWM_OUT` sheet pin on
      the box's left edge, so the root wire to J2 ran across the box, and lint reported nothing (it does not see sheet
      boxes); the render showed it. The example passes `shape="output"`, and step 3 names which shapes go right.
- [x] `design.write("sheets/board.kicad_sch")` without the `sheets` folder fails with `FileNotFoundError` from the
      write's temporary file; step 6 says the folder must exist.

## Probes

- [x] RED (opus), old page, eight questions on a two-sheet design: hierarchy "cannot draw"; four-way junction, text
      over a wire and crossings "no call reports any"; coordinate-free decoupling and pull-up "no call does this"; LCSC
      "No"; a far decoupling capacitor "no check reports this"; how to look at a sheet outside KiCad NOT STATED; a
      dangling local label NOT STATED.
- [x] GREEN (opus, haiku), new page, same questions plus the sheet-pin side: both answered each from a verbatim quote
      (Schematic/new_sheet/add_sheet; lint rule ids and severities; decouple and pull, 100n nearest; LCSC as hidden
      property; lint never blocks write; the seven-step workflow with the PDF render; `problems()` "label ... reaches
      no pin"; `shape="output"`).
- [x] Gaps reported and decided:
  - `shape` missing from the `edge_label` row, `side=None` unexplained (both tiers): closed in the table.
  - Rule 5 "one capacitor per supply pin" read as one capacitor in total, and "then the ground symbol" against one
    ground symbol per capacitor (both tiers): closed ("each wired to ground; every supply pin gets its own").
  - Where an accepted finding's reason goes, and whether an `error` may be accepted (both tiers): closed ("fix each
    finding of any severity, or accept it and name the reason when you report the sheet").
  - Whether ERC and the netlist export of the root cover the child sheets (opus): closed in step 4 of restructuring;
    the export and ERC run above covered all three sheets.
  - "names parts and anchors, not coordinates" against the example's hand-given points (both tiers, then the
    re-probe): closed ("one point per block ... Sheet boxes on the root, and anything drawn by hand (a power flag),
    still get their points from the script").
  - Which shapes put a sheet pin on the right, and that labels must exist before `add_sheet` (re-probe): closed in
    step 3, which also names `add_sheet`'s return value.
  - `power_pin` on a net with no power symbol (re-probe): closed in the table (`ValueError`, `placement.py`
    `power_pin` raises it).
  - The table said "the power symbol of its other pin's net" while rule 5 said "its own ground symbol" (re-probe,
    haiku): closed by using rule 5's wording in the table.
  - Declined, covered by `help(Layout)`: ordering of capacitors whose value cannot be read (`decouple` docstring:
    "values that cannot be read keep their order after the others"), sheet box size (`add_sheet(layout=SheetLayout)`
    docstring).
  - Declined, drawer's judgment: which side to give `decouple`; a third capacitor's place beyond "smallest
    capacitance nearest".
  - Declined, out of scope: whether KiCad 10's upgrade on save leaves a diff; the research document the page cites.
- [x] Final re-probes (haiku): the touched questions (shapes and order of `add_sheet`, its return value, points the
      script still gives, decouple wiring, `power_pin` refusal, accepting an error finding) each answered with a
      verbatim quote; the last run's only remaining remarks are declined above. No new undecided gap.

Tiers: opus and haiku. RED 1 cell (opus), GREEN 2 cells, re-probes 4 cells (opus 1, haiku 3).

Decisions: d-20261204-4a67e348, d-20261204-2eec2778, d-20261204-20cf3251, d-20261204-a4a67868, d-20261204-5eeb38cb
