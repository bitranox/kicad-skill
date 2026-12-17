---
name: kicad-skill
description: Use when working on KiCad schematics, boards or footprints from code or the command line - ERC, DRC, checking that a schematic and a board (or a .net) join the same pins, Gerbers, drill files, BOM, pick-and-place, JLCPCB BOM and CPL, placing parts on a board (decoupling distance, power entry order, analog and digital zones, edge and hole clearance), routing a board or re-routing selected nets after moving or turning a part, deleting tracks of chosen nets, writing a .kicad_pcb or .kicad_sch that KiCad may have open or that has uncommitted changes, drawing a schematic sheet or deriving a footprint in Python, moving or turning symbols, labels or blocks of a generated schematic so the change survives the next generator run, or when about to import pcbnew, which KiCad 11 removes.
---

# kicad-skill

KiCad 10 boards as code, without `pcbnew`. Every electrical answer comes from KiCad itself
(`kicad-cli`); every KiCad design file the CLI, the MCP tools or the Python builders write goes
through one write guard; routing runs KiCadRoutingTools on a copy of the board and writes only a
complete result. Every flag is in `kicad-skill <command> --help`; this page gives what `--help`
cannot.

## Run it

```bash
uvx kicad-skill --help          # or: uv tool install kicad-skill
kicad-skill version --json      # which kicad-cli runs, and its KiCad version
```

Needs KiCad 10 with `kicad-cli` on `PATH` (or `KICAD_CLI=/path/to/kicad-cli`). Routing also needs
git, uv and a Rust toolchain (`cargo`): `kicad-skill route setup` builds the router once from a
pinned source commit (about a minute) and every later call reuses the build.

## Pick the entry point

| Task                                                                         | Use                                                                                     |
|------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------|
| A check, an export or a routing step in a shell or script                    | the CLI, `--json` on every command                                                      |
| The same from Claude Code with the MCP server connected                      | the MCP tools (same operations, same envelope)                                          |
| Draw schematic sheets (one, or a root with child sheets), derive a footprint | the Python API: `kicad_skill.schematic`, `kicad_skill.footprint` (no CLI or MCP tool)   |
| Move or turn parts of a generated schematic, or have Claude Code propose it  | `sheet-changes.json` beside the root; `schematic review`, then `schematic apply-review` |
| Checks and exports inside your own Python build script                       | `kicad_skill.check`, `kicad_skill.fab`, `kicad_skill.guard`                             |

CLI command and MCP tool names: `version`, `erc`, `drc`, `netlist same` / `netlist_same`, `netlist export` /
`netlist_export`, `schematic check` / `schematic_check`, `bom`, `fab export` / `fab_export`, `jlc`,
`jobset run` / `jobset_run`, `drc --refill-zones --save-board` / `drc_refill`, `route setup` /
`route_setup`, `route all|nets|component` / `route`, `route undo` / `route_undo`, `board move` /
`footprint_move`, `board rename-net` / `net_rename`, `board place-auto` / `board_place_auto`,
`board problems` / `board_problems`, `board area` / `board_area` and `board_area_render`,
`board nearest-fit` / `board_nearest_fit`, `board apply-moves` / `board_apply_moves`,
`board draw-routes` / `board_draw_routes`, `board steer-routes` / `board_steer_routes`,
`board round-bends` / `board_round_bends`, `board place-labels` / `board_place_labels`,
`board pour-check` / `board_pour_check`, `board review-placement` / `board_review_placement`,
`board apply-review` / `board_apply_review`, `board judge-moves` (CLI only: the review's judge),
`schematic review` / `schematic_review`, `schematic apply-review` / `schematic_apply_review`, and
`schematic judge-changes` (CLI only: its judge).
The MCP `route` tool takes `request: {scope: all|nets|components, names,
reroute, rules: {track_width, clearance, via_size, via_drill, power_nets, escalation,
rip_existing}}` and `keep_partial`; `route_undo` takes `scope: nets|components`, `names` and
`power_nets` (patterns); `footprint_move` takes `move: {reference, x, y, rotate, about}`;
`board_apply_moves` takes `moves: {moves: [{reference, shift, rotate, caps_along} or {block or parts, shift, rotate,
caps_along}], roles, netlist, keep: better|always}`;
`board_problems` and `board_area` take `files: {roles, netlist}`; `net_rename`
takes `old`, `new` and `force`; `board_review_placement` takes `board` and `review: {roles, netlist, llm_model,
llm_max_usd}`; `board_apply_review` and `schematic_apply_review` take `proposal`, `accept` and `force`;
`schematic_review` takes `root` and `review: {netlist, llm_model, llm_max_usd}`. `schematic_review` and
`schematic_apply_review` run only the generator `schematic-generator.json` beside the root names
(`{"argv": [...], "workdir": "."}`) and refuse without that file (`GeneratorFileMissingError`). The CLI
takes the generator as trailing words, from the folder the review ran in: `schematic apply-review FOLDER
[--] GENERATOR...`, with `--` before them when one starts with `-`. Apply-review never runs the command a
proposal's `report.json` stores: the one named (the CLI's words or the MCP generator file) must
equal it, else `GeneratorDiffersError` names both and nothing runs.

