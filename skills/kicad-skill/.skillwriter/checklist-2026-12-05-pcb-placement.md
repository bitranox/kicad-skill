# Skill review, 2026-12-05: PCB placement rules page

Type: reference skill (a rules page plus a workflow). Change: new `references/pcb-placement.md` (30 numbered
rules, each naming DRC or drawer as its checker, a settle-first list, a placement workflow), its research
grounding `docs/research/2026-12-05-pcb-placement-rules.md`, a SKILL.md description trigger, an inline link in
"Change part of a board", a References row, and a "Placement rules" row in `design-review.md`.

## Commands executed

- [x] Every anchor in the new ledger entries occurs once in the skill text (`grep -c`, 1 each); `skill_decisions.py
      add` accepted them.
- [x] The DRC keys the page names (`courtyards_overlap`, `silk_over_copper`, `silk_edge_clearance`) are KiCad DRC
      keys kicad-skill already reads (`domain/check/courtyard.py`) or that pwm's DRC reports list.
- [x] `kicad_skill.check.courtyard_overlaps` exists (`src/kicad_skill/check.py` export,
      `adapters/kicad_cli/checks.py`).
- [x] Front matter parses with a YAML loader (run before commit); description 669 characters, under 1024.
- [x] The page is ASCII only; no line past 120 columns.

## Probe

Questions: one board (12-24 V entry with fuse, reverse diode, TVS, bulk cap, TO-252 regulator with its caps, ATtiny45
with decoupling and an ADC front end, TL431 reference, PWM buffer, GNDA/GNDD with a net tie, terminals on one edge,
corner holes), eight questions: C7 distance and facing, power entry order, regulator copper and keep-aways, front
end and reference position, net tie and MCU position, edge, connector and hole clearance, polarity and
designators, how placement is judged finished. Text-only probe agents (no file access); both RED arms still
quoted the machine's memory index, which holds no placement numbers, so the RED stands.

- [x] RED (opus, haiku; 2 cells): both invented every limit (C7 at most 3 mm, heat spacing 10 to 15 mm, 0805 at
      0.3 to 0.5 mm from the edge); haiku turned C7's pad axis toward the ground pin; neither knew to measure to the
      cap's own supply pin with fixed limits, and neither had numbers a check could assert.
- [x] GREEN (opus, haiku; 2 cells, full page): both measured C7 from its supply pad to pin 8 with rule 11's 5 and
      8 mm, faced the supply pad to the pin (rule 12), put the net tie at pin 4 (rule 8), took the TO-252 figures
      from rule 17, named DRC versus drawer checks for step 7. Both listed gaps: rule 16 contradicted itself (TVS
      nearest the connector against netlist order), rule 13's one capacitor per pin against bulk caps, rules 14
      and 18 pulling an electrolytic two ways, rule 12 against rule 28, rule 15 unclear for a reference IC on an
      ordinary ADC pin, rule 23 without a reference edge, rule 17 only for 2 oz copper, "ask once" against one
      question at a time, and distances no source gives.
- [x] REFACTOR: each gap closed in the text (rule 16 places in netlist order and never reorders; rule 13 one
      small cap per pin, one bulk may serve several; rule 14 electrolytic outside the tab copper within rule 13's
      25 mm; rule 15 reference IC per its datasheet; rule 23 the courtyard's nearest edge; rule 17 copper on both
      layers counts, 1 oz uses the part's table; rules 18 and 20 say no source gives a distance; rule 28 defers to
      rule 12; the settle list asks one question at a time and says to state an assumed edge clearance).
- [x] Quote-back re-probe on the final text of the touched rules (opus at medium, haiku; 2 cells, 8 questions
      each): every answer quoted the deciding sentence; no new undecided gap. Their remaining notes: the 25 mm
      reference point and the courtyard edge (both then named in the text), "parts it protects" with a fuse in
      between (now "the parts after it in that order").
- [x] Declined: the capacitor value for a reference IC is the part's datasheet's call, not the page's (rule 15
      names the datasheet); a command syntax for `kicad-skill drc` and `board move` lives in SKILL.md, which the
      page points at.

Decisions: d-20261205-9cce3b75, d-20261205-659d6c9f, d-20261205-cc6721b7
