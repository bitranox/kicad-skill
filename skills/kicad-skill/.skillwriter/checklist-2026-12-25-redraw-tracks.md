# Skill review, 2026-12-25: drawing the tracks anew

Type: reference skill, a workflow step. Change: `board redraw-tracks` is step 11 of `pcb-placement.md`; the rest of
step 11 (`board finish-tracks`) and step 12 (`board round-bends`) are for a board that is not redrawn; step 13 says when
`board ground-vias` is needed after it; the track rules of `design-rules.md` name the command and what it leaves;
`SKILL.md` lists the command and the order; `board round-bends` has no straightening and no option against it.

## RED (the text before the change)

- [x] `redraw-tracks` stands nowhere in `SKILL.md`, `design-rules.md` and `pcb-placement.md`; the track rules say "by
      hand" for the way of a track, the branch angle, the room between tracks and signal vias.
- [x] The text tells the reader to run `board round-bends` with an option that is gone with the straightening.
- [x] Nothing says that `board ground-vias` refuses a broken block group.

## GREEN (the text with the change, checked against the program)

- [x] Every command and option the pages name exists (`tests/test_skill_md.py`), and both lists of commands and tools
      hold the new one (`tests/test_command_lists.py`).
- [x] Every key the pages name under `data.` is a field of the command's answer.
- [x] The figures and the list of what can be left come from runs on copies of two real boards.

Gaps left as they are:

- No agent answered questions from the old and the new text: the task did not allow subagents, and a headless run was
  not tried instead. What stands above are text checks only, and routing by an agent is not verified.
- Which detour, step or S-bend is too much is not said: no command measures it, the reader looks at the picture.

## Checks

- [x] No rule of the user left `design-rules.md`; a rule the command follows only in part says so in its brackets.
- [x] The numbers of the steps stay, since other pages name them.
- [x] `SKILL.md` stays under the 20,000 characters a compaction keeps. What left it stands in
      `schematic-readability.md`.
- [x] ASCII, no added line past 120 columns outside tables.

Decisions: d-20261225-587a4fad, d-20261225-ba547bba, d-20261225-947b8c13, d-20261225-e079ec19, d-20261225-248ba340
