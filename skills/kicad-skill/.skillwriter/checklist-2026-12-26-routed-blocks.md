# Skill review, 2026-12-26: routed blocks and the order of the steps

Type: reference skill. Change: `pcb-placement.md` gives the order from the netlist to the order files in one table, with
`board route-blocks` in step 9, the way back to a bare board, the kinds of a broken block group, and what `apply-moves`
takes along; `SKILL.md` says how a part of a routed block moves, names the four refusals of the write guard, and leaves
the MCP tools and their fields to the new page `mcp-tools.md`; `gotchas.md` has four entries on what KiCad does to
groups, locks and nets when it loads and saves a board.

## RED (one opus agent per task, the text before the change, no tools)

- [x] A part of a routed block is to be turned: the agent ran `route component --reroute` after `board move`, expected
      the old tracks to stay, and marked the meaning of `no` NOT STATED.
- [x] The way of a board: the place of `board route-blocks` was NOT STATED (the agent guessed it right), and so were the
      corners of the blocks after a redraw and the way back to a board `board place-auto` takes (it restored an old
      commit instead).

## GREEN (one opus agent per task, the changed text)

- [x] The part of a routed block: no re-route after the move, `no` read as unchanged, `--keep always` with its limits.
- [x] The way of a board: `route-blocks` before `route all`, `round-bends` after the redraw, the three commands back to
      a bare board, all quoted from the text.

Gaps left as they are:

- Wording changed after these runs was not probed again: `apply-moves` named for an IC and for a part moved late,
  steps 11 and 12 on `round-bends` after a redraw, what `--clear-loose` deletes, `pour-check` in the final checks.
- One run per text on one model; haiku was not run.
- The agents saw excerpts, so finding the page from `SKILL.md` was not tested.
- What happens to printed texts when all parts are placed anew is not said.

## Checks

- [x] The commands ran in this order on a copy of a real board, from `route-blocks` to `pour-check`. One block was left
      off for a fault, `route all` was not written (two connections open), and the redraw then joined every net.
- [x] The way back to a bare board ran on a copy of that finished board, with rings and printed texts: no track or via
      was left, and `place-auto --place-only` took it.
- [x] The four KiCad entries come from boards made for them, saved and checked by kicad-cli 10.0.8.
- [x] Every command and option on `SKILL.md`, `design-rules.md`, `pcb-placement.md` and `mcp-tools.md` exists
      (`tests/test_skill_md.py`); `mcp-tools.md` names every tool with every field (`tests/test_command_lists.py`).
- [x] `SKILL.md` has 1500 characters free below the 20,000 a compaction keeps.
- [x] The numbers of the steps stay; step 15 is new at the end.

Decisions: d-20261226-842f6b52, d-20261226-d90e93bf, d-20261226-ddc8c656, d-20261226-2a603763, d-20261226-1fe4e171, d-20261226-66a8af73
