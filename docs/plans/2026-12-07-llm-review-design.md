# LLM review of placement and schematics: design

Backlog item [26]: the LLM reviews, alters and corrects placement and schematics. This document is the design the
user approved section by section on 2026-12-07; nothing of it is built yet. The decisions it rests on are logged
in the gitignored `EXECUTION-USER-REVIEW.md` (D-26-scope, D-26-sch-drag, D-26-place-where, D-26-keep,
D-26-llm-config, D-26-repair-writes, D-26-sections).

It builds on place-auto's opt-in LLM repair step (`src/kicad_skill/adapters/operations/llm_repair.py`, design and
real runs in `docs/research/2026-12-07-llm-repair-step-design.md`).

## 1. Shared architecture

**One runner for all LLM uses.** The repair step's code becomes one shared runner, `review_with_llm`, used by
three commands: the board repair, the placement review and the schematic review. The agent runs as Claude Code
headless in a temp folder holding copies of the inputs, the rules pages and a `proposals/` folder. Its fence:

- Bash only for the reading commands, one judging command per kind, and `--help`;
- writes only under `proposals/`, reads only inside the folder;
- verdicts read from the journal the commands write (`KICAD_SKILL_JOURNAL`), never from the agent's output.

kicad-skill fixes every argument the agent must not choose, such as the schematic generator command and the base
design: the agent's judging command takes only a change list, so its Bash rule cannot run another program. The
agent's own verdicts only guide it; kicad-skill re-judges the agent's final list itself.

**A proposal, never a write.** A review leaves the design untouched and writes a folder beside it,
`<name>.review-<YYYYmmdd-HHMMSS>/`:

- `changes.json`, the change list;
- `report.json`: the sha256 of every input file, the key before and after, cumulative keys entry by entry (moves
  interact, so a per-entry key would depend on order), the agent's calls, cost and turns;
- the judged result files (the board, or the sheets);
- before and after renders (board PNGs, schematic PDF pages).

**Apply.** `board apply-review PROPOSAL` and `schematic apply-review PROPOSAL`:

- refuse when any input file's sha256 differs from the one in `report.json`: the moves are relative, so a design
  that changed since would put parts in unintended places;
- with no entry removed from `changes.json`, write the stored judged result as it is, so what was judged is what
  is written (a routed board is not routed again);
- with entries removed (rejected by the user), apply and judge the rest again and show the new key before
  writing;
- write through the write guard.

**Settings.** One `[llm]` configuration section replaces `[llm_repair]`: `max_usd` (default 10.0) caps each run of
all three uses; shared keys such as the model go there later. Environment: `KICAD_SKILL___LLM__MAX_USD`.

**The repair step keeps writing.** `place-auto --repair-llm` stays as built: opt-in, it writes the agent's better
board (same pad nets) as part of place-auto's own, newly generated result. Only the two reviews propose.

## 2. Placement

**Command.** `board review-placement BOARD [--netlist] [--roles]`, and the MCP tool of the same purpose. It
starts the agent on a copy of a placed board, routed or not, and leaves a proposal folder.

**The agent's judging command.** `board judge-moves COPY --moves FILE` judges a move list on the staged copy and
writes the copy only when the result is better, as `apply-moves` does. The agent never names the real board; the
write check against a board with uncommitted changes applies at apply time, not during the review.

**Unrouted board** (no track and no via). The key is computed in pure Python, without KiCad, from the domain move
code (`domain/pcb/moves.py`), board lint (`domain/pcb/lint.py` `lint_board`) and the airwire module
(`domain/pcb/ratsnest.py`), so it runs on all three CI systems. In order:

1. refused: a part off the board, or a courtyard overlap;
2. placement lint errors, then warnings; the `reference-*` label rules are left out, because labels are placed
   again after a keep and would otherwise count against a move;
3. airwire crossings;
4. airwire length in mm. Ground nets are left out of both, as untangle does.

**Routed board.** The existing apply-moves key (unconnected, DRC errors, narrowed grounds, copper), with the moved
parts routed again.

**place-auto --place-only.** KRT places the seeds and nothing is routed. It writes the seed with the best placement
key and reports every seed's key. Its help warns that the routed judge across all seeds matters: on the pwm SMD
board the routed scores of the seeds ranged from 549 to 1130, so a placement-only pick can choose a seed that
routes worse.

**Flow:** `place-auto --place-only`, then `review-placement` (the user looks at the proposal), then
`apply-review`, then `route all`; or `review-placement` on an already routed board.

## 3. Schematics

**Drag pass at write time.** When `Schematic.write` writes a design, it first applies a change list to the
finished sheets. Layout cannot take the changes earlier: it draws a part's wires in the same call that places it
(`domain/schematic/placement.py`, e.g. `power_pin`), wires are bare coordinate segments (`domain/schematic/sheet.py`
`Sheet.wire`), generators draw wires by hand, and a Layout never learns the design's root path. Entries:

