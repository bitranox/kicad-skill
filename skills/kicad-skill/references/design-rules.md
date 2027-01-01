# Design rules

The standing rules for every schematic and every board made with this skill. They hold for each new design and for
every variant of it (THT and SMD alike) without being asked for: do not ask whether they apply, follow them. A newer
word of the user, or a rule the project writes down, replaces the rule here that it contradicts and no other. Where a
board cannot meet a rule, say which one and why when you show it.

Read this page before you draw, place, route or print anything, and go through the checklist at its end before you
show a result. The detail is on two pages: rule numbers written `P6` are in [pcb-placement.md](pcb-placement.md),
those written `S5` in [schematic-readability.md](schematic-readability.md), and "step 9" is a step of the placement
workflow in `pcb-placement.md`.

The brackets after a rule say who does or checks it. **By hand** means that no command does it or notices when it is
broken: do it yourself, then measure it from the board file or look at the enlarged picture. A clean DRC, a clean lint
and an answer `yes` say nothing about a rule marked by hand.

## When two rules collide

The higher line wins:

1. Everything connected, 0 DRC errors, the pins joined as in the schematic, no short under a screw head.
2. Heat, decoupling and the ground: capacitors at their pins, cooling copper, a ground pour in one piece.
3. Room to plug in at every connector and switch. (derived)
4. Every name beside its own part. (derived)
5. Parts in line and turned alike. A slightly longer or less direct route is no reason to break a row.
6. No signal via.
7. Even room between tracks, pads and vias.
8. A small, compact board. Room for cooling and between the tracks comes before a smaller outline; a few extra crossings
   do not stop one. No large area stays empty.
9. The fewest crossings, then short tracks (short on the back first, where a track cuts the ground pour).

**Derived**: the user gave both rules, further down this page, but not their place in this list. The place follows from
what they are for: a row nobody can plug into is of no use, and a name beside the wrong part misleads. `board
align-parts` ranks the same way. A word of the user on the order replaces it. Where the name of a pin and a reference
label want the same room, the rule under "Silk print" decides.

## Schematic

- Lead a wire out of every pin first. No label, power symbol, flag or part sits on a pin, a junction or another part's
  pin. (S14, S16, S19; `lint()` in Python)
- Draw each block as a circuit with wires; labels only join blocks and sheets. A part that belongs to a
  microcontroller pin, such as a reset pull-up or a status LED, is wired to that pin. (S16; by hand)
- A name for a line that is drawn between parts sits on that line, without a wire of its own; a name that connects
  nothing is plain text above the line. (S16; `lint()` for the first, by hand for the second)
- Keep the name of a hierarchical label clear of its flag, and lines with stacked labels 5.08 mm apart. (S16; the sheet
  writer sets the gap, `lint()` checks the lines)
- Draw the smallest decoupling capacitor right at the pin it serves and the bulk capacitor further out, on a
  regulator's input and output alike. (S5; `Layout.decouple` draws it, `lint()` checks the order)
- Keep each part's reference and value next to that part. (S28; `lint()`)
- Keep a clear margin between a block's frame and the page border and title block: close the empty gaps inside the
  block first. (S34; `lint()`)
- Use one ground, `GND`, for the whole design, analog parts included. No separate analog ground, no net tie. (S26; by
  hand)
- Draw the analog parts as one block, so the placer keeps them together. (S1, S3; by hand)
- Write the reason for a part choice, such as temperature or lifetime, in the sheet's notes. (S7; by hand)

## Parts and connectors

- Take DIP switches for settings, never jumpers: a jumper gets lost. (by hand)
- Take JST connectors, which are cheap and lock, unless the user names others. Ask for the series when the project
  does not name one. (by hand)
- Take parts from the assembly house's low-cost or preferred range (PCBWay unless the project names another house),
  and ones that several distributors stock. Record manufacturer and part number for each. (by hand; for JLCPCB see
  [fab-jlcpcb.md](fab-jlcpcb.md))
- Where a part's quality does not matter, take the cheap one. Capacitors are the exception: good quality, rated for
  105 C, long life. Prefer ceramic (X7R or X5R) to electrolytic where the capacitance left at the working voltage and
  the regulator's datasheet allow it. At low quantities a few cents never decide against the better part. (by hand)
