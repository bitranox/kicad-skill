# Review: junction dots at wire-and-pin joins, decouple ground_level, generalized alignment rules

## Code

- [x] connectivity.py `mark_pin_joins`: a dot where wire ends plus pins plus power-symbol pins reach three; labels
      excluded; run after the tag pass. RED first: test_a_junction_dot_marks_two_wires_meeting_a_pin.
- [x] placement.py `decouple(..., ground_level=y)`: each capacitor's ground symbol at `y`, capacitors stay at the
      pin; refused nearer than the stub. RED first: test_decouple_ground_level_sets_the_height_of_each_capacitor_s_ground_symbol.

## references/schematic-readability.md

- [x] Rule 6: a clamp pair in one column at the line's end where the incoming label sits; 2 * GRID apart only on a
      line running through; example with `edge_label(net, (4 * GRID, y), "left")` and two `pull` calls.
- [x] Rule 11: the dot rule counts pins, power symbols included, not labels.
- [x] Rule 29: decoupling capacitors' ground symbols level too; `decouple(..., ground_level=)` named.
- [x] Rule 31: power symbols follow their parts into shared columns; a block's connectors and jumpers in one column.
- [x] Rule 33: clearance between unrelated items moves out to the block's pitch when room is free.
- [x] CHANGELOG [Unreleased]: Added (decouple ground_level), Changed (junction dots, clamp pair text).

## Executed

- [x] In a real two-variant design: the rule 6 recipe (label at x 0, D6/D5 pulled at one point: lint clean, no
      four-way junction); `decouple(ground_level=)` on two MCUs' decoupling caps; header column; dots appear at the
      ground symbols under chain buses. `problems()` `[]`, `lint()` empty on all sheets of both variants; renders read.

## Probes

- [ ] Not run: subagent probes unavailable (account usage limit); re-probe at the next edit of this page.

Decisions: d-20261204-aee4d0e2, d-20261204-008869ff, d-20261204-08f655e4, d-20261204-d2838965, d-20261204-b320b892
