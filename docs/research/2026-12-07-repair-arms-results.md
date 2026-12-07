# Results: repair arms on the pwm SMD board

Pre-registration: `2026-12-07-repair-arms-prereg.md` (commit 465b952), written before any arm ran. Run on
2026-12-07, lxc-pydev, KRT pin ecf659cb.

## Provenance per board

| Board        | Made by                                | kicad-skill | Started | Wall time   |
|--------------|----------------------------------------|-------------|---------|-------------|
| RAW 3, RAW 8 | `place-auto --repair-search none`      | 465b952     | 08:41   | 98 s, 79 s  |
| FIXED 3, 8   | `place-auto --repair-search all`       | 465b952     | 08:43   | 584 s, 67 s |
| LLM 8        | opus subagent on RAW 8                 | 465b952     | -       | 216 s       |
| FIXED+LLM 8  | opus subagent on FIXED 8               | 465b952     | -       | 280 s       |
| LLM 3, run 1 | opus subagent on RAW 3 (voided, below) | 465b952     | -       | 701 s       |
| LLM 3, run 2 | opus subagent on RAW 3                 | fae02a7     | -       | 400 s       |
| FIXED+LLM 3  | opus subagent on FIXED 3               | fae02a7     | -       | 344 s       |

The LLM arms' wall times are the harness's own agent durations; their start times were not read from a clock
and are left out. Every LLM arm got the pre-registered brief verbatim, its paths filled in, plus where to write its own files and a
foreground timeout for writing calls. Every final board was checked again with `board problems` by the session that
ran the test, not taken from the agent's report.

## Outcome (the `board apply-moves` key, in its order)

| Seed | Arm         | Unconnected | DRC errors | Narrowed grounds | Cost   | Writing calls | Problems after        |
|------|-------------|-------------|------------|------------------|--------|---------------|-----------------------|
| 3    | RAW         | 1           | 0          | none             | 1043.8 | -             | 1 error, 41 warnings  |
| 3    | FIXED       | 1           | 0          | none             | 1043.8 | -             | 1 error               |
| 3    | LLM (run 2) | 0           | 0          | none             | 1094.5 | 2 of 6        | 0 errors, 44 warnings |
| 3    | FIXED+LLM   | 0           | 0          | none             | 1111.4 | 1 of 6        | 0 errors, 43 warnings |
| 8    | RAW         | 1           | 0          | none             | 645.9  | -             | 1 error, 22 warnings  |
| 8    | FIXED       | 1           | 0          | none             | 645.9  | -             | 1 error               |
| 8    | LLM         | 0           | 0          | none             | 668.1  | 1 of 6        | 0 errors, 22 warnings |
| 8    | FIXED+LLM   | 0           | 0          | none             | 667.2  | 1 of 6        | 0 errors, 22 warnings |

What the repairs were:

- Seed 3 (ground pad NT1.2 of the net tie cut off from its pour): every fixed repair (each turn of NT1, the
  placement with room, the neck) came out no better than the first routing. LLM run 2 moved R7 out of the strip
  between C6 and NT1 and turned NT1 toward the analog ground; its first call left a 0.006 mm hole clearance to an old
  via, its second moved NT1 0.4 mm and was clean. FIXED+LLM moved R7 alone, into the free strip right of U2.
- Seed 8 (ADC_SCK to J5.3 not routed): the fixed repairs only treat ground pads, so FIXED is RAW. Both LLM arms drew
  one ADC_SCK route by hand over the top of J5 on B.Cu, with a via in or beside U2's pad, each with a different path.

## Deviation from the pre-registration

The prereg says one run per arm. LLM 3 run 1 met two kicad-skill defects and measured them, not the LLM:
`board apply-moves` refused every move on a place-auto board with two grounds (its traced ground's `place` outline
was read as a user zone), and `board problems` named no part outside its pour on such a board (8 missing on seed 3).
Run 1 ended with the error open after 3 calls, none written. Both defects were fixed with RED tests (fae02a7), and
run 2 was a fresh agent with the same brief on a byte-identical copy of RAW 3. FIXED 3 was not read before run 2
ended. The seed 8 LLM arms stand: they stopped at 0 errors after one `draw-routes` call and never called
`apply-moves`; their problem lists lacked the outside-pour warnings too (seed 8 has RV1 only), which cannot change
their key.

## What the result leads to (rule fixed in the prereg)

LLM beats FIXED on both seeds (0 against 1 unconnected), so the prereg's first rule applies: build the LLM step into
`place-auto` as an opt-in repair method (a model call with an API key), after the in-session form. FIXED+LLM also
beats FIXED on both seeds, and on neither seed does FIXED leave less for the LLM to do: the fixed repairs changed
nothing the LLM arms needed.

## Limits

Two seeds, one counted run per arm: whether the approach can work, not how often it does. On these two seeds the
fixed repairs changed nothing, so FIXED+LLM and LLM differ only in which run of the router their board came from.
Every LLM repair costs copper (+3 % to +7 % on the key's cost) and adds silkscreen warnings the key does not count
(the tool does not place labels again after moves, OPEN-WORK [32]). `board nearest-fit` was no help on seed 3: its
fit rule (1 mm gap plus label room) is stricter than `apply-moves`' (courtyard overlap only), so both agents placed
R7 by hand (OPEN-WORK [31]).
