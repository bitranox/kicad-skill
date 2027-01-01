# Gotchas

Traps met while building boards as code with KiCad, kicad-cli, Freerouting, SKiDL and parts APIs, each measured on
KiCad 10.0.8. One entry each: the trap, the symptom, what to do.

## kicad-cli

### Two crossing courtyard outlines pass DRC and can lose area

A footprint courtyard drawn as two rectangles whose lines cross gets no `malformed_courtyard` from KiCad 10.0.8 (an open
outline or one crossing itself does). KiCad joins the lines in drawing order, which saving a board changes, so part of
the courtyard can drop out and `courtyards_overlap` misses a part standing there. `board problems` names such a part
(`courtyard-drawing`); redraw it as one closed outline. No stock KiCad 10 footprint draws one (15468 checked).

### KiCad closes small gaps between drawn lines, a courtyard's wider than the outline's

KiCad 10.0.8 joins two line ends by their straight-line distance: up to 0.020 mm in a courtyard (0.022 mm is
`malformed_courtyard`) and up to 0.010 mm in `Edge.Cuts` (0.012 mm is `invalid_outline`). It ignores a zero-length
courtyard line, while a zero-length `Edge.Cuts` line makes the outline `invalid_outline`. kicad-skill's board reader
joins lines the same way, so a courtyard KiCad accepts is read as drawn, not replaced by its convex hull.

### Zones of equal priority split their meeting copper by zone id

Two pours of different nets that meet compete for the copper between them. At equal priority the result depends on the zones' ids: measured 2026-12-17 (KiCad 10.0.8) on a two-ground board, four sets of
fresh zone uuids gave three different fills, up to about 4 mm2 moving between the nets, with no DRC message. With one
zone at a higher `(priority N)` all four fills were the same. Give overlapping pours distinct priorities; the traced
ground pours `board place-auto` writes have priority 1, the other ground's pour 0.

### Messages and descriptions follow the locale

- Trap: kicad-cli prints its status lines and writes each violation's `description` in the user's language.
- Symptom: a script that matches English text ("violations found") finds nothing on a machine with another locale.
- Do: branch on exit codes (`--exit-code-violations` gives 5) and on the JSON `type` field, never on message text.

### A custom rules file with a syntax error is ignored without a message

- Trap: `kicad-cli pcb drc` reads `<board>.kicad_dru` beside the board. A rule it cannot parse makes it drop the file,
  print nothing about it, and exit as if the rules were met.
- Symptom: DRC is clean on a board that breaks the custom rules.
- Do: after changing a `.kicad_dru`, append a planted rule that must fire (for example `hole_size (min 20mm)`), run
  DRC, confirm the violation appears in the JSON, then remove the planted rule.

### DRC checks schematic parity only when the schematic sits beside the board

- Trap: `kicad-cli pcb drc` compares the board with `<board>.kicad_sch` from the same folder. A board copied out
  alone (an older revision taken with `git show`, a staged copy) gets no parity check and reports no parity warnings.
- Symptom: the warning count of an old board copied alone looks far lower than the current board's, measured with
  its schematic beside it, though nothing got worse (measured on one board: 60 against 207 warnings, all 158 of the
  difference `schematic_parity`; with its schematic beside it the old board had 218).
- Do: when comparing DRC results across revisions, copy each revision's whole project folder, schematic sheets
  included, and compare the counts per section (`violations`, `unconnected_items`, `schematic_parity`).

### An unknown --theme name gives the built-in colours, whatever the message says

- Trap: `kicad-cli pcb export svg --theme <name>` with a name it does not know prints that it falls back to the PCB
  editor's theme, but on 10.0.8 it plots in KiCad's built-in colours; only leaving `--theme` out uses the editor's.
- Symptom: a test of the theme setting passes with a misspelt name, or passes on a machine whose editor theme is the
  built-in one either way.
- Do: pass `--theme _builtin_default` for colours that are the same everywhere, and prove it with a planted user
  theme (a `KICAD_CONFIG_HOME` folder holding `<major.minor>/pcbnew.json` with `appearance.color_theme` and
  `<major.minor>/colors/<name>.json` with other copper colours), checked against an export without `--theme`.

### A board's SVG page is in board millimetres, and there is no 2D PNG export

- Trap: `kicad-cli pcb render` is the 3D view; a flat picture of a board comes only as SVG (or PDF).
- Do: export with `--mode-single --exclude-drawing-sheet --page-size-mode 0`: the root `viewBox` starts at `0 0` in
  mm, the frame of the board file (y down), so setting it to a window crops exactly that window; rasterise the
  SVG yourself (kicad-skill uses resvg).

