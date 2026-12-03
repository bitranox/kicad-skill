# KiCad versions and automation backends

Which ways of driving KiCad from code work on KiCad 10 and which survive into KiCad 11, which `kicad-cli` commands and
flags automation relies on, and which file format versions KiCad writes.

## Backends

| Backend                            | KiCad 9 and 10                                                       | KiCad 11                                         |
|------------------------------------|----------------------------------------------------------------------|--------------------------------------------------|
| `pcbnew` Python module (SWIG)      | works, deprecated since 9.0                                          | planned to be removed                            |
| IPC API (`kicad-python`)           | PCB editor only, needs a running KiCad GUI, no plotting or exporting | adds the schematic editor, headless use, exports |
| `kicad-cli`                        | checks, exports, upgrades, jobsets                                   | same, plus the headless IPC server (see below)   |
| Editing the files as S-expressions | always possible; KiCad must not have the file open                   | same                                             |

### pcbnew (SWIG)

The KiCad developer documentation (https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/) says: "The SWIG-based
Python bindings in KiCad are deprecated as of KiCad 9.0 and will be removed in a future version" and "The current plan
is to remove the SWIG bindings in KiCad 11.0."

Consequences for code that must keep working:

- Nothing in `kicad_skill` imports `pcbnew`; a test refuses any file under `src/` that names it.
- `pcbnew` still does useful work on KiCad 10 (placing footprints, filling zones, Specctra DSN export and SES import
  through `pcbnew.ExportSpecctraDSN` and `pcbnew.ImportSpecctraSES`). Treat any such script as KiCad 10 only.
- The module binds to the Python it was built against, not the one importing it; see `gotchas.md`.

### IPC API and kicad-python

The IPC API lets an external program talk to KiCad over a local socket. The official Python client is the PyPI package
`kicad-python`, imported as `kipy`. What the developer documentation
(https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/) states:

- "The KiCad IPC API is a feature in KiCad 9.0 and up that allows third-party applications to interact with KiCad."
- "The IPC API in KiCad 9 and 10 only supports communication with a running instance of the KiCad GUI."
- "KiCad 9 and 10 only support IPC API plugins in the PCB Editor." "KiCad 11 adds support for plugins in the Schematic
  Editor."
- "The IPC API in KiCad 9 and 10 has no support for plotting or exporting files from KiCad designs." "This support was
  added for KiCad 11 and up."
- "Support for running in headless mode through `kicad-cli` was added for KiCad 11."

Not verified: the exact name of the KiCad 11 headless command. It is often written as `kicad-cli api-server`, but the
pages above do not name it, and KiCad 10's `kicad-cli` has no such subcommand (its top-level commands are `fp`,
`jobset`, `pcb`, `sch`, `sym` and `version`). The import name `kipy` is not stated on those pages; it is the only
top-level package in the `kicad-python` 0.9.3 wheel on PyPI.

Practical rule: on KiCad 10 the IPC API is for live edits of a board open in the PCB editor. Everything that must run
without a GUI (CI, a build script) goes through `kicad-cli` or through the files.

## kicad-cli commands used by automation

Every flag below was read from `kicad-cli <command> --help` of KiCad 10.0.8. Check `--help` again on another version
before relying on a flag.

### Checks

```bash
kicad-cli sch erc --format json --severity-all --exit-code-violations -o erc.json board.kicad_sch
kicad-cli pcb drc --format json --schematic-parity --severity-all --exit-code-violations -o drc.json board.kicad_pcb
```

- `--format json` or `report` (text, the default); `--units mm|in|mils`.
- `--severity-error`, `--severity-warning`, `--severity-exclusions` can be combined; `--severity-all` means all of them.
- `--exit-code-violations` makes the command exit 5 when it reports any violation. Without the flag it exits 0 even
  with violations. Measured on KiCad 10.0.8: warnings alone also give 5 when they are included in the report; with
  `--severity-error` only errors count.
- `pcb drc --schematic-parity` compares the board with the schematic next to it. In the JSON, parity problems are in
  their own list `schematic_parity`, unconnected items in `unconnected_items`, and everything else in `violations`.
  An ERC JSON has `sheets`, each with its `violations`. Every violation carries `type`, `severity`, `description` and
  `items`.
- `description` is translated into the user's locale; branch on `type`, never on the text.
- `pcb drc --refill-zones` refills zones before checking; `--save-board` saves the board afterwards and, per the help
  text, must be used with `--refill-zones`. `--all-track-errors` reports every error of a track instead of the first.
- `-D key=value` (`--define-var`) overrides a project text variable for the run.

### Netlist, BOM and schematic output

- `sch export netlist [--format kicadsexpr|kicadxml|cadstar|orcadpcb2|spice|spicemodel|pads|allegro] -o out.net`
  (default `kicadsexpr`). This netlist, exported across the whole hierarchy, is the reference for every
  connectivity check.
