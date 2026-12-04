# Review: ground symbol under the bus's last column, power_pin level, chain ground_level, alignment rules 31-33

## Code (src/kicad_skill/domain/schematic/placement.py)

- [x] `_bus`: the ground symbol sits at the last drop's x; a one-drop bus draws no horizontal wire.
- [x] `power_pin(..., level=y)`: the stub runs on to `y`; refused (`ValueError`) off the grid or nearer the pin than
      the default stub end; works with and without `around`.
- [x] `chain(..., ground_level=y)`: the bus at `y`; refused when above the computed lowest bus height.
- [x] Each change RED first: test_the_ground_symbol_sits_under_the_last_column_not_beside_it,
      test_power_pin_level_sets_the_height_of_the_ground_symbol, test_power_pin_refuses_a_level_nearer_the_pin_than_its_stub,
      test_chain_ground_level_lowers_the_ground_bus, test_chain_refuses_a_ground_level_above_the_lowest_part.

## references/schematic-readability.md

- [x] Alignment intro: each rule holds only where it adds no crossing.
- [x] Rule 29: take the height from the lowest group; the two keywords; example rewritten with `power_pin(level=)`.
- [x] Rule 31: alternatives for one input in one column, their supply and ground symbols in one column each.
- [x] Rule 32 (wires into one part from above and below in one column), rule 33 (even spacing), both **drawer**.
- [x] API table: `chain` and `power_pin` rows name the new keywords.
- [x] CHANGELOG [Unreleased]: Added (keywords), Changed (ground symbol position, rules 29-33).

## Executed

- [x] Every call the new text names ran in a real two-variant design: `power_pin("J2", ..., level=divider.ground.y)`,
      `chain(..., ground_level=y)` on an LED chain and an output chain, `power_pin(..., level=)` on a gate enable and a
      supply unit's ground; `problems()` `[]` and `lint()` empty on all sheets of both variants; renders looked at.

## Probes

- [ ] Not run: subagent probes are unavailable (account usage limit) at the time of writing; re-probe at the next
      edit of this page.

Decisions: d-20261204-11ac3c93, d-20261204-3c561208, d-20261204-d86cdb10, d-20261204-544b9571, d-20261204-11042c85, d-20261204-c4ca6f4b