### fp export svg does not create its output folder and exits 0

- Trap: `kicad-cli fp export svg --footprint NAME -o DIR LIBDIR` does not create `DIR`.
- Symptom: with `DIR` missing it prints an error and still exits 0; nothing is written.
- Do: create `DIR` first, and afterwards assert that `NAME.svg` exists and is not empty.

### High-quality 3D renders are not bit-reproducible

- Trap: `kicad-cli pcb render --quality high` of an unchanged board differs from the previous render; 4 to 13 % of the
  pixels differed in a plain compare.
- Symptom: every re-export shows the PNG renders as modified.
- Do: compare with a tolerance and a diff image in one command,
  `magick compare -metric AE -fuzz 5% a.png b.png -compose src -highlight-color red -lowlight-color white diff.png`.
  It prints the differing pixels and, in parentheses, their fraction (`121 (6.30208e-05)`: times 100 is the
  percentage). It exits 0 when no pixel differs, 1 when some do and 2 on an error such as a missing file, so treat only
  2 as a failure. On an unchanged board noise alone left up to about 0.02 % in the top and bottom views and up to about
  0.8 % in the iso views: a result under half of that view's figure is noise, and from about half upward the
  percentage cannot tell a small real change from noise, so open `diff.png`, where noise shows as red specks along
  every edge of the board and a real change as red in one place. When it shows edge noise only (a net rename that
  moved nothing gives that), restore the committed renders (`git checkout -- <render paths>`) instead of committing
  new ones; when it shows a change in one place, commit the new renders with the board change. The Gerbers of an
  unchanged board differ only in their date lines; restore those too.

### Schematic SVG shows ghost text when rasterised with ImageMagick

- Trap: `kicad-cli sch export svg` writes every text twice: stroked glyphs, plus an invisible `<text opacity="0">` copy
  that keeps the SVG searchable. ImageMagick ignores the opacity and paints the copy in white beside the real text.
- Symptom: every label in the preview has a faint ghost, which looks like an overlap in the schematic.
- Do: to look at a sheet, export a PDF (`kicad-cli sch export pdf`) and rasterise that (`pdftoppm -png`). The hidden
  `<text>` elements are useful as data: they carry each field's text, rotation and centre.

## Board files: groups, locks and nets

What KiCad does to a board file another program wrote, when it loads and saves it (`kicad-cli pcb upgrade --force`,
`pcb drc --save-board`, or the editor). It exits 0 and prints nothing about any of these.

### A group member that names nothing is dropped

- Trap: a `(group ...)` whose `(members ...)` lists the UUID of an item that is not on the board loses that member
  when KiCad saves; a group with no member left goes too.
- Symptom: a script deleted tracks by UUID, and the group looks whole afterwards although its copper is gone.
- Do: take a deleted item's UUID out of every group in the same write, and check the groups before KiCad saves the
  board. kicad-skill does both and refuses a routed block's group with such a member.

### An item in two groups stays only in the one written later

- Trap: when two groups list one UUID, KiCad keeps it in the group that stands later in the file and takes it out of
  the other.
- Symptom: one group silently lost a part or a track; the same two groups in the other order lose it from the other
  one.
- Do: put an item into one group only, and look through the groups that stand already before you add it to a new one.

### A via's lock sits after its layers, a track's before its layer

- Trap: KiCad writes `(locked yes)` of a via after `(layers ...)`, that of a track or an arc between `(width ...)` and
  `(layer ...)`. It reads the lock in another place too, and writes it back in its own.
- Symptom: a search pattern made from a locked track finds no locked via; a board written with the lock elsewhere
  differs from what KiCad saves.
- Do: read `(locked yes)` as a child of the item, wherever it stands, and write it where KiCad does.

### A ground via under a foreign pad takes that pad's net

- Trap: KiCad gives a via whose copper touches the pad or track of another net that net when it loads the board. No
  short is reported and no DRC error, at most a `via_dangling` warning.
- Symptom: after a part moved onto a ground via, DRC shows no error, but the via belongs to the signal now, the pours
  keep clear of it, and the ground has one via less.
- Do: look for such vias by geometry before the board is written, or compare the net of every via before and after
  KiCad saved it. `board apply-moves` and `board route-blocks` delete the loose ones in the way
  (`data.deleted_ground`); `board apply-moves` refuses a move onto a locked one or a heat part's thermal via.
  `board move` of a part in no routed block leaves them and names them in `skipped`, with the ring of a screw hole that
  stays at the old place; run `board ground-vias` then.