- Where two sizes or packages of a part shall fit in the same place (a small or a large pot, two transistor
  packages), make one footprint that holds both hole patterns, one courtyard and one print, and show the choice in the
  schematic. (by hand; `kicad_skill.footprint` helps to build it)

## Placement

- Keep each schematic block together, LEDs, switches and filter capacitors included; no part stands alone in a corner.
  (`board place-auto` groups by block; `board problems` reports `group-spread` and `group-intrusion`)
- Keep the analog parts in one group, away from switching and hot parts. (P2, P18, P20; by hand)
- Put all connectors on one side of the board: cables leaving on several sides act as antennas. The analog input and
  the power input stand apart along that side. (P1, P21; by hand; hold each with `--fixed` in `board place-auto`)
- Leave room at every connector and switch to plug in and to reach it with fingers: how much depends on the type, see
  "Room for a plug, by type" below. (`board align-parts`, partly: it keeps the room of that table unless `--plug-room`
  gives one figure for all, and no plug lacks more room in all than it did, though another part may stand near it now.
  Move by hand what it names as short, `data.plug_room` and `data.plug_room_standing`, each with the type and the room
  wanted. On any other board by hand)
- A control worked from outside the case, such as a pot, is no connector: it stands at the edge its panel needs, its
  shaft over the edge. Ask which edge when the project does not say. (P25; by hand)
- Stand equal parts side by side in rows, turned the same way, with one centre line and even gaps, and line up the
  edges of neighbouring rows. Do it even when the routing gets a little worse. (P28; `board align-parts`, partly, see
  below; by hand: `board nearest-fit` finds room, `board apply-moves --keep always` puts parts in line)
- Turn headers and connectors of one kind so that pin 1 is on the same side on all of them. (P28; `board align-parts`,
  partly: `data.after.turned` names the parts turned otherwise than most of their kind. It never turns a connector at
  the edge: that one by hand)
- Spread the parts evenly. No large empty area: spread the parts into it or make the board smaller. (`board
  align-parts`, partly: `data.after.uneven` names the uneven steps of a kind, and `empty` in `data.before` and
  `data.after` is the area of the largest empty rectangle in mm2, without its place; the outline is yours to change. By
  hand: `kicad-skill board area BOARD --x X --y Y --radius R` gives `board_mm2` and `free_mm2`, R up to 50 mm)
- What `kicad-skill board align-parts BOARD --roles roles.toml --netlist BOARD.net` leaves to you, so go through it
  after each run ("Parts into rows" in `pcb-placement.md` has the way). Without the roles it knows no precision part and
  no power entry order, and can put a reference beside a hot part.
    - A small capacitor stays at the pin it serves, in no row (`data.standing_alone`).
    - Locked, hot, edge and back side parts and ICs stay where they are (`data.standing`). So it brings no power part to
      the middle of the board.
    - Labels without a place (`data.after.names_left`), print that now lies on other print (`data.new_silk_overlaps`),
      and a gap in the row of ground vias along the edge (`data.edge_gap`).
    - The printed texts stay where they were (`data.texts_note`): run `board place-texts` again, and look at every text
      the board has of its own, which can stand at the wrong part now.
- Turn and move parts for the fewest crossings, half a turn first, then a quarter; at equal crossings for the shorter
  connections. Repeat until no turn helps, then restore the rows and draw the board together: a few extra crossings are
  worth a smaller outline. (`Placer.untangle` in Python does the half turns, step 6; the rest by hand)
- A power part stands towards the middle of the board, with copper all round it to spread the heat, not at an edge. A
  part screwed to a heatsink or the case at the edge is another case. (P17; by hand)
- A part turns and moves together with its decoupling and bulk capacitors. (`board apply-moves` and `Placer.untangle`
  do it; `board move` moves the one part only)
- Every bulk capacitor stands at the pin it serves, every filter or reference capacitor at its IC pin. (P10 to P15;
  `board problems`: `decoupling-distance` and its neighbours)
- When a ground pad ends up walled in, change the placement first: turn the part (180 degrees, then 90 and 270), route
  its nets again and pour again; then move it to get room. A narrower ground track is the last resort. (step 10;
  `board place-auto` tries its repairs, `--repair-search all` compares them)

