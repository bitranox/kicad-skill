# Skill review, 2026-12-24: print pin names, part texts and a table

Type: reference skill (a command lookup). Change: `SKILL.md` names `board place-texts` / `board_place_texts` in the
command list and puts `board place-texts` and `board place-labels` after `board round-bends` in the steps before the
checks; `references/pcb-placement.md` gets step 13 (the file, the sides, the answer, the group, `texts_note`).

## Commands executed

- [x] `board place-texts` ran in `tests/test_board_texts.py` through the CLI and the MCP server, with the same data and
      the same board from both: sides, the nets of the pins, a text without room, a second run, the empty request,
      `hide`, a pad picked by position, the refusals, a locked board.
- [x] On a test board with room for every label, KiCad's DRC finds nothing new on the silkscreen after `place-texts`
      and `place-labels` (`tests/test_board_texts_kicad.py`). On a full board a label without another spot stays across
      a text; step 13 says so.
- [x] `texts_note` is set by each of the five commands step 13 names (`tests/test_board_texts.py`,
      `tests/test_board_moves_grounds.py`, `tests/test_krt_route_e2e.py`).
- [x] The pages stay ASCII, no line added is past 120 columns.
- [x] SKILL.md stays under the 20,000 characters a compaction keeps (19,920). Room was made in the longest cells of the
      entry-point table only: "one, or root and children", "let Claude propose it", "Python only", and the second
      `schematic` left out of "`schematic review`, `apply-review`". No rule left the page.

## Probe

- [ ] RED (old page) and GREEN (new page) with a text-only agent: how pin names get onto the board, on which side, in
      which order with the labels, and what `no` means.

Decisions: none - the change names a new command and its place in the order of steps
