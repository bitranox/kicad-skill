# Skill review, 2026-12-24: lay the ground vias

Type: reference skill (a command lookup). Change: `SKILL.md` names `board ground-vias` / `board_ground_vias` in the
command list and puts it between `board round-bends` and `board place-texts` in the steps before the checks;
`references/pcb-placement.md` gets step 13 (what goes, stays and comes, the rings, the far points, `--remove`), and the
texts and labels are step 14.

## Commands executed

- [x] `board ground-vias` ran in `tests/test_ground_vias_kicad.py` through the CLI and the MCP server, with the same
      data and the same places from both; `tests/test_ground_vias.py` runs every refusal with no KiCad to start.
- [x] Each claim of step 13 has a test there: what stays and why, 12 vias round a hole, a second run, `--remove` and a
      run after it, a far point with room and one without, a result that is not written.
- [x] The pages stay ASCII, no line added is past 120 columns.
- [x] SKILL.md stays under the 20,000 characters a compaction keeps. Room was made by leaving out "A part's nets are
      listed per pin in the `.net` file that `netlist export` writes": the table of common mistakes on the same page
      says it ("`netlist export` lists each net's pins").

## Probe

- [ ] RED (old page) and GREEN (new page) with a text-only agent: when the ground vias are laid, how one is kept, and
      what to do before ground is routed again.

Decisions: none - the change names a new command and its place in the order of steps