Never `import pcbnew` in new code: KiCad 11 removes the SWIG module. The package itself contains no
`pcbnew`, and does not edit an open board live over KiCad's IPC API.

## Read every answer the same way

`--json` prints one envelope `{ok, command, answer, data, skipped}` (`--json-bare` prints `data`
only); diagnostics go to stderr. The MCP tools return the same envelope.

- `answer` is `yes` (clean, same, written) or `no` (violations, differences, a refused write).
  Exit code 0 = yes, 1 = no, 2 = could not run (missing file, kicad-cli missing or failing,
  usage error).
- `skipped` lists checks that applied but could not run. A skipped check is never a pass: say so
  when you report.
- `--fail-on warning` makes ERC/DRC warnings answer `no` too (default: errors only).

## The write guard

Applies to `.kicad_sch`, `.kicad_pcb`, `.kicad_pro`, `.kicad_mod`, `.kicad_sym`, `.kicad_dru`.
Generated outputs (Gerbers, BOM, CPL, PDF, renders) are overwritten freely.

| Situation                                                                | Result                                                   |
|--------------------------------------------------------------------------|----------------------------------------------------------|
| A KiCad lock beside the file (`~<name>.<ext>.lck`) or the project's lock | refused, `--force` or not; the reason names who holds it |
| Tracked, uncommitted changes                                             | refused; `--force` overwrites and keeps `<file>.bak`     |
| Tracked and committed                                                    | written; git holds the old text                          |
| Outside git, or untracked                                                | written after a `<file>.bak` copy                        |

- A refusal is `answer: no`, exit 1, `data.write.verdict` (`refuse_locked`, `refuse_dirty`) and
  `data.write.reason`. Nothing was written.
- Never pass `--force` to get past a lock: it does not, by design. A lock means unsaved edits in an
  open editor would be lost, or a crashed KiCad left it behind. Ask the person to close KiCad
  there; only when they confirm KiCad no longer runs, delete the lock file the reason names, then
  repeat the command.
- Never hand-edit or `sed` a KiCad file to get around a refusal.
- Every write reports `bytes_before/after`, `lines_added/removed` and the `.bak` it kept.

## Change part of a board: move, then re-route only those nets

Where a part should go, before or after a move, follows the placement rules in
[references/pcb-placement.md](references/pcb-placement.md).

A command that writes the board leaves it with uncommitted changes, and the next write is refused
with `refuse_dirty`. Commit between steps (each step is then one undoable
commit), or pass `--force` on the later steps and accept a `.bak` each time.

```bash
kicad-skill board move board.kicad_pcb R2 --rotate 90 --json   # turns about the courtyard centre
git commit -m "Turn R2" board.kicad_pcb
kicad-skill route component board.kicad_pcb R2 --reroute --track-width 0.5 --json
```

- `board move REFERENCE` takes `--rotate DEGREES` (counter-clockwise on screen), `--x/--y` (the new
  origin in mm, both or neither) and `--about centre|origin` (default `centre`, the courtyard's
  centre; `origin` turns as KiCad does). The part's old tracks stay where they were; re-route its
  nets next, its power nets included (`--power-net`, below).
- `route component REFS... --reroute` deletes the copper of those parts' nets and routes them
  again. The router leaves power nets such as GND out of a part's nets; a power net comes along
  when a `--power-net PATTERN=WIDTH` matches it, as a whole net across the board, at that width:
  `kicad-skill route component board.kicad_pcb R2 --reroute --power-net 'GND=0.6' --json`.
  `kicad-skill route undo board.kicad_pcb R2 --components --power-net GND` deletes that whole net
  the same way (an undo needs no width).
  `--power-net` is repeatable and takes fnmatch patterns such as `'VCC*'`; one that matches none
  of the parts' nets adds nothing. A part's nets are listed per pin in the `.net` file that
  `netlist export` writes. The DRC that decides the answer and the write covers the whole board,
  so a moved part's power pin left on a stale track counts as unconnected, and holds the result
  back, unless a copper zone reaches it or a `--power-net` brings its net along.
