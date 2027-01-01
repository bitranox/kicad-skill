# Skill review, 2026-12-26: no print under a part

Type: reference pages. Change: `references/design-rules.md` has two rules under "Silk print" (no print under a part, a
connector's names away from its plug) and a line in the checklist; `references/pcb-placement.md` says in rule 30 what
"under a part" means and names `text-under-part`, and step 14 says what `place-texts` does when only such places are
free and what `at_plug` marks; `references/mcp-tools.md` points at it. `SKILL.md` is unchanged.

## Commands executed

- [x] `board place-texts`, then `board place-labels`, ran on copies of two real boards with every connector named on
      both sides: no text or label under a part, and `board problems` names neither `text-under-part` nor
      `reference-over-courtyard`. Both sides of both looked at in a KiCad render with the parts shown.
- [x] On the same boards before, the lint names the one text that stood under its connector.
- [x] What counts as under a part, the reason in `not_placed`, side `any` and `at_plug`:
      `tests/test_print_outside_parts.py`. The two lint rules: `tests/test_print_under_parts_lint.py`.
- [x] The pages stay ASCII, no line added is past 120 columns.

## Probe

- [ ] RED (old page) and GREEN (new page) with a text-only agent: where a connector's names go when the front has no
      room, and whether to print one under the connector by hand.

Decisions: d-20261226-0222dbc5, d-20261226-507bd48f
