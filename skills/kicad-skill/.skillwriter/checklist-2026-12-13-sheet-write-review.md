# Review checklist: Sheet.write refuses while a review's judge runs the generator

Change: the change-list bullet states that `Sheet.write` applies no list and, while
`KICAD_SKILL_DESIGN_OUT` or `KICAD_SKILL_SHEET_CHANGES` is set, writes nothing and raises
`SheetWriteInReviewError`, so a generator to be reviewed writes a `Schematic`, even of one sheet.

- [x] Step 0b: `skill_decisions.py show kicad-skill --kind rejected,removed --full`; the one
      rejected entry (commit-message flag in an example) is unrelated. The live rule
      `builders-bypass-guard` (Sheet.write writes through the guard) still holds and its bullet is
      unchanged.
- [x] RED (haiku, old text, SKILL.md lines 196-222): both questions (what a review does with a
      `Sheet.write` generator; whether `Sheet.write` applies the list) answered NONE.
- [x] GREEN (haiku, new text): both answered with direct quotes ("it writes nothing and raises
      `SheetWriteInReviewError`", "`Sheet.write` applies no list").
- [x] Gaps GREEN reported, all declined with the covering text:
      a single-sheet `Schematic` example is in references/schematic-readability.md:330 and :357;
      what the user sees is in references/schematic-readability.md:621 (the error in the end of
      the generator's output); `Sheet.write` outside a review is SKILL.md:201 (writes through the
      write guard); whether a review run may draw differently from a plain build is not this
      change's subject (the code refuses, it draws nothing).
- [x] The behaviour is executed by tests/test_schematic_judge.py
      (`test_a_generator_that_writes_with_sheet_write_is_refused_naming_it_and_the_real_sheet_is_unchanged`,
      `test_sheet_write_refuses_while_either_review_variable_is_set`).
- [x] Added lines are under 100 columns; no addresses, hosts or paths of a real machine added.
- Decisions: none - the text records a code change (failure-modes F2), no rule about the skill's text