- move a symbol: sheet title, reference, dx, dy;
- turn a symbol: sheet title, reference, angle;
- move a label: sheet title, net, the label's current position, dx, dy.

A moved symbol drags the wire ends that sit on its pins; wires stay orthogonal, a corner is added where a dragged
end leaves its line. A moved label takes its stub end along. The list is read from `sheet-changes.json` beside the
root at every write, so every generator run applies it. For the judge, `KICAD_SKILL_SHEET_CHANGES` names a
candidate list and `KICAD_SKILL_DESIGN_OUT` a temp output folder, so a review never writes the real sheets.

**Receipt.** Every write that reads a change list writes `drag-receipt.json` beside its output: the entries
applied, the entries unmatched, and any problem (overlap, connection changed). A missing receipt counts as refused:
a generator whose kicad_skill does not know the change list (an older install) would otherwise write the real
sheets and score every candidate as unchanged.

**Judge.** Refused when the netlist kicad-cli exports from the result differs from the board's netlist (an oracle
independent of kicad_skill's own connection model), or when the receipt names a problem. Otherwise ranked by ERC
errors, then schematic lint errors, lint warnings and lint crossings. Before and after are both generated the same
way into temp folders, with the library tables beside them.

**Generator.** `schematic review ROOT --generator "<command>"`. The command is fixed when the run is staged; the
agent cannot change it. It runs as a subprocess in its own process group, killed as a tree on timeout, with an
explicit encoding.

**Apply.** `schematic apply-review PROPOSAL` merges the approved entries into `sheet-changes.json`, replacing by
(sheet, reference). Each entry records the position it was judged against; an entry whose part no longer sits
there (the generator was edited since) is reported and not applied.

## 4. Memory, errors, testing

**Memory.** One board or one design per run, bounded by the existing file guards. A change list is capped by a byte
limit on its file and by an entry count, as the moves file is. The journal grows by one line per agent command,
the report by the agent's calls (bounded by its turns). Nothing is held per item beyond the current design, before
and after.

**Errors.**

- A missing `claude`, `kicad-cli` or generator command is refused before anything long runs.
- A run that reaches its cost cap or the one-hour timeout returns what it reached; the proposal is written from
  the last judged list.
- A failing generator is a typed error with the end of its stderr and the receipt's problem.
- `apply-review` refuses a changed input, a stale entry or a hard failure, and never writes half.

**Tests.**

- Stand-in agents and a stand-in generator (no API cost, in every gate).
- Drag unit tests: a moved symbol keeps its wires orthogonal and connected; an overlap is refused; a label moves
  with its stub.
- The unrouted placement key on Linux, Windows and macOS.
- KiCad-marked tests on small fixtures; mutation arms on every judge and refusal.
- One real run each on pwm (SMD placement, one sheet), cost and result recorded, as for the repair step.

**Order of building.** The shared runner and the `[llm]` rename first; then placement (smaller, its tools mostly
exist); then the drag pass and the schematic side.

## Measured: the placement review on pwm's SMD board

One run, 2026-12-10, kicad-skill at 0b8d0c5, on a copy of pwm's SMD board with its tracks removed (the board
`board place-auto` starts from), the netlist and roles file pwm's earlier runs used, the connectors, the pot and the
mounting holes fixed. One seed, one review: a single observation, not a distribution.

| Step                                       | Result                                                               |
| ------------------------------------------ | -------------------------------------------------------------------- |
| `place-auto --place-only --seeds 8`        | 17 s; legal; key 0 refused, 0 lint errors, 5 warnings, 20 crossings, 375.1 mm airwire |
| `review-placement` (cap 10 USD, 1 h)       | 180 s, 47 turns, 0.995 USD, ended normally (`success`); 2 calls kept; `stale_outlines`: GNDA |
| Key before and after the review            | 0/0/7/20/375.13 to 0/0/5/20/365.73 (two warnings and 9.4 mm of airwire fewer) |
| `apply-review` (list untrimmed)            | written                                                              |
| `route all`, reviewed board                | 1 unconnected, 0 DRC errors, 459.1 mm of track, 54 vias              |
| `route all`, the same seed unreviewed      | 1 unconnected, 0 DRC errors, 465.9 mm of track, 54 vias              |

Both routes used `route all`'s defaults (no power-net widths) and were kept with `--keep-partial`, since neither
joined its last link. The review shortened the routed copper by 6.8 mm (1.5 percent) and changed nothing else this
run measures; risk 2 of the plan's HIGH (a better unrouted key that routes worse) did not show here. The review's
"before" key counts 7 warnings where `place-auto` reported 5 for the same board. The cause: `place-auto --place-only`
keyed its seeds with the roles of the board and the roles file only, without the netlist, so the `group-intrusion` and
`group-spread` warnings of the netlist's blocks were missing from its key, while the review judged with the netlist
(found by the final review's code reading; the two counts were not measured again). `place-auto` has keyed its seeds
with the netlist since, as `board judge-moves --netlist` does.
