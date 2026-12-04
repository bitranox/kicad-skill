# kicad-skill design (2026-12-03)

One Claude Code skill, one Python package (`kicad-skill` on PyPI, import `kicad_skill`) and one thin MCP server for
designing KiCad boards as code, safe for KiCad 11 (no `pcbnew` SWIG anywhere).

## Decisions

- D1 Public repo `bitranox/kicad-skill`, PyPI `kicad-skill`; the repo is also its own Claude Code marketplace.
- D2 Two earlier unpublished builders, one for schematics and one for footprints, are merged in as
  `kicad_skill.schematic` and `kicad_skill.footprint`. The schematic builder is the core and is improved here.
- D3 Own thin MCP server inside the package; no third-party MCP dependency. Live editing through the official IPC
  client (`kicad-python`, import `kipy`) is a committed later phase.
- D4 The MCP writes by default, through one write router:
  - target open in KiCad (lock file) -> live path over IPC (later phase); until then the write is refused with the reason;
  - target not open -> direct file write; a file with uncommitted git changes is refused unless `force=true`;
    outside git a `.bak` is written first; every write reports what changed.
  - Regenerating a whole sheet from code is always a file write; incremental edits are what the live path is for.
- D5 One S-expression lexer with two views. The lexer follows KiCad's own `dsnlexer` rules (C escapes `\x` and octal,
  `#` comments only at line start, atoms end only at whitespace, NUL or a parenthesis), taken from kicad-happy.
  - `parse()`: analysis view, every atom a `str`, brace escapes (`{slash}` ...) decoded, the written form kept.
  - `loads()`: editing view, unquoted atoms are `Symbol`, numbers `int`/`float`, quoted atoms `str` with brace
    escapes kept as written so a write reproduces them.
  - One writer, tab-indented as KiCad 10 writes. The builders' `sexpdata` dependency is not carried over.
  - Measured: both readers parse all 18 KiCad files of an existing board project; `loads()` builds the same tree as
    sexpdata on those 18, on 223 installed symbol libraries and on 15468 installed footprints. The writer reproduces
    only the files it wrote itself (4 of 18, modulo indentation), so it is a generator, not a format-preserving
    editor. Editing files KiCad wrote is the live path's job.
- D6 Electrical truth comes from KiCad: `kicad-cli sch export netlist` across the hierarchy is the oracle for every
  connectivity check. kicad-happy's own connectivity engine (1438 lines plus reader/project/model) is not copied for
  v0.1; it is reconsidered for offline analysis later.

## Reuse (attribution in THIRD_PARTY_NOTICES.md)

- kicad-happy (MIT): lexer rules; the design-review contract (run every applicable check, name what was skipped,
  never say "verified" without evidence).
- kicad-claude-skills (Unlicense): readability conventions, restructuring procedure, KiCad 10 format gotchas,
  JLCPCB limits table, `jlcpcb_{2,4}layer.kicad_dru` templates, the JLC BOM/CPL conversion.
- KiCadRoutingTools (MIT), 2AMLogic kicad-tools (MIT), lamaalrajih kicad-mcp (MIT), kipilot-mcp (Apache-2.0):
  later phases, as listed in the plan.
- Not copied: kicad-aisch (no license), KiBot/kicad-mcp-pro/Konnect (AGPL), kiutils (GPL), kicad-skip (LGPL).

## Phases

1. v0.1: package scaffold, merged builders, one lexer, kicad-cli checks, fab export, write router, CLI, MCP, skill.
2. v0.2: schematic builder: hierarchical sheets, KiCad 10 format (20260306), readability lint, wiring recipes.
3. v0.3: live editing over IPC (KiCad 10 PCB editor; KiCad 11 schematic + headless `kicad-cli api-server`);
   placement, pour and stitching move from the first consumer project's board build script onto it.
4. Later: offline analysis, EMC screening, routed-board review, stackup.