- `route undo` only deletes; `route all` routes what is not routed yet.
- Sizes left out (`--track-width`, `--clearance`, `--via-size`, `--via-drill`) keep the board's
  Default net class. `--escalation off` (the default) keeps them exact; `board` or `fab` let the
  router narrow a net that does not fit.
- Nothing outside the request is ripped up. Only `--rip-existing PATTERN` lets the router rip
  routed nets matching it when they block.

**Judge the result by the envelope, never by the router's exit.** KiCadRoutingTools exits 0 even
when nets stay unrouted; `kicad-skill` therefore runs KiCad's DRC (zones refilled, not saved) on the
routed copy, beside the board's own project and rules, and answers `yes` only when every router
run exited 0 AND `data.drc` shows 0 unconnected and 0 errors. Read:

- `data.changed_nets`: every net whose copper changed, with tracks, vias, widths and length before
  and after. It must hold only the nets you asked for; `data.unchanged_nets` counts the rest.
- `data.drc`: `{unconnected, errors, warnings, errors_by_type}`.
- `data.not_written`: why the board was not written; empty when it was.
- `data.runs[].log`: the router's own output, for why a net failed.

**A route or re-route that leaves anything unconnected is not written.** When the DRC of the
routed copy shows unconnected items or errors, the board on disk stays as it was, the answer is
`no`, `data.write` is `null`, and `data.not_written` reads `not written: <n> unconnected, <m>
errors; pass --keep-partial ...`. `data.changed_nets` and `data.drc` still describe the result
that was held back, so try other rules, another position, or `--rip-existing`, and run again.
`--keep-partial` (MCP: `keep_partial=true`) writes such a result anyway, through the guard, and
the answer stays `no`; go back from it with `git checkout -- board.kicad_pcb` or the `.bak` the
write named. `route undo` is always written and answers `yes` once its run succeeded: it leaves
its nets unconnected by design.

## Before calling a board done, or files ready to order

```bash
kicad-skill schematic check board.kicad_sch --json   # ERC; the sheet vs board.net and the board
kicad-skill drc board.kicad_pcb --json               # with parity against board.kicad_sch
kicad-skill netlist same board.kicad_sch board.kicad_pcb --json   # same pins joined, names ignored
kicad-skill fab export board.kicad_pcb --positions --json
kicad-skill jlc board.kicad_pcb --json               # JLCPCB BOM + CPL into fab/
```

- All five must answer `yes`, with nothing under `skipped`, before you say the files are ready.
- `jlc` answers `no` while a fitted part has no LCSC number (`data.no_lcsc`) or no position
  (`data.missing_position`); it still writes both files, so a written CSV is not a ready order.
- Before these checks, after the last routing: `board round-bends` (references/pcb-placement.md, step 11).
- Zones: `drc --refill-zones` refills for the check only; add `--save-board` to write the refilled
  board (through the guard) before `fab export`, so the Gerbers carry the fills.
- `fab export` takes the BOM from the schematic; with `--netlist board.net` (a board built from a
  netlist file) it takes it from that file and refuses one the schematic does not match. Renders
  are on by default (`--no-renders` skips them).
- For a design review (what to check, what counts as evidence, how to report) read
  [references/design-review.md](references/design-review.md).

## Python API in one screen

```python
from pathlib import Path

from kicad_skill.schematic import Orientation, Sheet, read_netlist

sheet = Sheet(read_netlist(Path("board.net")), project="board", title="Power supply")
r1 = sheet.place("R1", (50.8, 50.8), orient=Orientation(90))
sheet.wire(r1["1"], (50.8, 40.64))
sheet.power("+5V", (50.8, 40.64))
sheet.write(Path("sheets/power.kicad_sch"))  # refused with every problem while the wires disagree
```

- `Sheet` takes parts, values and footprints from the netlist and symbols from the installed
  KiCad libraries, and refuses to write a sheet whose connections disagree with the netlist
  (`SheetError` lists each problem with its position). Check the written sheet with
  `kicad-skill schematic check`.
- `kicad_skill.footprint`: `Footprint.load` a stock `.kicad_mod`, rename, replace or add pads,
  `heatsink_pad` (a plated pad with a thermal-via grid in place of a screw hole),
  `write_footprint`. The output is reproducible: building twice gives the same bytes.
