# Review: schematic reference takes the points found drawing a real design

## references/schematic-readability.md

- [x] Checked first: the page, SKILL.md and the facade docstrings hold no claim that `Sheet` cannot do hierarchy
      (grep for "no hierarch", "flat", "single sheet"); nothing to fix. `Part.sheetpath` with `Group` was already on
      the page.
- [x] Changed text: rule 26 says ERC does not follow a net tie and where the second `PWR_FLAG` goes; step 3 says a
      sheet sharing only power nets has a box without pins, accepted by `problems()` and ERC; the drawing intro names
      `Layout(sheet, gap=...)` (`gap` docstring: "the clearance between neighbouring items and the length of a stub
      wire") and `gap=4 * GRID`, and binds `netlist` in the `sheetpath` expression; the helper table says
      `power_pin` returns where the symbol sits (its docstring); the `write` bullet says staged changes count, names
      the `.bak` beside an untracked file and the `*.bak` `.gitignore` line; restructuring step 4 says to keep the
      `.kicad_pro` beside the root for a project footprint library.
- [x] SKILL.md unchanged: its write-guard table already lists the `.bak` cases; no pointer changes.

## Executed

- [x] Net tie: J1 (+5V, GNDA, both flagged), NT1 `Device:NetTie_2` between GNDA and GNDD, an ATtiny45 on GNDD,
      drawn with `Layout(gap=4 * GRID)`: `problems()` `[]`; kicad-cli 10.0.8 ERC `power_pin_not_driven` on the
      `power:GNDD` symbol; with `sheet.power_flag` at the point `power_pin` returned for NT1's GNDD pin, none.
- [x] Pinless box: the page's design example draws the power sheet with no hierarchical labels; its root box has no
      pins (render read), `design.problems()` `[]`, ERC without any connectivity finding.
- [x] Project library: the design example with every footprint in `MYLIB` listed in `sheets/fp-lib-table`: ERC 17
      `footprint_link_issues` without `sheets/board.kicad_pro`, 0 with it (`{}` as content). With stock-library
      footprints, 0 either way, so the sentence names the project-library case only.
- [x] Write guard in a scratch git repo: a second write of an untracked sheet left `out.kicad_sch.bak`; a committed
      sheet changed and staged with `git add`: `WriteRefusedError` "has uncommitted changes".
- [x] `gap=4 * GRID` on all three `Layout`s of the design example: exit 0, rendered wider.
- [x] The `sheetpath` expression on a netlist with `(sheetpath (names "/power1/"))` for R1: `['R1']`.

## Probes

- [x] RED (opus), page before this change, seven questions: Q5 (`footprint_link_issues`), Q6 `.bak` and Q7 (spacing
      knob) NOT STATED; Q4 drive through a net tie "my inference", flag spot "a guess"; Q6 staged "my
      interpretation"; Q3 `problems()` and ERC on a pinless box NOT STATED.
- [x] GREEN (opus, haiku), same questions: all seven answered from verbatim quotes.
- [x] Gaps reported and decided:
  - `power_pin` never said to return a point (opus): closed in the table.
  - Whether `problems()` and ERC accept a pinless box (opus, haiku): closed in step 3, from the executed example.
  - `netlist` unbound in the `sheetpath` expression (opus): closed.
  - `GRID` in mm (both): closed ("`GRID` is 1.27 mm").
  - "on that ground" names no side (haiku): closed ("the ground the connector's flag does not reach").
  - Declined, covered in SKILL.md's write-guard table ("refused; `--force` overwrites and keeps `<file>.bak`"):
    whether a staged file gets a `.bak` under `force`.
  - Declined, drawer's judgment: which NT1 pin sits on which ground (the netlist says); what "cramped" means.
  - Declined, KiCad's own format: what an `fp-lib-table` entry must hold.
  - Declined, covered by rule 21 and `chain(flags=True)`: a `PWR_FLAG` for a power sheet's own rails.
- [x] Final re-probe (haiku) on the final text: all seven from verbatim quotes; its remaining remarks are declined
      above. No new undecided gap.

Tiers: opus and haiku. RED 1 cell (opus), GREEN 2 cells (opus, haiku), re-probe 1 cell (haiku).

Decisions: d-20261204-b3e2ce1d, d-20261204-e7b48a1a, d-20261204-3ce6f5af, d-20261204-ab82434b
