# Skill review, 2026-12-17: round bends, and which check names a misplaced label

Type: reference skill (a workflow step and two lookups). Change: `references/pcb-placement.md` gets step 11 (round the
bends), a **lint** entry under "Who checks a rule" and the lint rules of rule 30; `SKILL.md` gets
`board round-bends` / `board_round_bends` in the command list and a line in the final checks.

## Commands executed

- [x] `board round-bends` ran on KiCad boards in `tests/test_board_round_kicad.py`: written with an arc, not written
      again without a bend, not written when a custom rule breaks, a corner no arc fits named with answer `no`.
- [x] The three reasons the page quotes are the ones `domain/pcb/round_bends.py` writes; `errors_by_type` is a field of
      `DrcSummary`; `board draw-routes` and `board apply-moves` both take `--keep always`.
- [x] No line added is past 120 columns; the pages stay ASCII.

## Probe (text only, opus and haiku, 8 cells)

- [x] RED (2 cells): both answered NONE for the command that rounds a whole board, its place in the sequence, what lists
      the corners left over and which check names a label at the wrong part.
- [x] GREEN 1 (2 cells): both named the command, its place and `data.left`. Gaps closed: a skipped corner against a
      refused board, the answer when nothing could be rounded, other angles, the straight's length, the refilled zones,
      committing first, `--keep always` for a redraw on a clean board.
- [x] GREEN 2 (2 cells, nine questions by direct quote): all nine quoted on both tiers. Gaps closed: the field that names
      the error, a covered bend needs nothing, moves need `--keep always` too.
- [x] GREEN 3 (2 cells, the four points touched last): all four quoted on both tiers.
- [x] Nothing the RED answers had right is missing from GREEN.
- [x] Declined: a command that moves one label only (none exists; the page says so by naming the part moves instead),
      the MCP argument shapes (the tools carry their own schema), `--force` instead of a commit (SKILL.md, "Change part
      of a board", covers both), which arc caused an error (the report gives kinds, the DRC of the written copy is not
      kept).

Decisions: d-20261217-a854031a, d-20261217-d590d581