## Tracks

`kicad-skill board redraw-tracks BOARD` draws the tracks of a routed two-layer board anew after these rules (step 11;
about 10 minutes). It follows them as far as the parts leave room. **Partly** in the brackets means that places which
break the rule can be left: a detour, a small step or S-bend, a slanted branch, a tight gap. So look at the enlarged
picture afterwards, then move the part in the way or lock the track that is right, and run it again. Lock a net first
whose way is on purpose. "By hand" below is then for the one track the command does not get right, and for a board you
do not redraw.

- Route supply first, wide, to the capacitors; signals next; ground last, through the pour. (`route all`)
- No ground track where the pour already connects. (`route all` adds only the missing ones; `board redraw-tracks`
  takes the loose ones away and draws one only to a pad the pours leave apart)
- Leave a pad straight, horizontal or vertical. Run at 0 and 90 degrees and change direction over a short 45 degree
  piece: no long diagonal, no track at any other angle, no stairs, no detour. (`board redraw-tracks`,
  partly: `data.slanted_pads` names each pad left at an angle, `data.after.longest_45` the longest diagonal; one track
  by hand: `board draw-routes`)
- Branch at 90 degrees, never at 45. (`board redraw-tracks`, partly: `data.slanted_branches` names the others; by hand)
- Make every bend a small arc, no wide bow and no wave. (`board redraw-tracks` rounds its bends, `data.angular` counts
  those no arc fits; on a board you do not redraw, first redraw the router's stairs by hand, since stairs that are
  only rounded become waves, then run `kicad-skill board round-bends BOARD`, step 12; a board with routed blocks gets
  it after the redraw too, which leaves their corners angular)
- One width along a whole net, as wide as there is room for on supply nets, but not at the cost of the ground: making
  a track wider leaves each ground pour whole and at least 95% of its area. Narrow a net only on the piece that does not
  fit otherwise. (`board redraw-tracks`, which widens within that limit: `data.widths` names where a net stayed
  narrower and at what; do not run `board finish-tracks` after it, which can give the runs of a net different widths. On
  a board you do not redraw, `board finish-tracks` gives each run between branches one width; step 11 says how to make
  the runs of a net equal)
- Share free room evenly between tracks, pads and vias, on BOTH sides of the board. The clearance is the least distance,
  not the one to aim at. (`board redraw-tracks`, partly: `data.narrow_gaps` names each gap left under 0.5 mm; by hand:
  measure track to foreign pad on both sides and redraw the tightest; `board finish-tracks` centres a track only where
  no pour fits)
- Where a gap stays tight beside free room, shift a part a little, so that parts and tracks share the room more evenly,
  and draw the tracks anew. (by hand: `board apply-moves --keep always`, then `board redraw-tracks`)
- Do not run a track between the pins of a part when it can go round. Where it must pass, pass square to the row of
  pins, in the middle, never at an angle. Turning the part, or routing that net before the ones in its way, often
  avoids it. (`board redraw-tracks`, partly: it keeps out of tight places where the way round is short; by hand:
  `board draw-routes`, `board steer-routes`)
- No signal via where a way without one exists; use one only instead of an open connection, a long detour or a row out
  of line. Ground, thermal and stitching vias are not meant. Where a track visibly goes a long way round, also draw the
  board with `--via-price 12` and take the nicer one. (`board redraw-tracks`, partly: `data.after.signal_vias` counts
  those left; `--via-price` is 18 unless given, and a higher one allows a longer way round; by hand:
  `data.changed_nets` of a `route` call gives the vias of each net; `board steer-routes` holds a net on one layer;
  `board place-auto` counts signal vias against a seed)
- Keep tracks on the back short, so the ground pour there stays whole. (`board redraw-tracks`, partly:
  `data.after.length_back`, and `pour_areas` in `data.before` and `data.after` says what each ground pour lost;
  `data.shrunk_pours` names one that keeps less than 95 % of its area; by hand; `board pour-check`)
- After parts have moved, route their nets anew, vias included, instead of patching the old tracks.
  (`board apply-moves` does it with the move, and `board move` for a part of a routed block; after `board move` of any
  other part `kicad-skill route component BOARD REF --reroute`. Then `board redraw-tracks` once more)

