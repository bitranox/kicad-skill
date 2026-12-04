# Review: schematic reference takes the alignment and wire-to-pin rules from a design review

## references/schematic-readability.md

- [x] Rule 6: a pair pulling one point both ways (two clamp diodes) stands `2 * GRID` apart across the line; why
      (on one point: four-way junction, rule 13; far apart: two unrelated parts); the two `layout.pull` calls.
- [x] Rule 16, first bullet: labels at an MCU pin only where the net goes to another block; parts that belong to an
      MCU pin on the same sheet are wired to it, led out on the side away from the pins between; a header sharing
      several nets with the MCU may stay on local labels.
- [x] New section "Alignment", rules 29-31, each ending with **drawer**: ground and supply symbols at one height
      (with example), signal labels and input pin ends in one column per side, stacked groups sharing columns.
- [x] Rule numbers 1-28 unchanged; no prose names the last rule or a rule count (grep).
- [x] CHANGELOG [Unreleased], Changed: one line for the skill text.
- [x] SKILL.md unchanged: no pointer changes.

## Executed

- [x] Every call the new text names was run in a real design (a two-variant ATtiny board drawn with kicad-skill):
      `layout.pull` 2.54 mm apart for a BAT85 clamp pair; `layout.wire` plus `sheet.power("GNDA", drop)` at a chain's
      `Line.ground.y`; `layout.part(..., ByPin(anode, (x, capacitor_bottom)))`; a rail ended at the series
      resistor's output so two hierarchical labels share a column; parts wired to the MCU's top, middle and bottom
      pins. `problems()` `[]` and `lint()` with no finding on every sheet of both variants; kicad-cli netlist equal
      to the board netlist; renders looked at.
- [x] Signatures read from the package: `Sheet.power(name, at, *, rotation=0)`, `Layout.rail(net, start, end, *,
      tag=..., hierarchical=False)`, `Layout.pull(ref, at)`.

## Probes

- [ ] Not run: subagent probes are unavailable (account usage limit) at the time of writing. The rules are drawer
      rules stated as plain instructions with an executed example; re-probe at the next edit of this page.

Decisions: d-20261204-2c5b8c9c, d-20261204-8194f5ae, d-20261204-61cb332b, d-20261204-2c07f2b4, d-20261204-5f2e1e47
