# Review: route writes only a complete result, component scope takes named power nets, builders write through the guard

## Not written unless complete (OPEN-WORK [51])

- [x] Changed text: the "Judge the result by the envelope" paragraph (DRC of the routed copy,
      `data.not_written`), the bold rule "A route or re-route that leaves anything unconnected is
      not written." replacing the partial-write paragraph, and the opening sentence of the
      move-then-re-route section (only a command that writes leaves uncommitted changes).
- [x] Every command the text names was run against the real router build: `route all
      ring.kicad_pcb --track-width 5 --clearance 5` answered `no`, `DRC: 1 unconnected, 0
      error(s)`, printed `not written: 1 unconnected, 0 errors; pass --keep-partial (MCP:
      keep_partial=true) to write it anyway`, and left the board's bytes unchanged with no `.bak`;
      the same with `--keep-partial --json` answered `no` with `write.verdict` `allow_with_backup`
      and an empty `not_written`.
- [x] Quote-back (opus at medium effort, haiku), four questions: what is on disk after an
      incomplete re-route, how to keep it and the answer then, where the reason is, whether an
      undo is written. Both tiers quoted the governing sentences verbatim and answered correctly.
- [x] Gaps reported: the answer of `route undo` was unstated - closed (`answers yes once its run
      succeeded`). When a `.bak` is written and what "through the guard" means - declined, the
      excerpt left out "The write guard" section, which states both in its table. The full
      wording of `not_written` - declined, the `...` stands for the flag hint the command prints.

Tiers: opus and haiku, quote-back 2 cells.

Decisions: d-20261204-42a7af64
