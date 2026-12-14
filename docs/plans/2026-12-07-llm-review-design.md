# LLM review of placement and schematics: design

Backlog item [26]: the LLM reviews, alters and corrects placement and schematics. This document is the design of
what is built; the user approved its sections on 2026-12-07. The decisions it rests on are logged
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
- `report.json`: the sha256 of every input file, the key before and after, the agent's calls, cost and turns; for a
  board also the cumulative key call by call (moves interact, so a per-call key would depend on order), while a
  schematic list is judged whole (a key per entry would cost a generator run each);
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

**Change pass at write time.** When `Schematic.write` writes a design, it first applies a change list to the
finished sheets. Layout cannot take the changes earlier: it draws a part's wires in the same call that places it
(`domain/schematic/placement.py`, e.g. `power_pin`), wires are bare coordinate segments (`domain/schematic/sheet.py`
`Sheet.wire`), generators draw wires by hand, and a Layout never learns the design's root path. The list is read
from `sheet-changes.json` beside the root at every write, so every generator run applies it; the pass works on a
copy of the design (`domain/schematic/changes.py` `apply_changes`), so the caller's design is never changed and a
second write applies the list once again, not twice. `Sheet.write` (a single sheet) reads no list, and refuses
(`SheetWriteInReviewError`) while either variable below is set: it would write the real sheet where the judge never
looks (failure-modes F2), so a generator under review must write a design with `Schematic.write`.

**Entries.** Each names its sheet by the sheet's file name (the root's own file for the root sheet; names and files
are unique in a design, titles need not be) and the place `from` where the thing it changes sits when its entry
comes. Entries are relative to the generator's own output: `from` is where the generator draws the symbol's
origin, the label or the block's centre, unless an earlier entry of the list moved it.

- move a symbol: sheet, reference, unit, from, dx, dy. The wire ends on its pins go along; a wire left diagonal
  gets one corner, the one keeping its direction tried first, at most 16 combinations an entry. Its pins' labels,
  power symbols and flags go along.
- move a label (or hierarchical label, or power symbol): sheet, net, from, dx, dy. One at a wire end takes that
  end along; one on a wire's middle has no stub end and may only slide along its own wire.
- turn a symbol: sheet, reference, unit, from, angle (90, 180, 270). A turn is never dragged: the part's wires are
  deleted to their far points, the symbol is turned about its origin, and each pin is routed back on the grid
  (`domain/schematic/reroute.py`, shortest job first, a failed one moved to the front, at most 64 attempts). It is
  accepted only when the connections are unchanged, it adds no lint error, no crossing and no 1.27 mm parallel run, and
  the wire it draws is shorter than 1.5 times the wire it deleted or else the lint gets strictly lower (`lint_lower`:
  errors, then warnings, then crossings, the order the user ranked them in): a longer route is kept only when it makes
  the sheet cleaner. A part with more than 6 wired pins is not turned. All turns of one list take their route searches
  from one budget of `LIST_SEARCH_STEPS` (10,000,000 steps, about 53 s of searching at the measured 5.3 microseconds a
  step at most), so a list stays well under the judge's 300 s generator timeout; a turn that needs a step more is
  refused (`route-budget-spent`). Otherwise the part stays unturned and the reason is reported (`turn-too-long`: `it
  draws 33.02 mm of wire for 17.78 mm deleted, 1.86 times as long; past 1.5 times a turn must lower the lint (errors,
  warnings, crossings), which went from (0, 0, 0) to (0, 1, 0)`).
- move or turn a block: sheet, a netlist block's name (the part's sheet path normalised as the board side does) or
  a list of parts, from, dx, dy, angle. The members turn about the centre of the box around their symbol bodies,
  snapped to the grid so the turned pins stay on it, then shift. Wires that join only members, the tags on them,
  and a frame holding every member and no other unit move rigidly; a wire to a non-member is dragged at its member
  end for a move and ripped up and routed again for a turn, by the turn's acceptance, the pin cap counted over the
  members' pins on such wires (`domain/schematic/blocks.py`).

