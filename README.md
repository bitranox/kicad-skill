# kicad-skill

[![CI](https://github.com/bitranox/kicad-skill/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/kicad-skill/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/kicad-skill/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/kicad-skill/actions/workflows/codeql.yml)
[![PyPI](https://img.shields.io/pypi/v/kicad-skill.svg)](https://pypi.org/project/kicad-skill/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

kicad-skill lets you design KiCad 10 boards as code: check them, export them for manufacturing,
route them, and change parts of them, without `pcbnew`. That matters because KiCad 11 removes the
`pcbnew` Python module. kicad-skill runs on KiCad's own command-line tool, `kicad-cli`, and on
plain file access.

You can use it in three ways:

- a CLI, `kicad-skill`, for shells and scripts;
- an MCP server (`kicad-skill mcp`) that gives Claude Code or any other MCP client the same
  operations as tools;
- a Claude Code skill, shipped in this repository as a plugin, that tells Claude when and how to
  use the two above.

## What it does

- KiCad runs every check itself: ERC, DRC with schematic parity, and a comparison that tells you
  whether a schematic, a board and a `.net` file connect the same pins (net names are ignored).
- For manufacturing it writes Gerbers for every copper layer, drill files with maps, the zip for
  the board house, the BOM, a schematic PDF, pick-and-place, 3D renders, and JLCPCB's assembly BOM
  and CPL.
- It routes with [KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools): a whole
  board, named nets, or the nets of chosen parts. You can also delete the tracks of chosen
  nets, or re-route them with other rules after you move or turn a part. A run never rips up nets
  outside the request unless you allow it.
- It places a board with KiCadRoutingTools' placer (`board place-auto`), and Claude Code, run
  headless, can review a placement and propose part moves in a folder beside the board
  (`board review-placement`); `board apply-review` writes them once you have looked.
- It puts the parts of a placed board into straight rows, turned alike, and draws the tracks of a two-layer board anew,
  calm and with round bends (`board align-parts`, `board redraw-tracks`).
- For a schematic your own script draws with `kicad_skill`, Claude Code can review how readable it is
  and propose moves and turns of its symbols, labels and blocks, and moves of part texts and power flags
  (`schematic review`), each judged against the board's netlist, ERC and the readability lint. `schematic apply-review` writes them into
  `sheet-changes.json` beside the root, a list the script applies on every run.
- It never writes a file that KiCad has open, nor a board that changed on disk while the command
  ran: that board keeps the change, and you run the command again. A tracked file with uncommitted
  changes is written only with `--force`, and a `.bak` keeps the old content. Each write reports
  what it changed.
- From Python you can draw a readable schematic from a netlist (`kicad_skill.schematic`): one
  sheet, or a root sheet with child sheets, with parts placed by rule instead of by coordinates
  and a readability lint beside the connectivity check. You can also derive footprints from
  KiCad's stock library (`kicad_skill.footprint`), and run the checks and exports above from your
  own build script.

## Install

You need:

- Python 3.10 or newer and [uv](https://docs.astral.sh/uv/). The free-threaded builds (3.14t,
  3.15t) work on Linux but not on Windows: there kicad-skill cannot be installed until pywin32,
  which the `mcp` package requires on Windows, publishes free-threaded wheels.
- KiCad 10 with `kicad-cli` on `PATH`. To use a different `kicad-cli`, set
  `KICAD_CLI=/path/to/kicad-cli`.
- For routing only: git and a Rust toolchain (`cargo`, from [rustup](https://rustup.rs/)).
  `kicad-skill route setup` downloads KiCadRoutingTools at a pinned commit and compiles its Rust
  core once, which takes about a minute. Later runs reuse that build. The source, commit and local
  patches are settings, so you can build your own fork (see [CONFIG.md](CONFIG.md), section
  `[krt]`).

```bash
uv tool install kicad-skill        # or run it without installing: uvx kicad-skill --help
kicad-skill version --json         # which kicad-cli runs, and its KiCad version
```

### Claude Code

The repository is also a Claude Code plugin marketplace. In Claude Code, run:

```text
/plugin marketplace add bitranox/kicad-skill
/plugin install kicad-skill@kicad-skill
```

This installs the skill and registers the MCP server, pinned to the released version
(`uvx kicad-skill==<version> mcp`). If you only want the MCP server:

```bash
claude mcp add kicad-skill -- uvx kicad-skill mcp
```

## CLI quick start

Every command takes `--json` and prints `{ok, command, answer, data, skipped}`. The exit code is
0 for yes (clean, same, written), 1 for no (violations, differences, a refused write) and 2 when
the command could not run. `skipped` lists checks that applied but could not run. A skipped check
is not a pass.

```bash
kicad-skill erc board.kicad_sch --json
kicad-skill drc board.kicad_pcb --json
kicad-skill netlist same board.kicad_sch board.kicad_pcb --json
kicad-skill schematic check board.kicad_sch --json
kicad-skill fab export board.kicad_pcb --positions --json
kicad-skill jlc board.kicad_pcb --json
```

`kicad-skill <command> --help` lists every option.

## Move a part, then re-route only its nets

```bash
kicad-skill route setup                                         # once: build the router
kicad-skill board move board.kicad_pcb R2 --rotate 90 --json   # turn R2 about its courtyard centre
git commit -m "Turn R2" board.kicad_pcb
kicad-skill route component board.kicad_pcb R2 --reroute --track-width 0.5 --json
```

`route component ... --reroute` deletes the copper of R2's nets and routes them again at 0.5 mm.
The router leaves power nets such as GND out of a part's nets; add `--power-net 'GND=0.6'` to
re-route a matching one too, as a whole net. Nothing else changes.

A part of a block that `board route-blocks` routed needs no second command: `board move` routes its block and
the nets that leave it again, and writes the board only when it came out better. `--keep always` writes a place that
is no better, but never one where the part does not fit, or a block that could not be routed again. The part's
capacitors stay where they are; `board apply-moves` takes them along.

On a small test board the result looks like this (shortened):

```json
{
  "ok": true,
  "command": "route reroute",
  "answer": "yes",
  "data": {
    "changed_nets": [{"net": "A", "widths_after": [0.5]}, {"net": "B", "widths_after": [0.5]}],
    "unchanged_nets": 2,
    "drc": {"unconnected": 0, "errors": 0, "warnings": 0, "errors_by_type": {}}
  },
  "skipped": []
}
```

Trust `answer` and `data.drc`, not the router. KiCadRoutingTools exits 0 even when it leaves nets
unrouted, so kicad-skill runs KiCad's DRC on the result and answers `yes` only when nothing is
unconnected and there are no errors. Only such a result is written; otherwise the board stays as
it was and `data.not_written` says why (`--keep-partial` writes it anyway). Commit between steps.
Each write leaves the board with uncommitted changes, and the next write refuses such a board
unless you pass `--force`.

## MCP quick start

`kicad-skill mcp` serves these tools over stdin and stdout: `version`, `erc`, `drc`,
`netlist_same`, `schematic_check`, `netlist_export`, `bom`, `fab_export`, `jlc`, `jobset_run`,
`drc_refill`, `route_setup`, `route`, `route_undo`, `footprint_move`, `net_rename`,
`board_place_auto`, `board_align_parts`, `board_review_placement`, `board_apply_review`, `board_problems`, `board_area`,
`board_area_render`, `board_nearest_fit`, `board_pour_check`, `board_apply_moves`,
`board_draw_routes`, `board_redraw_tracks`, `board_finish_tracks`, `board_round_bends`, `board_ground_vias`, `board_place_texts`,
`board_place_labels`,
`board_steer_routes`, `board_route_blocks`,
`schematic_review` and `schematic_apply_review`. Each
one runs the same operation as its CLI command and returns the same envelope. Writes go through the same guard. The
read-only tools say so in their annotations. `schematic_review` and `schematic_apply_review` take no generator: they
run only the one named by `schematic-generator.json` beside the root sheet (`{"argv": [...], "workdir": "."}`), which
the project commits, and apply-review only when it equals the command the review ran.

## Python API

```python
from pathlib import Path

from kicad_skill.check import drc
from kicad_skill.schematic import Sheet, read_netlist

report = drc(Path("board.kicad_pcb"))
sheet = Sheet(read_netlist(Path("board.net")), project="board", title="Power supply")
```

Each public module (`kicad_skill.schematic`, `kicad_skill.footprint`, `kicad_skill.check`,
`kicad_skill.fab`, `kicad_skill.guard`) opens with a runnable example in its docstring:
`python -c "import kicad_skill.footprint as m; help(m)"`.

## Documentation

- [skills/kicad-skill/SKILL.md](skills/kicad-skill/SKILL.md): the skill, and the shortest
  complete guide to the CLI, the MCP tools and the write rules.
- [skills/kicad-skill/references/](skills/kicad-skill/references/): KiCad versions and
  automation backends, schematic readability, JLCPCB rules, design review, measured gotchas.
- [CONFIG.md](CONFIG.md): configuration layers and settings. [INSTALL.md](INSTALL.md),
  [DEVELOPMENT.md](DEVELOPMENT.md), [CONTRIBUTING.md](CONTRIBUTING.md), [CHANGELOG.md](CHANGELOG.md).

## Licence

MIT, see [LICENSE](LICENSE). Parts are adapted from other open-source projects. Their notices
and licences are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
