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

**Before you draw, place, route or print anything, read
[references/design-rules.md](references/design-rules.md).** Its rules hold for every schematic and board, THT and SMD
alike, unasked: one ground, connectors on one side, parts in line, DIP switches, no needless
signal vias, 0 and 90 degree tracks, even gaps, ground vias, and the function printed at every connector pin, switch,
pot and LED. Go through its checklist (read it again after a compaction) before you show the user any picture, sheet
or board.

## Run it

```bash
uvx kicad-skill --help          # or: uv tool install kicad-skill
kicad-skill version --json      # which kicad-cli runs, and its KiCad version
```

Needs KiCad 10 with `kicad-cli` on `PATH` (or `KICAD_CLI=/path/to/kicad-cli`). Routing also needs
git, uv and a Rust toolchain (`cargo`): `kicad-skill route setup` builds the router once from a
pinned source commit (about a minute) and every later call reuses the build.

## Pick the entry point

| Task                                                                  | Use                                                                      |
|-----------------------------------------------------------------------|--------------------------------------------------------------------------|
| A check, an export or a routing step in a shell or script             | the CLI, `--json` on every command                                       |
| The same from Claude Code with the MCP server connected               | the MCP tools (same operations, same envelope)                           |
| Draw schematic sheets (one, or root and children), derive a footprint | Python only: `kicad_skill.schematic`, `kicad_skill.footprint`            |
| Move or turn parts of a generated schematic, or let Claude propose it | `sheet-changes.json` beside the root; `schematic review`, `apply-review` |
| Checks and exports inside your own Python build script                | `kicad_skill.check`, `kicad_skill.fab`, `kicad_skill.guard`              |

CLI commands: `version`, `erc`, `drc` (`--refill-zones --save-board` writes the refilled board), `netlist same`,
`netlist export`, `schematic check`, `bom`, `fab export`, `jlc`, `jobset run`, `route setup`,
`route all|nets|component`, `route undo`, `board move`, `board rename-net`, `board place-auto`, `board align-parts`,
`board problems`, `board area`, `board nearest-fit`, `board apply-moves`, `board draw-routes`, `board steer-routes`,
`board route-blocks`, `board redraw-tracks`, `board finish-tracks`, `board round-bends`, `board ground-vias`,
`board place-texts`, `board place-labels`, `board pour-check`, `board review-placement`, `board apply-review`,
`board judge-moves`, `schematic review`, `schematic apply-review`, `schematic judge-changes`. The MCP tool of each and
the fields it takes: [references/mcp-tools.md](references/mcp-tools.md). Most are the command with underscores
(`board_apply_moves`); `board move` is `footprint_move`.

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
| Changed on disk while the command ran                                    | refused, `--force` or not; the change stays              |
| Tracked, uncommitted changes                                             | refused; `--force` overwrites and keeps `<file>.bak`     |
| Tracked and committed                                                    | written; git holds the old text                          |
| Outside git, or untracked                                                | written after a `<file>.bak` copy                        |

- A refusal is `answer: no`, exit 1, `data.write.verdict` and `data.write.reason`. Nothing was written.
  `refuse_dirty`: commit, or `--force`. `refuse_changed` (the file changed while the command ran) and `refuse_busy`
  (no turn within 30 s beside another write, or no lock file for it): run the command again. `refuse_locked`: next
  line.
- Never pass `--force` to get past a lock: it does not, by design. A lock means unsaved edits in an
  open editor would be lost, or a crashed KiCad left it behind. Ask the person to close KiCad
  there; only when they confirm KiCad no longer runs, delete the lock file the reason names.
- Never hand-edit a KiCad file to get around a refusal.
- Every write reports `bytes_before/after`, `lines_added/removed` and the `.bak` it kept.

## Change part of a board: move, then re-route only those nets

Where a part should go, before or after a move, follows the placement rules in
[references/pcb-placement.md](references/pcb-placement.md).

A written board has uncommitted changes, and the next write is refused with `refuse_dirty`. Commit between steps
(each step is then one undoable commit), or pass `--force` on the later steps and accept a `.bak` each time.

For a part in no routed block:

```bash
kicad-skill board move board.kicad_pcb R2 --rotate 90 --json   # turns about the courtyard centre
git commit -m "Turn R2" board.kicad_pcb
kicad-skill route component board.kicad_pcb R2 --reroute --track-width 0.5 --json
```

