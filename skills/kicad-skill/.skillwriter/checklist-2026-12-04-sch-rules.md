# Review: schematic rule set with who checks each rule

## references/schematic-readability.md

- [x] Changed text: the Conventions section is replaced by "Who checks a rule" (five tags: refused, problems(),
      built in, ERC, drawer) and 28 numbered rules in four groups, each tagged. The rules record the choices at the
      points where published guides disagree: wires inside a block and labels between blocks; no hop-over arcs; two
      offset T junctions instead of a four-way junction; active-low with `~{NAME}`; RKM values with a rating only
      where it matters; rails `+5V`, `+3V3`; split grounds `GNDA`, `GNDD`, `GNDPWR` joined at one `Device:NetTie_2`
      with a note; decoupling at the pin it serves; pull-ups above, pull-downs below; one sheet per function on A4;
      design intent in `sheet.notes`. In the API section: the `problems()` bullet lists all twelve checks (two were
      missing), a `notes(title, lines)` bullet, and rotation stated in degrees. SKILL.md is unchanged: the page's scope
      (conventions for a readable sheet, drawing one, restructuring one) is the same.
- [x] Every tag was read from `src/kicad_skill/domain/schematic/sheet.py` and `connectivity.py`: the refusals
      (`_require_grid`, `KeyError` for an unknown reference, unit range, `field_spots` side, `_paper`, `notes()` fit,
      `position_on_page()` fit, `library.load` for a power name), the twelve `problems()` lines, the junctions `connect`
      adds, `_segments` making only orthogonal wires, and the four properties `_Writer.part` writes.
- [x] Executed against KiCad 10.0.8 and the installed libraries:
  - Four wire ends at one point drawn by `Sheet`: `problems()` `[]`, one `(junction` written, `kicad-cli sch erc
    --format json --severity-all` reported only `footprint_link_issues` (fixture footprints), no four-way item. The
    same net as two T junctions 2.54 mm apart: `problems()` `[]`, two junctions.
  - `SymbolLibrary().load`: `power:AGND`, `power:DGND`, `power:PGND`, `power:3V3` raise `LookupError` ("no symbol
    'AGND' in library 'power'"); `power:+3V3`, `power:GNDA`, `power:GNDD`, `power:GNDPWR`, `Device:NetTie_2` load.
  - The stock `+5V`, `+3V3` symbols draw above their pin and `GND`, `GNDA`, `GNDPWR` below it at rotation 0 (graphic
    y range read from `power.kicad_sym`), which backs "`rotation=0`, the default, draws the stock symbols that way".
- [x] RED (opus), old text, a 24 V board with a fuse, buck to 3.3 V, an active-low reset with pull-up, a dual op-amp
      and split grounds: paper size NOT STATED (chose A3), ground names NOT STATED (chose `AGND` / `DGND`, which
      `power()` refuses), no rule for joining the grounds, value spelling NOT STATED, active-low marking NOT STATED
      (chose `RESET_N`), four-way junction: `problems()` and ERC NOT STATED.
- [x] GREEN (opus, haiku), new text, same ten questions: both answered A4, `GNDA` / `GNDD` joined by one
      `Device:NetTie_2` with a note, `sheet.power("+3V3", at)`, `4k7` / `100n` / `2R2` / `47u/50V` / `0.5A`,
      `~{RESET}`, decoupling at the power unit, pull-up above, four-way junction unreported by `problems()` and ERC,
      no arcs, off-grid `ValueError`, missing no-connect reported by ERC only, labels between blocks and wires inside,
      intent in `sheet.notes`, each with a verbatim quote.
- [x] Gaps reported and decided:
  - "One sheet per function" against "Sheet draws one sheet" (GREEN, both tiers): closed in rule 1, which now says a
    design drawn with `Sheet` puts each function in its own frame connected by local labels; rule 2 says a split
    makes two `Sheet`s joined in KiCad.
  - Rule 2 tagged drawer while describing refusals; `notes()` said to refuse a paper name it takes no argument for
    (GREEN haiku, re-probe opus): closed ("**drawer** for the size", "refuse a sheet whose paper is not ...").
  - `problems()` said "twelve" but read as ten (GREEN haiku): closed by numbering the twelve.
  - `notes()` missing from the API bullets (GREEN haiku): closed.
  - Rotation unit and power-symbol direction (GREEN haiku): closed in rule 19 and the `place` bullet.
  - Net tie placement and whether `GND` remains beside split grounds (GREEN, both): closed in rule 26.
  - `0.5A` not in RKM form (GREEN, both; re-probe both): closed in rule 27.
  - "ERC passes with 0 errors" unclear (GREEN haiku): closed ("The finished sheet has 0 ERC errors.").
  - Declined, drawer's judgment the page leaves open: which ground domain the input and buck stage use; which unit
    gets the capacitor when every unit carries supply pins (the "Rules when touching schematic files" bullet on
    multi-unit power pins covers it); whether the tie is wired or butted; "above" for a vertical line; joining three
    domains.
  - Declined, out of scope of this page: how SKiDL spells net names and values (the page says names and values are
    set where the netlist is made), the "before" netlist of a new design, ERC exit codes of `--exit-code-violations`
    with warnings, a `PWR_FLAG` on a ground entering through a connector (rule 21 covers rails).
  - Declined, covered on the page: a pull-up at the pin or at the block edge (rule 6: "at the pin or label they belong
    to"); multi-sheet linking in code (rule 1 and "What `Sheet` does not do yet").
- [x] Re-probe on the final text (haiku), the touched questions (sheet count, rotation, net tie, fuse value,
      `problems()` count, `notes()`, ERC result): each answered with a verbatim quote; its remaining gaps (a 500 mA
      fuse string beyond the `0.5A` example, GNDA's direction inferred from "a ground down") are covered by the text
      it quoted. No new undecided gap.

Tiers: opus and haiku. RED 1 cell (opus), GREEN 2 cells, re-probe 3 cells (opus 1, haiku 2).

Decisions: d-20261204-cf4afb0b, d-20261204-031ed7b6, d-20261204-29255983, d-20261204-af175f0f, d-20261204-80b7444b, d-20261204-d042bf82, d-20261204-63b6ab35, d-20261204-a99643b5, d-20261204-c911949b, d-20261204-9e52072a, d-20261204-ae7cfc6f, d-20261204-3d4c804c
