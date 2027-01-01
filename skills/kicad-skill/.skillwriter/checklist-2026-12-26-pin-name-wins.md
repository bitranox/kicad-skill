# Skill review, 2026-12-26: the name of a pin comes before a reference label

Type: reference pages. Change: `references/design-rules.md` has the rule under "Silk print" and in the checklist;
`references/pcb-placement.md` step 14 says when a label is hidden, which one goes, that it stays hidden and how to get it
back; `references/mcp-tools.md` points at it. `SKILL.md` is unchanged.

## Commands executed

- [x] `board place-texts`, then `board place-labels`, ran on a copy of a real board where one name had no place: one
      label hidden and named, all names printed, every other label placed, a second run without a change, DRC and
      netlist as before. On a copy of a second board, where every pin had its name, the file is the same byte for byte.
- [x] `board place-auto --place-only` and `board apply-moves` moved the part of a hidden label: it stays hidden.
- [x] `git diff` on the board shows `(hide yes)` below the `Reference` of each hidden label.
- [x] Which label goes, side `any` and `both`, the text of a part and the table, a label shown again, the second run:
      `tests/test_pin_names_first.py` and `tests/test_names_over_labels.py`.
- [x] The lines added stay ASCII and within 120 columns.

## Probe

- [ ] RED (old page) and GREEN (new page) with a text-only agent: what happens to a label in the only room of a pin's
      name, whether the user is told, and how to get the label back.

Decisions: d-20261226-8cbaa551, d-20261226-70cfe57a