## Vias, ground and heat

- One common ground, poured on both sides, in one piece. (P6; `board pour-check`)
- Unbroken ground under every signal track: a signal without ground under it acts as an antenna. (by hand)
- Ground vias stand on one calm, regular lattice over the whole board, in a row all along the edge, and near every
  track, long ones above all, so that return currents find a short way. (`board ground-vias`, step 13)
- After `board redraw-tracks` run `board ground-vias` when the board had no such lattice before or a screw hole has no
  ring: the redraw takes the loose ground vias away, lays them again only in a lattice it finds (`data.ground_lattice`
  is its step, `null` when there was none; `skipped` names a ground whose vias mostly did not come back), and never lays
  a ring. (by hand: look for both before you show a picture)
- Round each screw hole stand 12 ground vias in a circle in copper bare of solder mask, wide enough for the screw head,
  on both sides. (`board ground-vias`; `data.rings_left_out` names a hole without one and the reason: move what is in
  the way and run it again)
- Keep that bare ring free of every other net from the placement on. A `solder_mask_bridge` that DRC reports at a
  screw hole is a short under the screw head. (by hand: before routing, a KiCad rule area round each hole that bars
  tracks on both layers and allows the pour; `board ground-vias` leaves a ring out where a track or part is too near)
- Cool more than the datasheet limit asks for: a cooler part lives longer. Give a power part a large copper area on both
  sides and a grid of thermal vias that uses the free space round the part; lay a TO-220 flat on such copper. (P17;
  `route all` with the part under `heat_sources` in the roles file; `board problems`: `thermal-vias`)
- KiCad's stock lay-flat TO-220 has no copper under its tab: use a heatsink variant. (`heatsink_pad` in
  `kicad_skill.footprint`; [gotchas.md](gotchas.md))
- Lay the cooling copper anew after a power part was turned. (`route all`)

## Silk print

Whatever a person reads or operates on the board is labelled with its function, on the board itself.

- Print the signal name at every pin of every connector, the setting at every switch (and at a jumper an old design
  still has) and the function at every pot. (`board place-texts`, step 14; you write the words)
- Print at every LED what it shows, such as power present or fault, beside its reference label. (`board place-texts`)
- Print on the front first; when it has no room, on the copper side beside the same part. What finds no room there
  either, LEDs included, goes into a framed table on the copper side. (`board place-texts`: side `any` or `back`,
  `table`)
- Every reference label stands beside its own part, clear of every text. (P30; `board place-labels`)
- The name of a pin comes before a reference label. When both want the only room, the label goes to another spot, and
  when it has none it is hidden. Hide as few as possible, a connector's, jumper's or switch's last, and tell the user
  which. The text of a part and the table hide no label. (`board place-texts`: `labels_hidden_for_names`)
- No name, text, table or reference label stands under a part: the fitted part hides it. That holds for a connector's
  own pin names too, and for a body that reaches past its courtyard. A name with no room beside its part goes to the
  other side. (`board place-texts` and `board place-labels` keep to it; `board problems`: `text-under-part`,
  `reference-over-courtyard`)
- Print a connector's names on the side away from its plug; the plug and its cable hide the other side.
  (`board place-texts` marks one it could place nowhere else: `at_plug`)

## Gate and pin swaps

- Swap equal gates of a driver or logic chip, or equal microcontroller pins, where that makes the layout better.
  (by hand)
- Before you propose a swap, look at what hangs on the new pin: programming lines, ADC and PWM functions, a switch to
  ground. Leave out a swap whose gain is small. (by hand)
- Every swap goes back into the schematic source and netlist, and a microcontroller's into the firmware's pin map.
  Never leave it on the board alone. (`kicad-skill netlist same SCHEMATIC BOARD` must answer `yes`)
- Variants of a board that share one firmware keep one pin map. (by hand)

## Showing a result

- Look at it enlarged yourself first, both sides, and name what looks wrong (waves, bows, hooks, detours, tracks hard
  against pads, crooked rows, empty areas). 0 DRC errors does not mean that it looks right.
- Show a picture of a board only when the names of signals, switches, jumpers, pots, connectors and LEDs are printed
  on it, and with its ground pours and its edge, lattice and thermal vias. That holds for a placement too: run the
  steps on a copy when the board itself is not that far. When one of them cannot be there yet, the first line under
  the picture says which.