## Schematic generation

### SKiDL keeps an unstable name when two named nets are merged

- Trap: joining two nets that both have explicit names (`sck = Net("SCK"); adc = Net("ADC"); sck += adc`) keeps one
  of the names, and which one survives changes between runs.
- Symptom: every regenerated netlist, and the board built from it, diffs although nothing changed.
- Do: give a pin that serves two roles one net named for both (`Net("ADC_SCK")`) and alias the second variable to it.
  Check by running the design script twice and comparing the two netlists byte for byte.

### schematizer's wired schematic can short nets while reporting 0 errors

- Trap: SKiDL's `generate_schematic()` hands drawing to the `schematizer` package. In its wired mode with
  `auto_stub=True` it stacked parts on top of each other, and the overlapping pins shorted supply nets to ground in the
  drawing; its own output reported 0 errors. Without `auto_stub` it crashed on pin-less parts (mounting holes) and
  failed routing on a 40-part board. Its labels mode is connection-correct but puts a label on every pin, which is not
  readable.
- Symptom: a schematic that looks finished shows connections the board does not have.
- Do: draw readable sheets with `kicad_skill.schematic.Sheet` (placement and wires in code). Whatever drew a
  schematic, export its netlist with `kicad-cli sch export netlist` and compare the joined pin groups with the board
  netlist before publishing it.

## Footprints

### A pad's drill offset is relative; every other position is absolute

- Trap: in a `.kicad_mod`, a pad's `(at x y)` and the `start`, `end`, `center`, `mid` and `xy` points of shapes are
  footprint coordinates, but `(offset dx dy)` inside a pad's `(drill ...)` is the copper's offset from the hole.
- Symptom: code that moves or merges footprint items and shifts the offset too detaches the hole from its copper.
- Do: shift only the absolute position keys; never the drill offset. Test with a footprint that has an offset pad.

### KiCad's stock lay-flat TO-220 has no copper under the tab

- Trap: `Package_TO_SOT_THT:TO-220-3_Horizontal_TabDown` has three lead pads and one unplated 3.5 mm screw hole; there
  is no copper under the tab on either layer.
- Symptom: a regulator laid flat "for cooling" rests on bare FR4 and gets no heat spreading.
- Do: use a heatsink variant: the screw hole as a plated pad on the tab's net, exposed copper under and around the tab,
  and a field of plated thermal vias in that pad.

### The "K" of a stock diode can stand outside its courtyard

Some footprints of KiCad's `Diode_THT` library print a "K" at the cathode outside their own courtyard, those of a DO-41
or DO-35 lying flat among them. Two parts whose courtyards keep clear of each other can then print on each other's pads.
DRC reports `silk_over_copper` or `silk_overlap`, as warnings unless the project rates them as errors. With errors,
`board align-parts` drops each placement that brings a new one, and may write none. Leave more room beside such diodes
(`--row-gap`), take the "K" off or move it in the footprint, or rate the two as warnings.

## pcbnew (KiCad 10 and earlier, pcbnew SWIG)

These apply to scripts that import `pcbnew`, which is removed in KiCad 11 (`kicad-versions-and-backends.md`).

### The pcbnew module binds to the Python it links, not the one importing it