- `sch export bom -o bom.csv --fields ... --labels ... --group-by ... --exclude-dnp`; field names such as `${QUANTITY}`
  and `${DNP}` are generated fields. `--preset` and `--format-preset` use presets stored in the schematic.
- `sch export pdf` and `sch export svg` (`--black-and-white`, `--exclude-drawing-sheet`, `--theme`, `--pages`). For
  looking at a sheet use the PDF, see `gotchas.md`.

### Fabrication output

- `pcb export gerbers -o DIR [--layers F.Cu,B.Cu,...] [--board-plot-params] [--check-zones] [--no-x2] [--no-netlist]
  [--subtract-soldermask] [--use-drill-file-origin] [--precision 5|6]`. `--board-plot-params` uses the plot settings
  stored in the board.
- `pcb export drill -o DIR [--format excellon|gerber] [--excellon-separate-th] [--generate-map --map-format
  pdf|gerberx2|ps|dxf|svg] [--excellon-units mm|in] [--drill-origin absolute|plot]`.
- `pcb export pos -o pos.csv --format csv --units mm --side both [--smd-only] [--exclude-fp-th] [--exclude-dnp]
  [--bottom-negate-x] [--use-drill-file-origin]`. Note the default units are inches.
- `pcb export step -o board.step [--force] [--no-dnp] [--board-only] [--include-tracks] [--include-zones]`, and the
  other 3D formats (`glb`, `stl`, `vrml`, `brep`, `stpz`, `xao`, `ply`, `u3d`, `3dpdf`).
- `pcb export pdf` and `pcb export svg` per layer list; `pcb export ipc2581`, `odb`, `ipcd356`, `gencad`, `dxf`,
  `stats`.
- `pcb render -o top.png --side top|bottom|left|right|front|back --quality basic|high|user|job_settings --width W
  --height H [--rotate X,Y,Z] [--zoom Z] [--perspective] [--background transparent|opaque|default]`.
- `fp export svg --footprint NAME -o DIR LIBDIR` and `sym export svg --symbol NAME -o DIR LIB.kicad_sym` draw library
  items.
- `pcb render` lists `-h` both for `--help` and for `--height`; write `--height`.

### Jobsets and upgrades

- `jobset run --file board.kicad_jobset [--output ID] [--stop-on-error] INPUT_FILE` runs the outputs defined in a
  jobset file saved from KiCad. The help names the positional argument only "Input file"; that it is the project file
  is not verified.
- `sch upgrade [--force] FILE`, `pcb upgrade [--force] FILE`, `sym upgrade [--force] [-o OUT] FILE_OR_DIR` and
  `fp upgrade [--force] [-o OUTDIR] FILE_OR_DIR` resave a file in the current format.
- `pcb import --format auto|pads|altium|eagle|cadstar|fabmaster|pcad|solidworks` converts other tools' boards.

### No Specctra DSN or SES in kicad-cli

KiCad 10's `kicad-cli` has no Specctra support: `pcb export` lists no DSN format, `pcb import` accepts no SES file, and
no help text of any subcommand mentions Specctra, DSN or a session file. Autorouting with Freerouting therefore needs
one of:

- `pcbnew.ExportSpecctraDSN` and `pcbnew.ImportSpecctraSES` (KiCad 10 and earlier, SWIG);
- the PCB editor's File menu (Export, Specctra DSN; Import, Specctra Session), by hand;
- an own DSN writer and SES reader working on the board file.

Whether the IPC API offers DSN export or SES import is not verified.

## File format versions

Read from files KiCad 10.0.8 wrote (template projects resaved with `kicad-cli sch upgrade --force` and `pcb upgrade
--force`, a symbol library with `sym upgrade --force`, a footprint with `fp upgrade --force`):

| File         | First lines written by KiCad 10.0.8                                                                 |
|--------------|-----------------------------------------------------------------------------------------------------|
| `.kicad_sch` | `(kicad_sch (version 20260306) (generator "eeschema") (generator_version "10.0")`                   |
| `.kicad_pcb` | `(kicad_pcb (version 20260206) (generator "pcbnew") (generator_version "10.0")`                     |
| `.kicad_sym` | `(kicad_symbol_lib (version 20251024) (generator "kicad_symbol_editor") (generator_version "10.0")` |
| `.kicad_mod` | `(footprint "NAME" (version 20260206) (generator "pcbnew") (generator_version "10.0")`              |

The project templates KiCad 10.0.8 installs are still in the KiCad 9 formats (`.kicad_sch` 20250114, `.kicad_pcb`
20241229); KiCad 10 reads them and writes the newer version on the next save. `kicad_skill.schematic` writes
schematics as version 20250114, the format KiCad 10 also reads; a save from KiCad 10 writes 20260306.

To find the version of any file, read its first lines: `head -4 file.kicad_sch`.
