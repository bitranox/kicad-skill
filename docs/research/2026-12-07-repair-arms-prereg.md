# Pre-registration: repair arms on the pwm SMD board

Written 2026-12-07, before any arm ran. Decided by the user on 2026-12-06 22:02 (D-llm-decides): the LLM decides
the moves for every problem found so far, the tools apply them exactly and judge them, and the effect is measured
as three arms on the same seeds, pre-registered.

## Question

Does an LLM that repairs a placed and routed board with the repair tools (`board problems`, `board area`,
`board nearest-fit`, `board apply-moves`, `board draw-routes`, `board steer-routes`) do better than the fixed repairs
`place-auto` runs (turn, room, neck), alone or after them?

## Subjects

- The pwm SMD board (`attiny/smd/pwm_attiny_smd.kicad_pcb` in pwm-pump-controller at the commit named in the run
  log), its netlist and `roles.toml`.
- KRT placer seeds 3 and 8: the two that left something open in the 2026-12-06 22:08 try-all run (seed 3: ground pad
  NT1.2 cut off, unrepaired; seed 8: signal ADC_SCK to J5.3 not routed, which no fixed repair addresses).
- One kicad-skill commit and one KRT pin for every arm, named in the run log.

## Arms

- RAW: `board place-auto --seeds N --repair-search none`: the seed placed and routed (supply, signals, ground through
  its pour), no repair. The starting board of the LLM arm; reported, not ranked.
- FIXED: `board place-auto --seeds N --repair-search all`: the committed repairs, the best one kept.
- LLM: the RAW board, repaired by a fresh subagent (latest opus, no conversation history) that gets only: the board
  path, placement step 10 and the rules of `references/pcb-placement.md`, and shell access to `kicad-skill`. It may
  make at most 6 writing calls (`apply-moves`, `draw-routes`, `steer-routes`, each judged and kept only when
  better); read-only calls (`problems`, `area`, `area --render`, `nearest-fit`) are free. It stops when
  `board problems` lists no error or the 6 calls are spent. It does not see FIXED's board or result.
- FIXED+LLM: the FIXED board, the same subagent brief and budget.

Per seed, the LLM arm runs before anyone reads FIXED's result for that seed, so the brief cannot be shaped by it.

## Outcome

Per board, the `board apply-moves` key, compared in this order: unconnected items, DRC errors, narrowed ground nets,
copper cost. Reported beside it, not ranked: `board problems` error and warning counts, wall time, and for the LLM arms
every proposal with the tool's verdict (refused calls count against the 6).

## What each result leads to (decided now)

- LLM beats FIXED on both seeds: build the LLM step into `place-auto` as an opt-in repair method (a model call with an
  API key), after the in-session form.
- FIXED+LLM beats FIXED on a seed where FIXED leaves something open, and LLM alone does not beat FIXED: the LLM step
  goes after the fixed repairs (FIXED, then LLM), not instead of them.
- Neither LLM arm beats FIXED on either seed: the LLM tools stay manual repair tools; no automatic LLM step is built.
- Mixed results across the two seeds (one seed each way): no rule follows from n = 2; report both and ask the user.

## Limits

Two seeds, one run per arm: a look at whether the approach can work, not a measurement of how often. The subagent's
model is fixed for the run; another model may do better or worse. The LLM arms have the tools' own documentation, which
was written by the session that built the fixed repairs.

## The LLM arms' brief (sent verbatim; only the paths change per run)

> You repair a placed and routed KiCad board with the `kicad-skill` command line. The board is `BOARD` (a copy made
> for you: write it only through the commands below), its roles file `ROLES`. First read the placement rules and
> their step 10, `RULES` (references/pcb-placement.md of the kicad-skill plugin). Then run
> `kicad-skill board problems BOARD --roles ROLES --json`. For each problem, look at its surroundings with
> `kicad-skill board area BOARD --x X --y Y --roles ROLES --render PNG --json` and read the PNG; find free spots with
> `kicad-skill board nearest-fit`. Decide the repair yourself and send it with `kicad-skill board apply-moves`,
> `kicad-skill board draw-routes` or `kicad-skill board steer-routes` (each with `--roles ROLES --json`); a result is
> written only when it is better than the board as it was (`data.kept`). You may make at most 6 of these writing calls,
> refused ones included; reading calls are not counted. Stop when `board problems` lists no error, or after the sixth
> writing call. Change no file in any other way. Report every writing call (the JSON file you sent, the answer,
> `data.before` and `data.after`), then the final `board problems` error and warning counts.
