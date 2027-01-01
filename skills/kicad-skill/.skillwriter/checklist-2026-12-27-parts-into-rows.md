# Skill review, 2026-12-27: parts into rows, and what a move leaves to the reader

Type: reference pages and one pointer. Change: `references/design-rules.md` ranks room to plug in and names above rows,
names `board align-parts` at the rules it follows and lists what it leaves; `references/pcb-placement.md` has line 8a
and "Parts into rows"; step 11 has the least width, room at pads, the second drawing and the second run; step 14 the texts
of the board itself; `references/mcp-tools.md` and `references/gotchas.md` one entry each; `SKILL.md` one pointer.

## Commands executed

- [x] `board align-parts` ran on copies of three boards: written, "already as calm", and placements that could not be
      finished. The times, the moved parts and the figures on the page come from those answers.
- [x] `board align-parts --help`, `board redraw-tracks --help` and `board route-blocks --help` read against the page.
- [x] The texts of a board after a move: `tests/test_board_texts.py` and `tests/test_align_parts.py`.
- [x] The "K" outside the courtyard: read from the `Diode_THT` footprints KiCad 10 ships, by their coordinates.
- [x] `tests/test_skill_md.py` and `tests/test_command_lists.py` pass; `SKILL.md` stays under 20,000 characters.
- [x] The lines added stay ASCII and within 120 columns, tables aside.

## Probe

- [ ] RED (old pages) and GREEN (new pages) with a text-only agent: which command for crooked rows on a routed board,
      what to run after it, what "already as calm" means, and what to check once a part has moved. Not run.

Decisions: d-20261227-1fdeb816, d-20261227-6e637a84, d-20261227-be5d9205, d-20261227-e7f46897, d-20261227-2ae4d9b9, d-20261227-ca35b588, d-20261227-e77b1d05, d-20261227-0625f55e