- To show tracks, put before and after side by side on one page and hide the pours, which cover the bends: remove every
  `(filled_polygon ...)` from a COPY of the board, then plot each side as below, for the back with the `B.` layers.
  Say on the page that the pours are hidden.

  ```bash
  kicad-cli pcb export svg -l F.Cu,F.Mask,Edge.Cuts,F.Silkscreen --mode-single --page-size-mode 2 \
    --exclude-drawing-sheet -o front.svg copy.kicad_pcb
  ```

- For schematics, render every page of every variant from the current sheets into one new folder per review round, and
  name only that folder.
- Open the picture or page for the user instead of only naming its path.
- When a change is judged by its look, try it on a copy, show it and repeat until the user likes it, before you build
  it into a script or a tool.

## Room for a plug, by type

What `board align-parts` keeps free beside a connector or switch, in mm from courtyard to courtyard. Each figure is a
reach plus a margin. (derived)

- The reach is how far the plug or its latch stands out past the courtyard. It is sourced where the last column names a
  drawing, a table or a specification. Where it names none, a reach of 0 only says that none is known, and the whole
  room is an estimate.
- The margin is for fingers or a tool. It is an estimate in every row: no maker was found who names the free room beside
  a connector on a board. Give more where a part is plugged often, and `--plug-room N` where one figure for all suits
  the board better.
- Long sides and short ends are those of the courtyard and turn with the part. Where it does not tell them (about as
  long as wide, askew on the board, or two rows of very few pins), the larger figure holds all round.
- Between two connectors the larger of the two rooms that face each other holds.
- A neighbour counts by the outline of its courtyard, so a round capacitor or a slanted corner may stand nearer than the
  box round it would say. A mounting hole counts as round.
- A plug passes over a low part, so beside one 1.5 mm are taken as enough (an estimate too). No board file says how high
  a part is: low is what its footprint's name shows to be flat (chip parts up to 1210, SOD, SOT-23 and packages like
  them); every other part counts as tall. A 1210 capacitor can be higher than 2 mm: look at it. Where the table says no,
  a latch or lever swings beside the connector at a height nobody states, so every neighbour keeps the whole distance.
- A ribbon cable header with latches wants little when its footprint has the latch size in its name: that courtyard
  holds the open latch. Take that footprint.
- The first row that fits holds. A connector of your own library whose name follows KiCad's is told as KiCad's is; any
  other falls into the last row.

