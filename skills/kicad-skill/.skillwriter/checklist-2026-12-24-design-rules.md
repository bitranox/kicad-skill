# Skill review, 2026-12-24: the standing design rules

Type: reference skill with rules an agent must follow unasked. Change: a new page `references/design-rules.md`;
`SKILL.md` sends the reader there before anything is drawn, placed, routed or printed; `pcb-placement.md`,
`schematic-readability.md`, `design-review.md` and `fab-jlcpcb.md` agree with it.

## RED (pages without the change, text-only agents on opus and haiku)

- [x] Undecided on both tiers: the part for a mode setting and the connector family, an empty area, the branch angle, the
      room between tracks and pads, signal vias, texts at connectors, switches and pots with a full front, gate swaps.
- [x] Undecided or left to taste: the side the connectors go on, a row against a shorter route, how a track leaves a
      pad, one width per net, what a shown picture must contain.
- [x] Both ran `board round-bends` without an option, which gives tracks at any angle.
- [x] Contradictions they named: one ground against rules for two; the texts step "skip when the board needs none"; notes
      that speak of jumper settings.

## GREEN (the new page's text, opus and haiku)

- [x] 18 topics, the function of an LED included: each answered with the intended action on both tiers, and every
      quoted sentence found in the pasted text by a script.
- [x] Routing (the start and the table of `SKILL.md`, haiku): `design-rules.md` first for placing, drawing and printing,
      and read again after a compaction; not opened for a plain ERC run.
- [x] Gaps closed: a row out of line is named where a via is allowed; a pot is no connector; front, back, table is the
      order for texts; a hole left without a ring says what to do.
- [x] Fix round (haiku) on the reworded sentences: each answered as intended.
- [x] Second fix round (haiku): a compact board against a few crossings, even room against a smaller outline, a power
      part in the middle, a supply net with one tight place, a pull-up wired to its pin.

Gaps left as they are:

- No numbers for "slightly longer", "large empty area" or "small arc": none is set and no command measures them.
- "As wide as there is room for" on a supply net and "share the room evenly" both ask for free room; `board finish-tracks`
  settles it by its own limits (step 11).

## Checks

- [x] Every command and option on the new page exists: `tests/test_skill_md.py` scans it against the program, with a
      planted command and option it must report.
- [x] `board place-texts` with a text at an LED and a framed table ran on a copy of a board and placed both.
- [x] `board finish-tracks --max-width` and `board round-bends --no-straighten` ran on a copy. A run routed wider than
      the ceiling kept its width, as step 11 says; one width on a whole net was not reached in that trial.
- [x] `SKILL.md` stays under the 20,000 characters a compaction keeps. What left it stands in `schematic-readability.md`.
- [x] ASCII, no line past 120 columns outside tables.

Decisions: d-20261224-75197e1b, d-20261224-ae5c5c96, d-20261224-3707e3db, d-20261224-065cad7f, d-20261224-fc0a911b, d-20261224-e1ed0258, d-20261224-69cb042e, d-20261224-5d26d691
