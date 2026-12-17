# Skill review, 2026-12-17: place the labels of a whole board

Type: reference skill (a command lookup). Change: `SKILL.md` names `board place-labels` / `board_place_labels` in the
command list; `references/pcb-placement.md` gives the command under rule 30 (what it moves, what it writes, the
answer, no DRC) and in step 10 as the way to place a label again once the part covering it has moved.

## Commands executed

- [x] `board place-labels` ran in `tests/test_board_labels.py`: every label placed and written, nothing written when
      every label already stands at its spot, `--ref` moves only the named labels, a reference not on the board is
      refused by name, a label with no spot is named with answer `no` and the others are written, a locked board is
      not written, the CLI takes repeated `--ref`.
- [x] `board_place_labels` ran through the MCP server in `tests/test_mcp_kicad.py`.
- [x] `data.unchanged` and `data.not_written` are fields of `LabelsData`; the operation runs no kicad-cli.
- [x] No line added is past 120 columns; the pages stay ASCII.
- [x] SKILL.md stays under the 20,000 characters a compaction keeps (`tests/test_skill_md.py`): the new list entry took
      it to 20,035, so two sentences were tightened (the generator-file parenthesis; the pcbnew and IPC lines joined,
      dropping only the note that a test enforces the pcbnew ban). No rule left the page: 19,990.

## Probe (text only, opus, 2 cells)

- [x] RED (old page): NONE for the command that places every label of a hand-placed board, NONE for placing one
      label again after its cover moved, NONE for whether DRC runs; the no-spot case answered only for apply-moves.
- [x] GREEN (new page): the command, the MCP tool and `--ref` quoted; the no-spot case quoted. Gaps closed after it:
      whether `no` is the whole command's answer, whether anything is written when no label moved, that no DRC or
      zone refill runs.
- [x] Nothing the RED answers had right is missing from GREEN.
- [x] Declined: that an MCP call without `refs` places every label (the tool's own schema and docstring say so).