| Type                                         | Footprint                                                                                            | Long sides      | Short ends      | Passes over a low part | Where the reach comes from                                                                               |
|----------------------------------------------|------------------------------------------------------------------------------------------------------|-----------------|-----------------|------------------------|----------------------------------------------------------------------------------------------------------|
| Tag-Connect                                  | `Tag-Connect_*`                                                                                      | 2 = 0 + 2       | 2 = 0 + 2       | yes                    | the maker asks for finger room, no figure read                                                           |
| IDC, latches drawn open                      | `IDC-Header_*_Latch6.5mm_*`, `9.5mm`, `12.0mm`                                                       | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | the courtyard holds the open latch                                                                       |
| IDC, latches drawn shut                      | `IDC-Header_*_Latch_*`, `*Ejector*`                                                                  | 1 = 0 + 1       | 12 = 11.5 + 0.5 | no                     | a table of latch lengths: the longest one, opened                                                        |
| IDC box without latches                      | other `IDC-*`, `BoxHeader*`                                                                          | 1.5 = 0 + 1.5   | 1.5 = 0 + 1.5   | yes                    | makers' drawings: the plug stays within the courtyard                                                    |
| JST VH, upright                              | `JST_VH_*_Vertical`                                                                                  | 3 = 1.5 + 1.5   | 1 = 0 + 1       | no                     | computed from the catalogue: the housing at its latch                                                    |
| Molex Micro-Fit, Nano-Fit, upright           | `Molex_Micro-Fit*_Vertical`, `Molex_Nano-Fit*_Vertical`                                              | 3 = 1.4 + 1.6   | 1 = 0 + 1       | no                     | computed from the drawing: housing and latch                                                             |
| Molex Mini-Fit, Mega-Fit, Ultra-Fit, upright | `Molex_Mini-Fit*_Vertical`, `Mega-Fit`, `Ultra-Fit`                                                  | 4 = 2.5 + 1.5   | 1 = 0 + 1       | no                     | housing from the drawing, its latch scaled off it                                                        |
| FFC, FPC                                     | library `Connector_FFC-FPC`                                                                          | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | makers' drawings: the open lever stays within the courtyard                                              |
| wire housing, plugged from the side          | `JST_*_Horizontal`, `Molex_*_Horizontal`, the other wire-to-board libraries                          | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | makers' drawings: the plug lies in front                                                                 |
| wire housing, plugged from above             | other `JST_*` (PH, XH, ZH, GH, SH, EH), `Molex_*` (KK, PicoBlade), the other wire-to-board libraries | 1.5 = 0 + 1.5   | 1.5 = 0 + 1.5   | yes                    | makers' drawings: the plug stays within the courtyard; none read for EH, PicoBlade                       |
| pluggable terminal 5 mm (MSTB), upright      | `PhoenixContact_MSTB*_Vertical`, `GMSTB*`                                                            | 7 = 5.9 + 1.1   | 1 = 0 + 1       | yes                    | computed from the drawings; at which long side is not known                                              |
| pluggable terminal 3.5 mm (MC), upright      | `PhoenixContact_MC*_Vertical`, `Wago_734*_Vertical`                                                  | 4.5 = 3.4 + 1.1 | 1 = 0 + 1       | yes                    | computed from the drawings of MC; carried over to Wago                                                   |
| pluggable terminal, plugged from the side    | `PhoenixContact_MSTB*_Horizontal`, `MC*`, `Wago_734*`                                                | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | makers' drawings: the plug lies in front                                                                 |
| screw or spring terminal                     | `TerminalBlock_*`, library `TerminalBlock*`                                                          | 1.5 = 0 + 1.5   | 1 = 0 + 1       | yes                    | nothing is plugged, the tool comes from above; the names of the pins stand at the sides                  |
| pin header lying down                        | `PinHeader_*_Horizontal`                                                                             | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | the plug lies in front                                                                                   |
| pin header, two rows or more                 | `PinHeader_2x*`                                                                                      | 1.5 = 0 + 1.5   | 2.5 = 1.8 + 0.7 | yes                    | computed from the drawing of a ribbon cable socket on bare pins                                          |
| pin header, one row; jumper                  | other `PinHeader_*`, `Jumper_*`                                                                      | 1.5 = 0 + 1.5   | 1.5 = 0 + 1.5   | yes                    | drawing of a shunt: it covers the header's body; none read for a crimp housing                           |
| pin socket                                   | `PinSocket_*`                                                                                        | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | no drawing found, the whole room is an estimate                                                          |
| USB C, Micro, Mini                           | `USB_C_*`, `USB_Micro*`, `USB_Mini*`, `USB3_Micro*`                                                  | 2.2 = 1 + 1.2   | 2.2 = 1 + 1.2   | yes                    | drawings of the plugs; with the margin it is the distance the USB-C specification sets between two plugs |
| USB A, B                                     | other `USB*`                                                                                         | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | drawing of plug A: within the courtyard; none found for B                                                |
| RJ11, RJ45                                   | `RJ*`                                                                                                | 1.5 = 0 + 1.5   | 1.5 = 0 + 1.5   | yes                    | no drawing found, the whole room is an estimate                                                          |
| barrel jack                                  | `BarrelJack_*`                                                                                       | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | drawing: the plug is narrower than the courtyard                                                         |
| D-Sub, upright                               | `DSUB-*_Vertical*`                                                                                   | 2.5 = 1.4 + 1.1 | 1.5 = 0.5 + 1   | yes                    | computed from the drawings of two hoods                                                                  |
| D-Sub lying down                             | other `DSUB-*`                                                                                       | 1.5 = 0 + 1.5   | 1.5 = 0.5 + 1   | yes                    | computed from the drawings of two hoods                                                                  |
| SMA                                          | `SMA_*`                                                                                              | 6 = 0.3 + 5.7   | 6 = 0.3 + 5.7   | yes                    | drawing of the nut; none found for the spanner                                                           |
| BNC                                          | `BNC_*`                                                                                              | 5 = 0 + 5       | 5 = 0 + 5       | yes                    | no drawing found, the whole room is an estimate                                                          |
| small coaxial (MMCX, U.FL)                   | library `Connector_Coaxial`                                                                          | 1.5 = 0 + 1.5   | 1.5 = 0 + 1.5   | yes                    | no drawing found, the whole room is an estimate                                                          |
| audio jack                                   | library `Connector_Audio`                                                                            | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | no drawing found, the whole room is an estimate                                                          |
| card slot                                    | library `Connector_Card`                                                                             | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | drawing: the card stands out in front only                                                               |
| DIP, slide or lever switch                   | `SW_DIP_*`, `SW_Slide*`, `SW_SPDT*`, `SW_DPDT*`, `SW_SP3T*`, `SW_Lever*`                             | 1 = 0 + 1       | 1 = 0 + 1       | yes                    | a tip from above                                                                                         |
| push button                                  | other `SW_*`, library `Button_Switch*`                                                               | 3 = 0 + 3       | 3 = 0 + 3       | yes                    | a fingertip                                                                                              |
| jumper or switch, told by its reference      | `JP` or `SW`, and no name above                                                                      | 1.5 = 0 + 1.5   | 1.5 = 0 + 1.5   | yes                    | its type is not known                                                                                    |
| connector of unknown type                    | any other connector, own libraries too                                                               | 2 = 0 + 2       | 2 = 0 + 2       | yes                    | its type is not known                                                                                    |