- `board move REFERENCE` takes `--rotate DEGREES` (counter-clockwise on screen), `--x/--y` (the new
  origin in mm, both or neither) and `--about centre|origin` (default `centre`, the courtyard's
  centre; `origin` turns as KiCad does). Of a part in no routed block the old tracks stay where they were;
  re-route its nets next, its power nets included (`--power-net`, below).
- **A part of a routed block** (`board route-blocks` made it: a KiCad group `block:NAME` in the board file) needs no
  re-route after `board move`: the block and the nets that leave it are routed again in the same call, one to two and
  a half minutes on 46 parts, and the board is written only when it came out better. `no` means it is as it was: read
  `data.not_written`. `--keep always` writes the place although it is not better, but never one where the part does
  not fit, or a board whose block could not be routed again or lost something. Its capacitors stay behind;
  `board apply-moves` (references/pcb-placement.md, step 10) takes them along, so use that for an IC.
- `route component REFS... --reroute` deletes the copper of those parts' nets and routes them
  again. The router leaves power nets such as GND out of a part's nets; a power net comes along
  when a `--power-net PATTERN=WIDTH` matches it, as a whole net across the board, at that width:
  `kicad-skill route component board.kicad_pcb R2 --reroute --power-net 'GND=0.6' --json`.
  `kicad-skill route undo board.kicad_pcb R2 --components --power-net GND` deletes that whole net
  the same way (an undo needs no width).
  `--power-net` is repeatable and takes fnmatch patterns such as `'VCC*'`; one that matches none
  of the parts' nets adds nothing. The DRC covers the whole board, so a moved part's power pin left on a
  stale track holds the result back, unless a copper zone reaches it or a `--power-net` brings its net along.
  A net a routed block holds copper of keeps that copper and is only joined; `skipped` names it.
- `route undo` only deletes; `route all` routes what is not routed yet.
- Sizes left out (`--track-width`, `--clearance`, `--via-size`, `--via-drill`) keep the board's Default net class.
  `--escalation off` (the default) keeps them exact, but a wide net may run narrower for up to 2 mm of track where it
  enters a pad; `board` or `fab` let the router narrow a net that does not fit.
- Nothing outside the request is ripped up. Only `--rip-existing PATTERN` lets the router rip
  routed nets matching it when they block.

**Judge the result by the envelope, never by the router's exit.** KiCadRoutingTools exits 0 even
when nets stay unrouted; `kicad-skill` therefore runs KiCad's DRC on the routed copy and answers
`yes` only when every router run exited 0 AND `data.drc` shows 0 unconnected and 0 errors. Read:

- `data.changed_nets`: every net whose copper changed, with tracks, vias, widths and length before
  and after. It must hold only the nets you asked for; `data.unchanged_nets` counts the rest.
- `data.drc`: `{unconnected, errors, warnings, errors_by_type}`.
- `data.runs[].log`: the router's own output, for why a net failed.

**A route or re-route that leaves anything unconnected is not written.** When the DRC of the
routed copy shows unconnected items or errors, the board on disk stays as it was, the answer is
`no` and `data.not_written` says why. `data.changed_nets` and `data.drc` still describe the result
that was held back, so try other rules, another position, or `--rip-existing`, and run again.
`--keep-partial` (MCP: `keep_partial=true`) writes such a result anyway, through the guard, and
the answer stays `no`; go back from it with `git checkout -- board.kicad_pcb` or the `.bak` the
write named. `route undo` is always written and answers `yes` once its run succeeded: it leaves
its nets unconnected by design.

## Before calling a board done, or files ready to order

```bash
kicad-skill schematic check board.kicad_sch --json   # ERC; the sheet vs board.net and the board
kicad-skill drc board.kicad_pcb --json               # with parity against board.kicad_sch
kicad-skill board pour-check board.kicad_pcb --json  # each ground one piece
kicad-skill netlist same board.kicad_sch board.kicad_pcb --json   # same pins joined
kicad-skill fab export board.kicad_pcb --positions --json
kicad-skill jlc board.kicad_pcb --json               # JLCPCB BOM + CPL into fab/
```

- All must answer `yes`, with nothing under `skipped`, before you say the files are ready.
- `jlc` answers `no` while a fitted part has no LCSC number (`data.no_lcsc`) or no position
  (`data.missing_position`); it still writes both files, so a written CSV is not a ready order.
- Before these checks come, in this order, `board redraw-tracks` (about 10 minutes; `board round-bends` after it when
  the board has routed blocks), `board ground-vias`, `board place-texts`, `board place-labels`. The whole way from the
  netlist to the order: the table under "Placement workflow" in references/pcb-placement.md.
