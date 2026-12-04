# Review: chain Fit (ground_y, end_x), ground row at the lowest line, end connector in the edge column

## Code

- [x] placement.py `Fit(ground_y, end_x)` replaces chain's `ground_level` (unreleased since 0.2.0) and carries
      `end_x`: the last series part's line pin at `x`, the line stretches, refused left of the natural place or for
      a one-part chain. Bundled because a sixth argument tripped PLR0913. RED first:
      test_chain_end_x_puts_the_last_series_part_in_a_given_column.
- [x] Exported from kicad_skill.schematic; chain tests moved to `fit=Fit(ground_y=...)`.

## references/schematic-readability.md

- [x] Rule 29: the ground row's height comes from the block's lowest line, a signal loop included.
- [x] Rule 31: a chain's output connector stands in the block's rightmost part column; `Fit(end_x=)` named.
- [x] API table: `chain(..., fit=None)` with both fields.
- [x] CHANGELOG [Unreleased]: Fit entry; ground_level text moved to Fit.

## Executed

- [x] Rule 29 on a real MCU sheet: problems() and lint() empty, both variants. Rule 31: test only, not yet drawn.
- [ ] Not rendered: the user asked to clear the context before the next render.

## Probes

- [ ] Not run: subagent probes unavailable (account usage limit).

Decisions: d-20261204-2bb090ff, d-20261204-21f0185a
