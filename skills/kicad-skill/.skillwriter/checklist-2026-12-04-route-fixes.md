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

## Component scope takes named power nets (OPEN-WORK [52])

- [x] Changed text: the `route component` bullet (power nets come along when a `--power-net`
      pattern matches, as a whole net; the undo form; an unmatched pattern adds nothing), its
      closing sentence on the DRC now holding back the write, the MCP line (`route` takes
      `keep_partial`, `route_undo` takes `power_nets`), and the common-mistakes row (`route
      component REF` finds its nets).
- [x] Every command the text names was run against the real router build on a ring board whose
      net D is GND: `route component board.kicad_pcb R1 --reroute --power-net 'GND=0.6'` answered
      yes with GND at 0.6 mm and runs `--component R1 --undo`, `--component R1 --nets GND
      --undo`, `--component R1 ...`, `--component R1 --nets GND ...`; `route undo board.kicad_pcb
      R1 --components --power-net GND` left A and GND with 0 tracks; `route component` without
      `--power-net` left GND unrouted and was not written.
- [x] Quote-back (opus at medium effort, haiku), five questions on a part with SDA, SCL and GND:
      the command, the default without `--power-net`, whole net or local copper, an unmatched
      pattern, undo including GND. Both tiers quoted the governing sentences verbatim and
      answered correctly.
- [x] Gaps reported: whether the undo deletes the whole net and whether it needs a width - closed
      (`deletes that whole net the same way (an undo needs no width)`). Which nets the router
      classes as power - declined, the router decides it (`GND/VCC/VDD`-like, named in the
      commands' help). Whether an unmatched pattern warns - declined, it adds nothing and the
      runs in `data.runs` show what ran.

Tiers: opus and haiku, quote-back 2 cells.

Decisions: d-20261204-da71e6a5
