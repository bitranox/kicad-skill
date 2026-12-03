# Skill review, 2026-12-04: first SKILL.md

Type: reference and technique skill (a tool's CLI, MCP tools and Python API, plus the routing
workflow). Change: the first SKILL.md; the reference pages already existed.

## Commands executed

- [x] `kicad-skill version --json`: envelope with `kicad_cli` and `version` 10.0.8, exit 0.
- [x] `kicad-skill route setup --json`: built the pinned router, `reused` false; a second run with
      `--set krt.commit=<the default sha>` answered `reused` true.
- [x] On a four-resistor test board in a scratch git repo: `route all` (4 nets, DRC 0/0),
      `board move ... R2 --rotate 90` (answer yes), `route component ... R2 --reroute
      --track-width 0.5` refused `refuse_dirty` before the commit and answered yes after it
      (changed nets A and B at 0.5, 2 unchanged, DRC 0/0).
- [x] Guard: a lock beside the board refuses `board move --force` (`refuse_locked`, exit 1, the
      reason names owner and host); a dirty board is refused (`refuse_dirty`); `--force` writes
      with `allow_with_backup` and a `.bak`.
- [x] Unroutable reroute (`--track-width 4 --clearance 15`): router exit 0, routed 0; the board is
      written (verdict `allow`, the two nets' copper deleted), answer no, unconnected 2.
- [x] Power nets: with net D renamed GND, `route component R1 --reroute --power-net 'GND=0.6'`
      changed only A, the same as without `--power-net`; `route nets GND A --reroute --power-net
      'GND=0.6'` re-routed both (GND at 0.6).
- [x] `schematic check`, `netlist same`, `jlc`, `fab export --positions --no-renders` (with and
      without `--netlist`) on a real two-layer board: envelope shapes and answers as described.
- [x] The Python schematic example runs to `SheetError` listing the unconnected pin; `check_write`
      and `guarded_write` refuse as described; `help(kicad_skill.footprint)` prints the example.
- [x] Front matter parses with a YAML loader: `['description', 'name']`; description 551
      characters; body ASCII only; no line past 100 columns outside tables.

## Probe

- RED (opus and haiku, the CLI's top-level and `route` help only, no skill): both guessed flags
  (`board turn`, `--angle`, `--width`); opus read U3's nets with `import pcbnew`; haiku said the
  MCP server lacks erc, bom, fab and jlc; neither knew `--json`, the exit codes, `schematic
  check`, `--reroute`, that the router's exit 0 is not success, or that `route component` finds
  the nets itself. Both refused to force past a lock on their own.
- GREEN (opus and haiku, full skill text): both wrote `board move U3 --rotate 90 --x 40 --y 30`,
  committed (or asked to commit the user's own edits) before the next write, used `route component
  U3 --reroute --track-width 0.3`, judged by `answer`, `data.drc`, `data.changed_nets`, refused
  `--force` for a lock and asked for confirmation before deleting it, ran the five order checks,
  chose the Python API for the sheet and footprint, and wrote through `guarded_write`.
- RED results missing from GREEN: none of value. RED opus snapshot-copied the board and compared
  footprint positions by hand; GREEN gets the same assurance from `data.changed_nets` and the
  commit before each write.
- Quote-back after the fixes (haiku, opus at medium effort): Q1 power-net command, Q2 component
  scope skips GND, Q4 BOM source, Q5 partial write and the way back all quoted verbatim; Q3
  (`Sheet.write` and an open sheet) quoted the WITHOUT-the-guard line on both tiers.

## Skill gaps reported and decided

- Overview said every write goes through the guard while the Python section said some do not:
  closed, the overview now scopes the guard to the CLI and MCP writes.
- `fab export --netlist` source unclear: closed, the BOM source with and without `--netlist`.
- A moved part's power nets: closed, `route component` leaves them alone (measured) and `route
  nets ... --power-net` re-routes them.
- `--about` default unstated: closed (`centre`).
- `route nets` example without the `kicad-skill` prefix: closed.
- Signal-net width under `route nets` without `--track-width`: declined, covered by "Sizes left
  out ... keep the board's Default net class" in the same section.
- Which nets the router classes as power: declined, the router decides it; only GND was measured,
  so the text names GND as the example and says how to include a power net.
- `git commit -m` in the example instead of `-F`: declined, a probe's own environment rule
  (ledger entry `example-commit-message-flag`).
- Whether warnings block an order, `fab export` with no schematic, `.bak` naming: declined, the
  first is the person's call (`--fail-on warning` is named), the other two are in `--help` and in
  every write's report.

Tiers: opus and haiku, RED 2 cells, GREEN 2 cells, quote-back 2 cells.

Decisions: d-20261203-527ac5d5, d-20261203-fdc9c321, d-20261203-0880f108, d-20261203-a9527175, d-20261203-bf6043ff, d-20261203-5018f39f, d-20261203-98996af3