- Trap: on Linux, `_pcbnew.so` carries no ABI tag and links one specific `libpython` (the distribution's). Another
  Python version imports it without complaint and loads a second CPython runtime into the process.
- Symptom: the import works; crashes or corrupted state appear later, far from the cause.
- Do: run `ldd /usr/lib/python3/dist-packages/_pcbnew.so | grep python` and use exactly that interpreter, in a venv
  made with `--system-site-packages` so `pcbnew` stays importable.

### pcbnew.NewBoard, not BOARD(), so kicad-cli DRC sees the rules

- Trap: `pcbnew.BOARD()` followed by `SaveBoard` writes the `.kicad_pcb` but no `.kicad_pro`; design settings such as
  minimum track width live in the `.kicad_pro`, which is where `kicad-cli pcb drc` reads them.
- Symptom: DRC from the command line checks against defaults, not against the rules the script set.
- Do: create the board with `pcbnew.NewBoard(path)`, or load and save a board that already has its project file. Rules
  the board settings cannot express go into `<board>.kicad_dru`.
- Related SWIG traps: `LSET & LSET` raises `TypeError`, and `pcbnew.LSET(pcbnew.F_Cu)` fails with "Wrong number or type
  of arguments". Build sets with `s = pcbnew.LSET(); s.AddLayer(layer)`.

### Footprint library writes need the explicit KiCad plugin, and every save changes UUIDs

- Trap: `pcbnew.FootprintSave(lib, fp)` guesses the I/O plugin from the library folder; on a new, still empty `.pretty`
  the guess finds nothing and the call fails with `AttributeError: 'NoneType' object has no attribute
  'FootprintSave'`. Every save also writes new UUIDs on graphic items and texts.
- Symptom: the first write fails; later, re-running an unchanged generator changes every footprint file.
- Do: use `pcbnew.PCB_IO_MGR.FindPlugin(pcbnew.PCB_IO_MGR.KICAD_SEXP).FootprintSave(...)` (and `FootprintLoad`). Write
  to a temporary library, compare with the existing file with every `(uuid "...")` removed, and copy only on a real
  change.

### KiCad re-nets a floating track that touches another net

- Trap: a track with no pad at either end that overlaps another net's copper is given that net when the board is saved
  and loaded again.
- Symptom: a test fixture of padless tracks reports both tracks on one net and no short; the code under test looks
  broken.
- Do: in fixtures, end every track on a pad of its own net (a one-pad footprint), and make an obstacle a pad, not a
  floating track. On a real board the tracks end on pads; a via can still lie on foreign copper ("A ground via under a
  foreign pad takes that pad's net" above).

### Keep-outs live in board.Zones() and in every footprint's Zones()

- Trap: rule areas (keep-outs) defined inside a footprint are listed by `fp.Zones()` only, not by `board.Zones()`. A
  point test on a via's rim also misses a keep-out smaller than the via.
- Symptom: a script that places vias drops one into a footprint's keep-out; DRC reports `items_not_allowed`.
- Do: collect `[*board.Zones(), *(z for fp in board.GetFootprints() for z in fp.Zones())]` filtered on
  `GetIsRuleArea()`, and test a via as a disc: `zone.Outline().Collide(pcbnew.VECTOR2I(x, y), radius)`. For a band
  between two pads, test the segment between the pad centres with `Outline().Collide(pcbnew.SEG(a, b), 0)`.

## Freerouting

### Freerouting 2.6 thins stalled routes to the fab minimum

- Trap: when the autorouter stalls with connections left, Freerouting 2.6's default fallback list ends in
  `continue-auto-neck`, which narrows traces to the minimum width. Power nets came back at 0.15 mm although their net
  class asked for 1.0 mm.
- Symptom: the board routes completely, and power runs on hair-thin tracks.
- Do: pass the fallback list without any neck strategy:
  `--router.autorouter.fallback_strategies=direct-first,fanout-retry,short-escape,open-escape,no-fanout`. Then a stall
  leaves connections unrouted, which DRC reports. After importing the session, refuse power tracks below a floor. Fix a
  stall by placement, or route power at a width that fits a header pin's escape and widen afterwards. The pass limit is
  spelled `--router.autorouter.max_passes=N`; `-mp` is deprecated. `-h` lists only the classic flags.

## KiCadRoutingTools

### `route.py --keepout` keeps the track's centre line out, not its copper

- Trap: KRT reads closed `gr_poly` / `gr_rect` drawings on the `--keepout-layer` (default `User.2`) as areas to
  avoid, and its search keeps the routed track's centre line out of them. Measured on the pinned build: a 0.3 mm
  track ran exactly on a keep-out's edge, half its copper inside.
- Symptom: a net routed "around" an area still puts copper in it, and DRC says nothing, because the drawing is a
  user graphic, not a rule area.
- Do: draw the area grown by half the widest track plus the clearance, and check the routed copper against the
  area you meant. `board steer-routes` does both (`data.entered`). KRT reads the drawing by its layer name even when
  the board does not declare that User layer; take the drawing off before KiCad loads the board.

## Parts APIs

### jlcsearch: send a User-Agent, give ohms, read the per-row flags

- Trap: the jlcsearch API (`https://jlcsearch.tscircuit.com/...`) answers Python urllib's default User-Agent with HTTP
  403; `resistance=10k` is read as 10 ohm; the `is_basic=true` and `is_preferred=true` filters on category lists are
  ignored for most categories; the search is fuzzy.
- Symptom: every request fails, or returns wrong values, or lists that look filtered but are not.
- Do: send a generic User-Agent (no personal data in it), pass resistance in plain ohms (`resistance=10000`), count the
  per-row `is_basic` and `is_preferred` booleans yourself, and page past 100 rows. No hit is evidence, not proof, that
  a part is absent.
