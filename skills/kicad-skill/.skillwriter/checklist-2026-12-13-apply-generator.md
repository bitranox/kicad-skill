# Review checklist: schematic apply-review runs only the generator its caller names

Change: the MCP paragraph and the change-list bullet state that `schematic_apply_review` reads the
generator from `schematic-generator.json` (refused without it, `GeneratorFileMissingError`), that the
CLI takes it as trailing words from the review's folder (`schematic apply-review FOLDER [--]
GENERATOR...`), and that the command a proposal's `report.json` stores is never run: the one named
must equal it, else `GeneratorDiffersError`.

- [x] Step 0b: `skill_decisions.py show kicad-skill --kind rejected,removed --full`; the one
      rejected entry (commit-message flag in an example) is unrelated.
- [x] RED (haiku, old text): the apply command line came out without generator words, the
      missing-file case answered NONE, and whether apply-review runs a command `report.json`
      names answered NONE.
- [x] GREEN (haiku, new text): all three answered right with direct quotes. Gaps reported: when
      `--` is needed, the missing-file error's name, whether the MCP path compares too. All three
      closed in the text.
- [x] Quote-back re-probe (haiku, final text): the missing-file error, the MCP comparison and the
      run location quoted back right. Remaining gaps declined: the proposal folder's naming and
      the generator file's `workdir` rule are in references/schematic-readability.md step 6 and
      the review section; a generator word that starts with `-` given without `--` is parsed as
      an option by the review command as well, which the scenario left ambiguous.
- [x] Every CLI shape the text names was run in tests/test_schematic_apply.py (words after `--`,
      one word more refused, no words refused by click).
- [x] No addresses, hosts or paths of a real machine added.
- Decisions: none - the text records a code change the user decided (final review D1), no rule about the skill's text
