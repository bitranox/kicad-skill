# Skill review, 2026-12-18: two ledger anchors re-quoted from the current page

Type: decision ledger only. No shipped text changed: `SKILL.md` and every reference page are as they were. Two rules
whose anchors left `references/schematic-readability.md` when it was reworded are superseded by entries that keep the
rule and quote the page as it stands.

## Commands executed

- [x] `skill_decisions.py check kicad-skill` before: 2 findings, the anchors of d-20261204-c4ca6f4b ("whose ground
      symbol hangs under its last column") and d-20261204-5b85aa7f ("Every label, local or hierarchical, stands at
      the free end"); after: 0 findings.
- [x] Each new anchor counted in the page: 1 occurrence each.
- [x] The rules still hold in code: the chain's ground symbol is asserted at (bus x1, bus y + 2.54) with the bus ending
      at the rightmost ground column (`tests/test_schematic_placement.py`,
      `test_the_ground_symbol_hangs_on_its_own_wire_under_the_last_column`); lint tests for `pin-needs-wire` (4
      matches), `label-needs-wire` (12) and `label-on-stub` (4) in `tests/test_schematic_lint.py`.
- [x] The label rule's decision text now states its narrowing: a local label naming a line drawn between parts sits on
      that line with no stub (the page's rule 16 and lint `label-on-stub`), as the page has said since it was reworded.

## Probe

- [x] None: no sentence a reader meets changed, so there is no new text to probe; the anchors quote sentences the page
      already carries.

Decisions: d-20261218-a7a7a09e, d-20261218-ec6f0b83