Two things the program does not check, so look at them by hand:

- The front of a connector plugged from the side. The plug has to lie down there before it goes in, so its own length
  stays free unless the board ends there, and the bend of the wires comes on top (no figure found). Lengths read from
  drawings, mm: JST PH 6.9, XH 7.75, ZH 4.8, GH 5.7, SH 5, VH 13.3; Molex KK 12.7, Micro-Fit 14, Mini-Fit 19.6;
  pluggable terminal 3.5 mm 16.1, 5 mm 18.2; ribbon cable socket 9.5.
- A board plugged onto a pin socket. It lies over the neighbours, so everything under it has to be lower than the socket.

## Checklist before you show it

Answer each line with a number, a command's answer or "looked at". What you cannot answer, say when you show the result.

Schematic:

- [ ] `kicad-skill schematic check` answers `yes`; every `lint()` finding is fixed or explained.
- [ ] One ground; DIP switches, no jumpers; connector family as above; part numbers recorded.
- [ ] Small capacitor nearest each supply pin; no label on a pin or junction; frame margins clear; every page looked at.

Board:

- [ ] `kicad-skill drc` and `kicad-skill netlist same` answer `yes`; no `solder_mask_bridge` at a screw hole.
- [ ] `kicad-skill board pour-check` answers `yes`; ground under every signal looked at.
- [ ] Connectors on one side; room to plug; rows in line; equal parts turned alike; pin 1 on one side. After
      `board align-parts`: what it left to you gone through, line by line.
- [ ] Free area measured (`data.after.empty` of `board align-parts`, or `board area`), the largest empty spot named.
- [ ] Capacitors at their pins; the power part away from the edge, its copper and via grid in the free space round it.
- [ ] Signal vias counted, each one needed.
- [ ] Smallest track to foreign pad distance on the front and on the back; no tight spot with room beside it.
- [ ] Tracks drawn anew, the picture looked at for detours, steps and S-bends; ground pour areas before and after read.
- [ ] Tracks straight out of pads, 0 and 90 with short 45s, branches at 90, one width per net, small arcs.
- [ ] Ground vias along the edge, on the lattice and round every screw hole (`data.rings_left_out` empty).
- [ ] Printed on the board, front or back: the signal at every connector pin, the setting at every switch and jumper,
      the function of every pot, what every LED shows. No picture goes to the user before that.
- [ ] Reference labels beside their parts, those hidden for the name of a pin named to the user; both sides looked at.
- [ ] No print under a part: `kicad-skill board problems` names no `text-under-part` and no `reference-over-courtyard`;
      every text with `at_plug` looked at.
- [ ] After a part moved: every printed text still stands at the part it names.
- [ ] Swaps, if any, are in the schematic and the pin map.