- `Sheet.write`, `write_footprint` and `write_fp_lib_table` write through the write guard, like
  the commands: a file open in KiCad raises `WriteRefusedError` (its `.decision` says why) even
  with `force=True`; a tracked file with uncommitted changes raises it too unless `force=True`,
  and then `<file>.bak` keeps those changes; a file outside git or untracked gets a `.bak` first.
  An unchanged file is left as it is, lock or not. Ask `check_write(path, force=...).allowed` from
  `kicad_skill.guard` before a build that writes many files; it does not see the new content, so
  it also flags a file the build would leave unchanged.
- Every module's docstring has a runnable example: `python -c "import kicad_skill.footprint as m;
  help(m)"`.
- A design of several sheets is a `Schematic` (`new_sheet`, `add_sheet`, hierarchical labels);
  `Layout(sheet)` places parts by role (`chain`, `decouple`, `pull`, `edge_label`, ...) instead of
  coordinates; `lint()` reports what a reader trips over, by rule id, and never blocks `write()`.
- A design's `write` applies `sheet-changes.json` beside the root first: moves of symbols, labels,
  blocks, texts and flags, and turns, on top of what the generator draws, so they survive every generator run. An entry
  that would change a connection or damage the drawing raises `ChangeListError` and nothing is
  written; one whose part is no longer where it says is skipped with a warning; `drag-receipt.json`
  says what became of each. `kicad-skill schematic review ROOT GENERATOR...` lets Claude Code
  propose such a list beside the root, and `schematic apply-review FOLDER GENERATOR...` merges it in.
  `Sheet.write` applies no list, and while a review's judge runs the generator (the
  `KICAD_SKILL_DESIGN_OUT` or `KICAD_SKILL_SHEET_CHANGES` variable set) it writes nothing and raises
  `SheetWriteInReviewError`: a generator to be reviewed writes a `Schematic`, even of one sheet.
- The rules for a readable sheet and who checks each, the drawing workflow (helpers, `problems()`,
  `lint()`, write, look at a PDF render), the change list and the review, and restructuring a
  netlist-style sheet: [references/schematic-readability.md](references/schematic-readability.md).

## Common mistakes

| Mistake                                          | Instead                                                                                                         |
|--------------------------------------------------|-----------------------------------------------------------------------------------------------------------------|
| `--force` to get past "open in KiCad"            | it never does; close KiCad there, or delete a stale lock once the owner confirms                                |
| `route undo` then `route nets` as two writes     | one `route ... --reroute`: one write, one commit; the second is refused as dirty                                |
| Trusting a router exit code of 0                 | `answer`, `data.drc` and `data.changed_nets`                                                                    |
| `import pcbnew` to find a part's nets or move it | `route component REF` finds its nets; `netlist export` lists each net's pins; `board move`                      |
| `sed` on a board to follow a renamed net         | `board rename-net BOARD OLD NEW`: every pad, track, via and zone; refuses a name already in use (joins nets)    |
| A skipped check reported as passed               | report `skipped` by name                                                                                        |
| Copying JLCPCB limits by hand                    | `templates/jlcpcb_2layer.kicad_dru` (and `jlcpcb_4layer`) in this skill's folder, or `kicad_skill.fab.dru_text` |

## References

Use the Read tool to load the page a task needs.

| Page                                                                        | Read it for                                                                                                 |
|-----------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------|
| [kicad-versions-and-backends.md](references/kicad-versions-and-backends.md) | pcbnew vs IPC (kipy) vs kicad-cli, KiCad 11 changes, the kicad-cli commands and flags, file format versions |
| [schematic-readability.md](references/schematic-readability.md)             | readable-sheet rules, `Schematic`/`Layout`/`lint()`, drawing from code, change lists, review, restructuring |
| [pcb-placement.md](references/pcb-placement.md)                             | where parts go on a board: zones, grounding, decoupling distance, power entry, thermal, edges, holes, silk  |
| [fab-jlcpcb.md](references/fab-jlcpcb.md)                                   | JLCPCB board limits, assembly, part selection, the order checklist                                          |
| [design-review.md](references/design-review.md)                             | the review contract, minimum checklist and report                                                           |
| [gotchas.md](references/gotchas.md)                                         | measured traps: kicad-cli, schematic generation, footprints, pcbnew, Freerouting, parts APIs                |

The router's source, commit and local patches are the `[krt]` configuration section
(`kicad-skill config --section krt`); override one with `kicad-skill --set krt.commit=<sha>
route setup`.