- Parts crooked or turned at random although the placement is good: `board align-parts` puts them into rows and draws
  the tracks anew (10 to 60 minutes). When, and what it leaves to you: "Parts into rows" on the same page.
- Zones: `drc --refill-zones` refills for the check only; add `--save-board` to write the refilled
  board (through the guard) before `fab export`, so the Gerbers carry the fills.
- `fab export` takes the BOM from the schematic; with `--netlist board.net` (a board built from a
  netlist file) it takes it from that file and refuses one the schematic does not match. Renders
  are on by default (`--no-renders` skips them).
- For a design review read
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
  (`SheetError` lists each problem). Check the written sheet with `kicad-skill schematic check`.
- `kicad_skill.footprint`: `Footprint.load` a stock `.kicad_mod`, rename, replace or add pads,
  `heatsink_pad` (a plated pad with a thermal-via grid in place of a screw hole),
  `write_footprint`. The output is reproducible: building twice gives the same bytes.
- `Sheet.write`, `write_footprint` and `write_fp_lib_table` write through the write guard, like the commands,
  `force=True` standing for `--force`: a refusal raises `WriteRefusedError` (its `.decision` says why). An unchanged
  file is left as it is, lock or not. Ask `check_write(path, force=...).allowed` from `kicad_skill.guard` before a
  build that writes many files; it also flags a file the build would leave unchanged.
- Every module's docstring has a runnable example: `python -c "import kicad_skill.footprint as m;
  help(m)"`.
- A design of several sheets is a `Schematic` (`new_sheet`, `add_sheet`, hierarchical labels);
  `Layout(sheet)` places parts by role (`chain`, `decouple`, `pull`, `edge_label`, ...) instead of
  coordinates; `lint()` reports what a reader trips over, by rule id, and never blocks `write()`.
- Moves and turns on top of what a generator draws go into `sheet-changes.json` beside the root, never into the
  written sheet: a design's `write` applies the list each time. `kicad-skill schematic review ROOT GENERATOR...` lets
  Claude Code propose one, `schematic apply-review FOLDER GENERATOR...` merges it in.
- The rules for a readable sheet, the drawing workflow, the change list and the review, and restructuring a
  netlist-style sheet: [references/schematic-readability.md](references/schematic-readability.md).

## Common mistakes

| Mistake                                          | Instead                                                                                                         |
|--------------------------------------------------|-----------------------------------------------------------------------------------------------------------------|
| `route undo` then `route nets` as two writes     | one `route ... --reroute`: one write, one commit; the second is refused as dirty                                |
| `import pcbnew` to find a part's nets or move it | `route component REF` finds its nets; `netlist export` lists each net's pins; `board move`                      |
| `sed` on a board to follow a renamed net         | `board rename-net BOARD OLD NEW`: every pad, track, via and zone; refuses a name already in use (joins nets)    |
| Copying JLCPCB limits by hand                    | `templates/jlcpcb_2layer.kicad_dru` (and `jlcpcb_4layer`) in this skill's folder, or `kicad_skill.fab.dru_text` |

## References

Use the Read tool to load the page a task needs.

| Page                                                                        | Read it for                                                                                  |
|-----------------------------------------------------------------------------|----------------------------------------------------------------------------------------------|
| [design-rules.md](references/design-rules.md)                               | FIRST, for every schematic and board: standing rules, which one wins, checklist              |
| [kicad-versions-and-backends.md](references/kicad-versions-and-backends.md) | pcbnew vs IPC (kipy) vs kicad-cli, KiCad 11, kicad-cli commands, file versions               |
| [schematic-readability.md](references/schematic-readability.md)             | readable-sheet rules, `Schematic`/`Layout`/`lint()`, change lists, review, restructuring     |
| [pcb-placement.md](references/pcb-placement.md)                             | where parts go and the steps from placement to order; parts into rows, blocks, redraw, silk  |
| [fab-jlcpcb.md](references/fab-jlcpcb.md)                                   | JLCPCB board limits, assembly, part selection, the order checklist                           |
| [design-review.md](references/design-review.md)                             | the review contract, minimum checklist and report                                            |
| [mcp-tools.md](references/mcp-tools.md)                                     | the MCP tool of each command and the fields of its arguments                                 |
| [gotchas.md](references/gotchas.md)                                         | measured traps: kicad-cli, schematic generation, footprints, pcbnew, Freerouting, parts APIs |

The router's source, commit and local patches are the `[krt]` configuration section
(`kicad-skill config --section krt`); override one with `kicad-skill --set krt.commit=<sha>
route setup`.