Every entry is checked against the drawing before it: a symbol's body landing on another's, a symbol leaving the
frame it sat in (one outside every frame: the page's drawing area), two wires on one stretch, a wire end on another
wire's middle, a diagonal wire and a new `problems()` line are refused, whatever ERC and lint say; the refused
entry is reverted and the later entries still run. An entry whose sheet, part, label or block is not where it says
is stale: skipped with a warning.

**Real write and judge's write.** For a review's judge, `KICAD_SKILL_SHEET_CHANGES` names a candidate list and
`KICAD_SKILL_DESIGN_OUT` a temp output folder (the root's project copied there, so ERC reads the user's settings),
so a review never writes the real sheets. There a refused entry is listed and the rest written. At a real write
(neither variable set) a refused entry stops the write with `ChangeListError`, naming the entry and how to remove it
from the list, and no sheet is written.

**Receipt.** Every write that reads a change list, and every judge's write, writes `drag-receipt.json` beside its
output: `protocol` 1, the kicad_skill version, the entries applied, stale and refused with each reason, and the design's
lint key (errors, warnings, crossings) before and after the list, computed inside the generator's process: kicad_skill
reads no `.kicad_sch`, so the judge could not lint the written files itself. A missing receipt or another protocol is
refused: a generator whose kicad_skill does not know the change list (an older install) writes no receipt where the
judge looks. Such a generator writes the real sheets instead, so the judge also hashes every file a design write touches
beside the real root (`*.kicad_sch`, the project, `sheet-changes.json`, `drag-receipt.json`) before and after each run
and refuses any change. KiCad's own side files are no design sheets and are left out, here and in the review's and
apply-review's inputs alike (one predicate, `write_guard.is_design_sheet`; failure-modes F3): its autosave copy
`_autosave-<sheet>` beside an open sheet (the prefix read from KiCad 10.0.8's binaries), while its locks
(`~<file>.lck`) and its backup and history folders (`<project>-backups/`, `.history/`) are no `.kicad_sch` file. The receipt detects the generator that ignores the folder, the hashes the damage it did: one
that writes sheets identical to the real ones changes no hash and is refused by its missing receipt. A receipt that does
not read names both kicad_skill versions when they differ, the writer's from the receipt and the judge's own, so a
version skew is named rather than guessed.

**Judge.** `schematic judge-changes --changes FILE`, run in the review's workspace, judges a candidate list merged
with the approved list against the drawing as approved: the merge apply-review makes (D2, "The judged list's order
wins": the approved entries the candidate holds no entry for first, then the candidate), so an approved entry the
agent left out is judged with its list rather than dropped, and the proposal of that list applies as judged
(failure-modes F5: before, apply-review put the entry back, judged a list nobody had judged, and often answered
`not-better`). The journal's `changes` is the merged list, `restored` the approved entries it kept; a candidate with
two entries for one thing is refused. The generator setup (its argv, the folder it runs from, the real root, the board's
netlist, the approved list, a timeout) is read from `schematic-setup.json`, staged by the review outside `proposals/`,
so the agent's Bash rule names only the list. The generator runs with the list into a fresh temp folder; the key, lowest
best: entries refused or stale (plus one when the netlist kicad-cli exports from the result joins other pins than the
board's: an oracle independent of kicad_skill's own connection model), ERC errors, lint errors, lint warnings,
crossings. A strictly better list whose sheets join the netlist's pins is kept under `proposals/`, the best key held in
`judge-best.json` outside it; without one, the first call judges the approved list itself. The agent may run calls in
parallel, so a call reads the best key again once its list is judged and stores a kept list under a lock beside
`judge-best.json` (held only for that, never while a generator runs): a worse list judged last never replaces a better
one kept meanwhile, and `judge-best.json` always names the list `best-changes.json` holds. A workspace at or under the
`proposals/` folder beside a `schematic-setup.json` is refused (`ProposalsWorkspaceError`): there the agent could write
a setup of its own and have it judged. Before and after are produced the same way, with no library tables beside them:
the netlist reads the symbols embedded in the sheets, and kicad-cli's ERC without the tables reported warnings only,
while the key counts errors.

**Generator.** `schematic review ROOT GENERATOR...`: the command as trailing arguments, split by the calling shell (a
command string would need splitting by kicad-skill, which has no correct splitter for Windows paths). It runs from the
folder the review started in; its words follow the rule the generator file's do (below), one word type for the CLI,
the file and the judge's setup. The MCP tool takes no generator: an MCP client is a model, and a program it names would
run with the user's rights, so the tool runs only the one the project committed in `schematic-generator.json` beside the
root, `{"argv": [...], "workdir": "."}` (`argv` at most 64 words of 1 to 4096 characters with no control character,
`workdir` read against the file's folder, the file at most 64 KiB), and refuses a root without it
(`GeneratorFileMissingError`, naming the path and the format); its annotations say it runs a project program
(destructive, open world). Either way the program is made absolute up front and fixed when the run is staged; the agent
cannot change it. A bare name is looked up on `PATH` with kicad-skill's own scripts folder taken off (the `bin`, on
Windows `Scripts`, below `sys.prefix` when kicad-skill runs from a venv, as `uv run` and `uvx` do), and every generator
run inherits that `PATH` (user decision 2026-12-13 on failure-modes F4, "Skip kicad-skill's own env"): `uv run` and
`uvx` put that folder first, where `python` names kicad-skill's interpreter, so the CLI and the MCP server, each started
with its own `PATH`, would otherwise make one name two programs. A name found only there is refused
(`GeneratorMissingError`, saying it was skipped). It runs as a subprocess in its own process group, killed as a tree on
timeout, with an explicit encoding, its output read from a temp file.

**Review.** The review judges the approved drawing once (the before key; a generator that ignores the folder is refused
here, before the agent starts, and so is an approved drawing joining other pins than the netlist, `NetlistDiffersError`:
every list would be judged against that netlist, so none could be kept), stages its judged sheets read-only with a PDF
for the agent, and re-judges the kept list with the lowest key holding one entry per key itself (not the one
journaled last: overlapping judge calls journal in another order than they kept in). The proposal's `report.json` stores
the whole generator setup, so apply-review can judge again; apply-review never runs the command it stores, only the one
its caller names, which must equal it (below). Both reviews read their judge's journal as a stream
(`judge_journal`), holding only the calls they keep, so a run's length does not decide the memory it takes.

**Apply.** `schematic apply-review PROPOSAL GENERATOR...` runs only the generator its caller names, never the command a
proposal folder stores (user decision 2026-12-13, "Same as review, must match"): the CLI takes it as trailing words, as
`schematic review` does, the MCP tool reads `schematic-generator.json` beside the root and refuses without it. The
command named is normalised as the review normalises it (the program made absolute: a path against the folder it runs
in, a bare name on `PATH` without kicad-skill's own scripts folder) and must equal the stored `argv` word for word, run in the stored folder; the other words
compare as written, a relative path among them read against that folder. Otherwise `GeneratorDiffersError` names both
and nothing runs. It merges the proposal's entries into the `sheet-changes.json` beside the root
by key: a move and a turn of one unit (sheet, reference, unit) are two keys, a label is keyed by sheet, net and `from`
on the grid, a block by sheet and its name or its sorted parts. The approved entries whose key the proposal lacks
come first, in their order, then the proposal's list in its own order, each entry replacing the approved one of its
key (a turn listed after a move of its unit names where that move put it, so the judged order must hold); a list
holding every approved key merges to itself. A list with two entries of one key is refused, so a part is never moved
twice by stacking. An untouched
proposal whose merge changes nothing writes the stored judged sheets once the generator, run again with that list,
writes the same files byte for byte (`reproduced`); when it does not (a module it imports was edited), or when the
stored key's only refusals are stale entries, the list is judged again. When the judge's run of that same list
writes other files than the check's run did, the generator draws other bytes for the same inputs and no judged
drawing of it could ever be written, so the answer is `not-reproducible`, naming the files, and nothing is written
or stored (failure-modes F1: before, every call judged again and `--accept` never wrote). A generator must draw the
same files for the same inputs. Otherwise the merged list is judged again
(generator, netlist, ERC, receipt, no LLM), the entries the generator finds stale (it puts the part elsewhere now)
dropped and the rest judged once more, and written only by a second call with `--accept`. The list goes through the
write guard like a design file.

### Gap round after the measured run

The measured review on pwm's SMD schematic (below) found its key at zero while the agent named two defects the key
does not count: U3's reference and value far from its body, and a `PWR_FLAG` sitting on a line's bend. The user's
decisions (2026-12-13): "Close the gap first, then release"; for the text, "Fix drawer + lint + entry
(Recommended)"; for the flag, option 2 and "there is no connection dot. there should be a short wire up, and a
connection dot". This round makes the drawer draw both right, makes the lint count both, and gives the change list
an entry for each, so a review has a key that sees them and an entry that can fix what the generator leaves.

**Corner text beside the body.** `place(..., fields="corner")` takes its spots from the part's BODY (its graphics, pins
left out), not from the box around body and pins: the reference above the top-right corner and the value below the
bottom-right one; where a pin line runs through the text there, the left corners; past the pins' ends only where
pins block both corners. Every spot keeps clear of the pins and of everything placed before, as before. A part with
pins on all four sides (pwm's U3) printed its texts 8.72 and 8.82 mm off its body; they now stand 0.76 and 0.95 mm
off it.

**A flag on a wire of its own.** `Sheet.power_flag(at, rotation=0, stub=FLAG_STUB)` draws a wire from `at` toward the
flag's graphic, `FLAG_STUB` (2.54 mm) long, puts the flag at its free end and returns that point; the sheet's
junction dot marks where the wire meets the line, so a flag never sits on a bend, a pin end or a junction (the rule
the drawer already enforced for power symbols, which it refuses on their own wire's end). `stub=0` keeps the old
placement on `at` itself. `Layout` puts a line's flags one `gap` off the line the same way and claims the wire, the
flag's outline and its text; `Line.flags` still names where each flag's wire leaves the line. The rules page's rule
19 says a flag leads out on its own wire with a dot, never "may mark a junction". A wire that would run into a
part's body, over a pin's line or along the line at `at` is refused when drawn, the message naming the first
rotation that clears it (the opposite one first); a flag whose wire meets nothing is named in `problems()` by the
flag. The change list takes a flag on a wire of its own along with the point its wire leaves: a move, label move or
block move drags the wire as one piece, a turn or block turn draws it again off the turned pin, turned with it,
where nothing else meets the flag's point. The real write runs the same pass.

**Two lint warnings.** `field-distance`: a reference or value more than `FIELD_DISTANCE` (5.08 mm) from its own body,
or nearer another part's body than its own (another unit of the same part does not count). `power-near-body`: a power
symbol's or flag's graphic closer than `POWER_CLEARANCE` (2.54 mm, `Layout`'s default gap) to a part's body; one on
a pin of that part is not counted against it, since `label-needs-wire` reports it already (one defect, one finding).
`label-needs-wire` now covers a flag on a pin end, a bend or a tee, as it covered labels. The new warnings change
the lint counts the change pass judges a long turn or reroute by, so an approved one can be kept or refused
differently at its next write; the changelog says so. Measured on pwm (SMD 44
parts, 88 shown texts; THT 49 parts, 98 texts; three flags each; 30 and 36 power symbols):

| Measure (pwm SMD / THT)         | Before this round                                   | After                   |
|---------------------------------|-----------------------------------------------------|-------------------------|
| Text from its own body, largest | 8.82 mm (U3 value), 8.72 (U3 ref), then 3.49 / 3.49 | 3.49 / 3.49             |
| Text nearer another part's body | 1 / 0 (U3 value: D8 at 4.5 mm, own body 8.82)       | 0 / 0                   |
| Flag graphic to nearest body    | 5.33 mm (NT1), 7.24 (D1), 29.03 (J1), both variants | 5.91, 8.18, 33.95       |
| Flag joined at                  | a 3-arm tee (VIN), two 2-arm bends (GNDD, GNDA)     | its own wire's free end |
| Power symbol to nearest body    | 6.35 mm least, every one on its own wire            | unchanged               |
| `field-distance` findings       | 2 / 0                                               | 0 / 0                   |
| `label-needs-wire` (flags)      | 3 / 3                                               | 0 / 0                   |
| `power-near-body` findings      | 0 / 0                                               | 0 / 0                   |

`FIELD_DISTANCE` sits between the farthest text a reader calls fine (3.49 mm) and the nearest one the user called wrong
(8.72 mm); `POWER_CLEARANCE` is the gap `Layout` already keeps around every part, below the nearest flag (5.33 mm) and
power symbol (6.35 mm) pwm draws. On pwm the flags' defect is caught by the "joined directly" half; the clearance half
fires on nothing there, and is pinned by tests on hand-drawn sheets. Cost: both rules compare each text or symbol with
every part on its sheet, quadratic in the parts of one sheet and holding only the findings: 0.33 ms for all of pwm SMD's
sheets, 53 ms for 400 parts on one synthetic sheet.

**Two entry kinds.** A text move `{"kind": "field", "sheet", "ref", "unit", "field": "reference" | "value", "from",
"dx", "dy"}` shifts one text and nothing else; `from` is the symbol's origin, so an entry whose symbol the generator
puts elsewhere is stale, as a move's is; the shift stays with the unit, so a later move or turn of the symbol carries
it along, and two moves of one text add up. It is refused as `field-overlap` when the text then lies over other text,
a body (its own part's included), a power symbol, a label or a wire (the obstacles `text-overlap` checks, through the
shared `text_clash`, which now counts a part's own body for its texts), and as `field-far` when it then stands as
`field-distance` reports, and as `field-over-pin` when it then lies over any part's pin line, which Layout never
does and the drawer avoids for a corner text wherever a corner is clear. The entry and the lint's views name a text by `FieldName`, never by its place in a pair. A flag move
`{"kind": "flag", "sheet", "from", "dx", "dy"}` names the flag by where it stands (a flag names no net): the point
where its own wire leaves its line slides by `dx`, `dy` and must stay on a wire through the old point
(`off-line-flag` otherwise); the wire is drawn again from there toward the graphic, as long as before, the flag at its
end. A wire is the flag's own only when nothing else meets the flag's point, so a flag drawn on its line itself
(`stub=0`), on a wire end or a bend, gets a wire of its own, `FLAG_STUB` long, even with `dx` and `dy` 0. It is refused as `flag-near-body` when the graphic then stands closer than
`POWER_CLEARANCE` to a body, and by the move checks (`wire-on-wire` allows the one tee the entry means to start).
Keys for apply-review's merge: a text by sheet, reference, unit and field; a flag by sheet and point. The receipt,
the stale warning, the review's brief, the CLI and MCP texts and the rules page name both kinds.

**What stays out.** Moving a text off the 1.27 mm grid, or any field but the reference and value; turning a text; a
flag move that changes its rotation or its wire's length; a power symbol entry (power symbols already stand on their
own wire, and a move of the part they hang on takes them along); a lint rule for a text over a pin line (Layout
never draws one, the drawer keeps a corner text off them, and the entry refuses one; a fixed-side text over the pin
of a part placed by hand without Layout goes unreported); a lint finding for a flag's wire crossing another wire (`crossing`
counts it already). A generator calling `power_flag` unchanged draws the wire from this version on; the changelog says so.

## 4. Memory, errors, testing

**Memory.** One board or one design per run, bounded by the existing file guards. A change list is capped by a byte
limit on its file and by an entry count, as the moves file is. The journal grows by one line per agent command and is
read as a stream, holding only the kept calls; the report by the agent's calls (bounded by its turns). Nothing is held
per item beyond the current design, before and after.

**Errors.**

- A missing `claude`, `kicad-cli` or generator command is refused before anything long runs.
- A run that reaches its cost cap or the one-hour timeout returns what it reached; the proposal is written from
  the last judged list.
- A failing generator is a typed error with the end of its stderr and the receipt's problem.
- `apply-review` refuses a changed input or a hard failure and never writes half; the schematic one drops a stale
  entry and judges the rest again before anything is written.

**Tests.**

- Stand-in agents and a stand-in generator (no API cost, in every gate).
- Change-pass unit tests: a moved symbol keeps its wires orthogonal and connected; each refusal fires on a fixture
  built for it; a label on a wire's middle slides along it; a turn routes clean or is refused by reason; a block
  carries its own wires.
- The unrouted placement key on Linux, Windows and macOS.
- KiCad-marked tests on small fixtures; mutation arms on every judge and refusal.
- One real run each on pwm (SMD placement, one sheet), cost and result recorded, as for the repair step.

**Order of building.** The shared runner and the `[llm]` rename first; then placement (smaller, its tools mostly
exist); then the drag pass and the schematic side.

## Measured: the placement review on pwm's SMD board

One run, 2026-12-10, kicad-skill at 0b8d0c5, on a copy of pwm's SMD board with its tracks removed (the board
`board place-auto` starts from), the netlist and roles file pwm's earlier runs used, the connectors, the pot and the
mounting holes fixed. One seed, one review: a single observation, not a distribution.

| Step                                  | Result                                                                                       |
|---------------------------------------|----------------------------------------------------------------------------------------------|
| `place-auto --place-only --seeds 8`   | 17 s; legal; key 0 refused, 0 lint errors, 5 warnings, 20 crossings, 375.1 mm airwire        |
| `review-placement` (cap 10 USD, 1 h)  | 180 s, 47 turns, 0.995 USD, ended normally (`success`); 2 calls kept; `stale_outlines`: GNDA |
| Key before and after the review       | 0/0/7/20/375.13 to 0/0/5/20/365.73 (two warnings and 9.4 mm of airwire fewer)                |
| `apply-review` (list untrimmed)       | written                                                                                      |
| `route all`, reviewed board           | 1 unconnected, 0 DRC errors, 459.1 mm of track, 54 vias                                      |
| `route all`, the same seed unreviewed | 1 unconnected, 0 DRC errors, 465.9 mm of track, 54 vias                                      |

Both routes used `route all`'s defaults (no power-net widths) and were kept with `--keep-partial`, since neither
joined its last link. The review shortened the routed copper by 6.8 mm (1.5 percent) and changed nothing else this
run measures; risk 2 of the plan's HIGH (a better unrouted key that routes worse) did not show here. The review's
"before" key counts 7 warnings where `place-auto` reported 5 for the same board. The cause: `place-auto --place-only`
keyed its seeds with the roles of the board and the roles file only, without the netlist, so the `group-intrusion` and
`group-spread` warnings of the netlist's blocks were missing from its key, while the review judged with the netlist
(found by the final review's code reading; the two counts were not measured again). `place-auto` has keyed its seeds
with the netlist since, as `board judge-moves --netlist` does.

## Measured: the schematic review on pwm's SMD schematic

One run, 2026-12-13 14:43:37, kicad-skill at d02d805 (`kicad-skill version 0.5.0`), Claude Code 2.1.346, model opus, on a copy of pwm at
08df59e (its committed state, no `sheet-changes.json`), generator `<pwm .venv>/bin/python attiny/schematic.py smd` with this
checkout's `kicad_skill` first on `PYTHONPATH`. One review: a single observation, not a distribution.

| Step                                 | Result                                                                            |
|--------------------------------------|-----------------------------------------------------------------------------------|
| Key of the approved drawing (before) | 0 refused, 0 ERC errors, 0 lint errors, 0 warnings, 0 crossings; netlist the same |
| `schematic review` (cap 10 USD, 1 h) | 39.8 s, 10 turns, 0.472 USD, ended normally (`success`)                           |
| Judge calls                          | 1 (the empty list, to read the score), 0 errored, 0 kept                          |
| Proposal                             | none: nothing kept, so `apply-review` and `--accept` had nothing to write         |

The agent read the score, saw every count of the key at zero, and stopped: a key at its floor cannot get strictly
lower, so no change list can be kept. It named two points in `drawing.pdf` the key does not count: U3's reference and
value printed well away from the symbol on the output buffer sheet (rule 28), and the GNDA `PWR_FLAG` sitting on NT1's
wire on the MCU sheet; it judged both to need the generator, not a change list. Not measured by this run: what a
review changes on a drawing the key has room on.

Two checks without the agent, same build: the THT variant draws with the same all-zero key (0 lint errors, 0 warnings,
0 crossings, from its `drag-receipt.json` drawn with an empty list), and seven older pwm generators (ecb8244 to
064899e, before the user's last review rounds) no longer draw at all: the drawer refuses each with a typed error (an
overlapping label, a power symbol on its own wire end, frames past the sheet border). So no pwm drawing this build can
draw leaves the key any room. Why (inferred, not measured): the drawer refuses at draw time much of what the lint
counts, and the user's review rounds removed the rest.

### Second run: a pwm copy with the GNDA flag drawn the old way (M3b Task 31)

One run, 2026-12-14 11:01:32, kicad-skill at b30b62b (`kicad-skill version 0.5.0`), Claude Code 2.1.346, model opus,
on a copy of pwm at 08df59e with one line changed in the copy only: in `attiny/schematic_blocks.py`, `_draw_net_tie`,
`sheet.power_flag(corner)` became `sheet.power_flag(corner, stub=0)`, so the GNDA flag sits on its corner with no wire
of its own, as before M3b. Same generator and `PYTHONPATH` as the first run. One review: a single observation.

| Step                                    | Result                                                                                |
|-----------------------------------------|---------------------------------------------------------------------------------------|
| Lint of the seeded drawing, SMD and THT | exactly 1 each: `label-needs-wire` (warning), power flag at (113.03, 107.95) on MCU    |
| Key before                              | 0 refused, 0 ERC errors, 0 lint errors, 1 warning, 0 crossings                         |
| `schematic review` (cap 10 USD, 1 h)    | 365.1 s, 35 turns, 2.002 USD, ended normally (`success`)                               |
| Judge calls                             | 5, 0 errored, 1 kept                                                                  |
| Kept list                               | 1 entry, kind `flag`: `mcu.kicad_sch` from (113.03, 107.95), dx 0, dy 0               |
| Key after                               | 0 refused, 0 ERC errors, 0 lint errors, 0 warnings, 0 crossings                        |
| `apply-review`                          | written, reproduced; no `--accept` needed; 0 stale, 0 refused                          |
| Generator by hand                       | receipt: 1 applied, 0 stale, 0 refused, lint 0/1/0 before, 0/0/0 after                 |
| `schematic check`                       | ERC failing 0, netlist the same                                                       |

Pre-registered outcome: "A flag entry for the GNDA flag is kept, applied, and the finding is gone from the written
drawing". The agent judged the empty list first, then lists named in its scratch folder as a probe of moves, three
moves of U4's reference text (`u4_ref_down`, `u4_ref_right`, `u4_ref_left`) and `d8_left`; none was kept. Only file
names and commands are recorded for those, not their contents or verdicts. Of its 12 Bash calls, 8 are marked failed
in the run record; `judge-changes` exits 1 for a list it does not keep, so most of them are expected, but the record
does not say which (not measured). Its probe list used moves with a `from` of (0, 0), which reads as a way to learn
part origins from the stale messages; the brief gives the agent no other way to read them (inferred from the
commands, not measured).
