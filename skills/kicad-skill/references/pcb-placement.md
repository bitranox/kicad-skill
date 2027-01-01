# PCB placement

The rules for placing parts on a board from code, who checks each rule, the facts to settle before the first
coordinate, and the order to place in. The sources behind each rule, their numbers and where they disagree are in
the project's `docs/research/2026-12-05-pcb-placement-rules.md`. The standing rules for the look of a board, its
tracks, vias, print and parts, and which rule wins when two collide, are in the skill's `references/design-rules.md`:
read that page first when you work with the skill. A review that has this page only goes by the rules below.

A placer's own score does not judge a placement. The checks below, the routed board and a person looking at the
rendered board do, and that person looks for rows in line, equal parts turned alike and no large empty area too.

## Who checks a rule

Each rule, or each part of a rule, ends with who handles it:

- **DRC**: `kicad-skill drc` (KiCad's own DRC) reports it, given the footprints' courtyards and the board's rules.
- **place-auto**: `kicad-skill board place-auto` (MCP `board_place_auto`) places each seed by it and lists, per
  seed, the parts it could not bring into line. On a board placed any other way it is a drawer rule.
- **align-parts**: `kicad-skill board align-parts` (MCP `board_align_parts`) moves the parts it may move by it, and its
  answer names what it left. On a board placed any other way it is a drawer rule.
- **route all**: `kicad-skill route all` lays the copper out that way. Nothing checks a board routed any other way.
- **pour-check**: `kicad-skill board pour-check BOARD` (MCP `board_pour_check`) answers whether each ground net is
  one piece of copper without its tracks: KiCad refills a copy with the ground tracks taken off and its DRC names
  the pour pieces only tracks joined. A pad outside every pour of its net is listed, never counted as a split.
  `data.unfilled_holes` names each hole in a pour's outline that nothing fills, as one stays behind when the zone it
  was cut for is deleted: look there first when a ground is in pieces. It does not change the answer.
- **lint**: `kicad-skill board problems BOARD` (MCP `board_problems`) reports it under the rule id named.
- **drawer**: no command checks it. A clean DRC says nothing about a drawer rule; measure it from the
  pad positions (a script or a test in the board project) or check it by eye on the rendered board.

## Settle these before placing

Ask about each one the design does not already state, one question at a time, with a recommendation. Each changes
where parts go.

- The package of every IC (pin numbering decides which side its supply and analog pins face) and which net a power
  package's tab carries (a 78xx tab is GND, an AMS1117 tab is VOUT, an LM317 tab is OUT): the tab's copper takes that
  net.
- The fab and assembly house and the panel method: they set the edge clearance (rule 22). While the house is still
  open, say which edge clearance you assumed.
- Board outline limits, connector positions, the enclosure (metal or plastic) and the screw size: they fix the
  immovable parts and the hole keep-outs.
- The power lost in each hot part (rule 17). The ground is no open question: one common ground (rule 6), unless the
  user asked for two.

## Rules

### Partitioning and signal flow

1. Place the blocks in signal-path order: input connector, protection, regulator, analog front end, converter or MCU,
   driver, output connector. Short paths and fewer crossings follow from the order. With all connectors on one side
   (rule 21) the path runs into the board and back to that side. **drawer**
2. Give analog, digital and power parts their own zones that do not overlap: references, op-amps and the ADC front end
   in the analog zone; logic, clocks and switching drivers in the digital zone. Digital return currents then stay out
   of the analog area. **drawer**
3. Build each functional cell first, an IC with its decoupling, filter or reference, its short loop closed; then place
   the cells; then route. **drawer**
4. Place by how little distance each connection tolerates: immovable parts first, then the power path, decoupling,
   crystals, bulk capacitors and pull-ups, then the rest. When a large part and a small capacitor compete for a spot
   at a pin, move the large part. **drawer**
5. A regulator belongs to the power path: do not pull it onto its load. **drawer**

### Grounding

6. Use one common ground with one unbroken pour, analog parts included, and separate analog from digital by where the
   parts sit: the analog parts together in one group (rule 2), not a ground of their own. A separate analog ground
   makes long tracks and cuts the plane. Give a new design no second ground unless the user asks for one. Rules 8 and
   9 are for a board that has two grounds all the same; each ground's pour is then unbroken in itself: no piece of it
   joined to the rest only by a track. **pour-check** for the pieces, **drawer** for the one ground and the group.
   Keep the ground whole under every signal track: a signal without ground under it acts as an antenna. **drawer**
7. A mixed-signal part (an ADC, an MCU with ADC) straddles the boundary: analog pins toward the analog zone, digital
   pins toward the digital zone. When the pinout mixes them (an ADC pin between PWM pins), turn the part so the analog
   pin faces the analog zone and route the digital pin away from it. **drawer**
8. Where the design has two grounds, they meet at one point at the mixed-signal part's ground pin (a net tie right at
   that pin): an MCU with ADC measures against that pin. **drawer**
9. No trace crosses a gap in a plane. If a split is unavoidable, every crossing uses one bridge. A plated mounting
   hole screwed to a metal enclosure is a second ground tie: keep holes non-plated or on one ground only. **drawer**

### Decoupling

10. Every IC supply pin gets its own 100 nF ceramic capacitor, as close as the parts allow, with the smallest loop
    from the pin through the capacitor and back to the ground pin. **drawer**
11. Measure decoupling from the capacitor's supply pad to the supply pin it serves, edge to edge, never to the IC's
    centre. Aim at about 2 mm (human boards measured about 1.9 mm on two layers); more than 5 mm is a warning, more
    than 8 mm is wrong, and an IC supply pin with no capacitor within 10 mm has no decoupling. **drawer**
12. Turn the capacitor so its supply pad faces the pin and its ground pad points away, with the ground via right
    beyond the ground pad. When the ground pin sits across the package (pin 8 and pin 4 of an 8-pin part), serve the
    supply pin directly and reach ground through the via and the plane. **drawer**
13. The smallest capacitor sits nearest the pin, the bulk capacitor (10 uF and more) further out, its supply pad
    within 25 mm of that pin, measured as in rule 11 ("no more than one inch away from the power pin"). Each supply
    pin gets its own small capacitor; one bulk capacitor may serve several pins. **place-auto** for a bulk
    electrolytic, **drawer** for other bulk capacitors
14. A regulator's small input and output capacitors sit at its pins on its own side of the board, their ground returns
    short to the regulator's ground pin through wide copper, with no via between pin and capacitor. **drawer** Its
    bulk capacitors follow rule 13; an electrolytic one follows rule 18 too, so it sits in the window the two leave:
    its courtyard at least 10 mm from the regulator's, its supply pad within 25 mm of the pin. Away from heat is not
    as far as possible: of the spots in the window, take the free one nearest where the placer put it (KRT holds a
    bulk capacitor within reach of its pin). When the board has no free spot in the window, `board place-auto`
    places the other movable parts again around the capacitor, and lists it as `outside_window` if even that fails.
    **place-auto** The bulk capacitor's supply side is a power path (rule 16), routed first and wide; its ground pad
    joins the ground pour like every other ground pad. **route all**
15. An ADC's analog supply and reference pins (AVCC, AREF) each get their own 100 nF; the capacitor on a reference pin
    sits within about 2.5 mm of it, on the same layer, with no via between. A reference IC that feeds an ordinary ADC
    input gets the capacitor its datasheet asks for at its own output pin (a TL431 oscillates with some values).
    **drawer**

### Power entry

16. Place the power entry parts in the order the netlist defines along the path from the input connector, typically
    fuse, TVS, reverse protection, bulk capacitor, regulator; where the TVS goes against the fuse and the reverse
    diode is a design choice and the sources differ, so never reorder the netlist by placement. Within that order the
    TVS sits as near the connector as it can, with the shortest path to ground and no stub, and the parts after it in
    that order sit further from it than it sits from the connector. **drawer** `board place-auto` holds each power
    entry part named in the roles file (`power_entry`) within 6 mm of the part before it, pad to pad on the net they
    share, so the chain runs in order from the connector; a bulk capacitor in the chain keeps rule 13's claim to its
    pin instead, and the part after it holds to the part before it. **place-auto** Power paths are short, direct and wide:
    `route all` routes the supply nets first, 0.6 mm wide unless `--supply-width` says otherwise. **route all**

### Thermal

17. A power package sheds heat through the copper on its tab. The datasheet limit is not the goal: a cooler part lives
    longer, so stand the part towards the middle of the board, with copper all round it, not at an edge (a part screwed
    to a heatsink or the case at the edge is another case), and let its copper and its grid of thermal vias use the free
    space there. Size the copper from the part's thermal resistance against copper area (a TO-252 with 2 oz copper:
    about 103 C/W on the minimum pad, 60 C/W at 194 mm2, 47 C/W at 645 mm2) and the power lost in it, and put thermal
    vias in and around the tab pad. Copper of the tab's net on the other layer, joined by those vias, counts toward the
    area. With 1 oz copper the figures are higher: use the part's own table. The ground vias across the rest of the
    board (step 13) serve the return currents and add little to cooling. **drawer**
18. Keep other heat sources out of the regulator's copper, and keep precision analog parts (reference, ADC input
    filter, op-amps) and electrolytic capacitors away from all hot parts: a gradient adds error to a measurement, and
    an electrolytic's life halves for every 10 C warmer. Keep at least 10 mm between their courtyard and every hot
    part's courtyard, measured in plan view whichever side each is on, so an electrolytic never sits under a hot part
    on the other side. That figure is an estimate: the capacitor makers say only "away from" heat sources and "not on
    the other side under" them. **place-auto** for electrolytics, **drawer** for the analog parts. Keep the hot part's
    cooling copper off an electrolytic even when the capacitor's ground pad is on the tab's net: heat reaches it
    through the copper, so the cooling copper stops the board's clearance short of the capacitor's courtyard on both
    layers, and the capacitor's ground pad joins the ground pour through thermal relief spokes. **route all** Away
    from heat is not as far as possible: a bulk capacitor still keeps rule 13.

### Analog front end

19. The ADC input filter (the series resistor and its capacitor) sits right at the ADC pin; a divider sits where the
    signal enters. **drawer**
20. Keep reference and analog input nets away from switching edges (PWM drivers, clocks, their traces) and keep
    high-impedance input traces short. No source gives a distance: put the switching parts on the far side of the
    mixed-signal part from the analog front end (rule 7). **drawer**

### Edges, holes and mechanics

21. Connectors sit on a board edge with the mating face or wire entry pointing out of the board; keep tall parts out
    from behind screw terminals so the screws stay reachable. Put all connectors on ONE side of the board: cables that
    leave on several sides act as antennas. Along that side, put the analog input connector apart from the power input.
    Leave room beside each connector and switch to plug it in and reach it. **drawer** **align-parts** for the room: by
    the type of the connector ("Room for a plug, by type" in [design-rules.md](design-rules.md)) or one figure for all
    (`--plug-room`). No plug lacks more room in all than it did, though another part may stand near it now. It does not
    check the front of a connector plugged from the side.
22. Keep IC and passive pads at least 1.5 mm from the outline; ceramic capacitors and ferrites further in (no source
    gives a number), parallel to the edge, since they crack where the board flexes. A machine-assembled board needs 3
    to 5 mm or edge rails, per the assembler. **place-auto** for the 1.5 mm: its placer seats every pad of a part it
    moves at least that far in (a larger copper-to-edge minimum in the board's `.kicad_pro` stays), while routing keeps the fab minimum.
    **drawer** for ceramics further in and for an assembler's rails. (KiCad's copper-to-edge clearance in DRC checks
    only the fab minimum.)
23. A mounting hole's keep-out covers the screw head or washer plus room for the tool (an M3 washer is 7 mm across:
    keep every courtyard's nearest edge about 4.5 mm from the hole centre); no power package, large capacitor or
    brittle ceramic in it. Corner holes and edge connectors compete for the corners: settle it before placing (move
    the hole inward, or the connector). **place-auto** keeps every part it moves out of that 4.5 mm circle; a part
    the caller fixes is not moved, so **drawer** places fixed parts and the holes themselves.
24. Never shrink a courtyard or a keep-out to make a placement pass, and never hide a small part under a large one.
    **drawer**
25. A courtyard stays inside the board outline unless the part is meant to overhang (a pot shaft, an edge connector):
    name those parts (`overhanging` in the roles file, also for a shaft the courtyard leaves out). **drawer**
    `board align-parts` leaves a part whose courtyard reaches over the edge where it is, named or not (`data.standing`:
    `over the edge`). When it lies there by mistake, move it onto the board first.

### Assembly

26. Courtyards do not overlap. **DRC** (`courtyards_overlap`; `kicad_skill.check.courtyard_overlaps` in Python), which
    only sees a courtyard KiCad could join: an open or self-crossing one is its `malformed_courtyard`, and two outlines
    whose lines cross on one courtyard layer are **lint** `courtyard-drawing` (KiCad joins them silently and can lose
    area). Draw each courtyard as one closed outline.
27. All SMD parts on one side; THT parts on top. **drawer**
28. Parts of one kind face the same way, with polarity marks and pin 1 toward one direction, headers and connectors
    included; rows of like parts share an x or a y and an equal pitch, and the edges of neighbouring rows line up. This
    goes before a slightly shorter or simpler route, never before an open connection, a DRC error, cooling (rules 17
    and 18), decoupling, room to plug in (rule 21) or a name beside its own part (rule 30). ICs of different kinds need
    not share a rotation. Rule 12 wins for a decoupling capacitor: it faces its own pin; a bank of equal bulk capacitors
    stands in one row. **align-parts** for the parts it may move, **drawer** for the others.
29. Keep the assembler's part-to-part spacing (JLCPCB: chip to chip 0.15 to 0.35 mm, chip to SOIC 0.4 mm, SOIC to SOIC
    0.5 mm, QFN to anything 1.0 mm). **drawer**

### Silkscreen

30. Every part's reference designator sits next to it: not under its body, not on pads or open vias, inside the board,
    readable from at most two directions; pin 1 and polarity marks stay visible after assembly. **DRC** for silk over
    copper and silk past the edge (`silk_over_copper`, `silk_edge_clearance`), **lint** for a label under a part, over a
    pad or nearer another part than its own (`reference-over-courtyard`, `reference-over-pad`,
    `reference-nearer-other`) and for a text of the board under a part (`text-under-part`), **drawer** for the rest.
    Under a part means what the part hides once it is fitted: its courtyard, and its body on the fabrication layer
    where that reaches past the courtyard. `board place-auto` and `board apply-moves` place the labels by
    this rule; on any other board `kicad-skill board place-labels BOARD [--ref REF ...]` (MCP `board_place_labels` with
    `board` and `refs`) places every shown label, or only those of the named parts, the others kept clear of. It moves
    silkscreen text only, so it runs no DRC and refills no zone. It writes the labels that found a spot and names each
    one that found none in `data.unchanged`; that label stays where it was, and the command's answer is `no`. A part
    that shares its reference with another, or has none, is named with its place: `C1 at (25, 20)`.
    `data.across` names those of them that lie across another text, line or label: move or hide them by hand. One that
    only stands nearer than the clearance is not in it, and DRC still reports `silk_overlap` for it.
    `data.nearer_other` names those that stand nearer another part than their own, with that part. A label
    keeps clear of the board's own texts and drawings (a text counts even with `hide` in its effects, KiCad prints it),
    of open vias and of every opening of the solder mask. From a text `board place-texts` printed it keeps 0.6 of the
    letter height along a line, and it never stands in that command's table. A via the mask covers blocks nothing, but
    at the same distance a spot without one comes first: print over a via can break. `data.not_read` names silkscreen
    it cannot read (a barcode, a text with a `${VARIABLE}`): look there yourself. When no label moved, nothing is written (`data.not_written` says why). Every command that places labels keeps the fab's
    minimums (1.0 mm high, 0.15 mm stroke, 0.15 mm off copper and silk), or `min_text_height`, `min_text_thickness` and
    `min_silk_clearance` of the `.kicad_pro` beside the board where those are larger. A label already smaller than that
    is not enlarged.

## Placement workflow

The whole way from a netlist to the order, in this order. The numbers are the steps below. Commit the board after each
step that writes it. Every other mention of the order in the skill means this table.

| Step   | What                                                                       | Command                                                                           |
|--------|----------------------------------------------------------------------------|-----------------------------------------------------------------------------------|
| 1 to 7 | place the parts                                                            | `board place-auto BOARD --place-only`, by hand, or both                           |
| 8      | check the placement                                                        | `drc`, `board review-placement`, `board apply-review`                             |
| 8a     | in place of 9 to 13: parts into rows, everything routed, tracks drawn anew | `board align-parts`                                                               |
| 9, 1st | only when blocks are to be routed on their own                             | `board route-blocks`                                                              |
| 9, 2nd | route everything still open                                                | `route all`                                                                       |
| 10     | repair and move                                                            | `board problems`, `board apply-moves`, `board draw-routes`, `board steer-routes`  |
| 11     | draw the tracks anew                                                       | `board redraw-tracks`; a board that is not redrawn: `board finish-tracks`         |
| 12     | round the bends of a board not redrawn, or of routed blocks after a redraw | `board round-bends`                                                               |
| 13     | ground vias and rings                                                      | `board ground-vias`                                                               |
| 14     | print                                                                      | `board place-texts`, then `board place-labels`                                    |
| 15     | check and export                                                           | `schematic check`, `drc`, `board pour-check`, `netlist same`, `fab export`, `jlc` |

Line 8a stands for "route everything still open" and "draw the tracks anew" as well: neither is needed after it, go on
with step 14. Two reasons bring you back to step 11: a track that visibly goes a long way round (`--via-price 12`, which
`board align-parts` has no option for), and a part moved later. "Parts into rows" below has the ways for other boards.

`board place-auto` without `--place-only` places and routes in one run: go on with step 10 then. After a part or a net
changed later, take up the way again at step 10 and run every step from 11 on once more. Move the part there with
`board apply-moves`: it routes the part's nets again, and its block when it is in a routed one.

**Parts into rows: `board align-parts`.** It tidies a placement that is good already. A board that has none gets `board
place-auto` first. Commit the board, then take the line that fits it:

| The board is                        | Way                                                                                                                                        |
|-------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------|
| placed, not routed                  | `board align-parts`: it routes, draws the tracks, lays ground vias, places labels and writes                                               |
| routed already                      | the same; every loose track and via goes, those of the grounds too, and is drawn anew                                                      |
| holding routed blocks               | refused: `board route-blocks --remove NAME` for every block, then as in the next line                                                      |
| to get routed blocks                | `board align-parts --place-only`, then both lines of step 9 and on                                                                         |
| to be looked at before it is routed | `board align-parts --place-only`, `board review-placement`, then step 9, 2nd, and on                                                       |
| not to be written by the command    | run it on a copy; its `data.moves` through `board apply-moves --keep always`, then step 11 on (a board not routed before: step 9, 2nd, on) |

- Give it `--roles` and `--netlist`: without roles it knows no precision part and no power entry order, and can put a
  reference beside a hot part. `--fixed REF` holds a part, `--row R1,R2,R3` (two parts or more) asks for a row.
- Of the vias only the thermal ones and locked ground vias stay. Locked tracks and tracks in a group of your own are
  refused.
- A net keeps the width its tracks had, where that width has a way. `skipped` names each net that came out narrower,
  with both widths: widen it by hand, or move a part in the way.
- A ground is told by its name alone (`GND` in it, `VSS` at its start, or `0V` as its last part); no roles file names
  one. With a screw ring on a net called otherwise (`MASSE`) nothing is searched, and `data.not_written` says so.
  `skipped` names such a net when it had ten vias or more and lost over half of them. On a board like that use
  `--place-only`, route it, then lay the vias with `board ground-vias BOARD --net MASSE`.
- The supply pins the netlist names are written onto the board's pads as pin types, as `board place-auto` does.
- A DRC error the board had before ends no placement while it is one of a part, the print or the outline between the
  same two items. One with a track, a via or a ground pour always does, a pad with too few thermal spokes as well.
- It takes long. The command line tells on stderr of every search that starts and ends; the MCP call says nothing until
  it is done. On boards of about 45 to 65 parts, with the usual 12 searches on a busy computer (`--jobs` 2 or 4), the
  search took 5 to 20 minutes and each placement it finished 2.5 to 10 more. That made 9 to 27 minutes when the first
  placement passed; it tries up to four (`--finish-at-most`), so allow an hour.
  30 to 47 parts moved, and `figure` (lines, turned parts and uneven steps added up; lower is calmer) fell by a third to
  nearly four fifths.
- Plug room and names come before the figure when it ranks the placements, so its best one need not be the calmest. A
  calmer one behind it is named with its seed when nothing is written.
- `no` with "already as calm" in `data.not_written` is a good answer: the figure of the best placement is less than 10%
  lower, and it does not give back plug room the board lacked at a figure no higher (`data.worth` is `null`). Nothing
  was routed or written, and neither `--force` nor `--place-only` changes that. The search time is spent all the same.
  Where you gave `--row`, it starts with the row that was not made. Any other `no` says in `data.not_written` what the
  best placements missed or where each one ended that was tried.
- Where the project rates print on a pad, on other print or at the edge as an error, a placement with a new one ends
  before its routing ([gotchas.md](gotchas.md): the "K" of a diode).
- Afterwards go through what it left ([design-rules.md](design-rules.md), "Placement"). `data.edge_gap` names a gap in
  the row of ground vias along the edge that grew: add vias there by hand, or move the part in the way. It is `null` too
  when the board had no such row before. It does not measure signal tracks that run over missing ground, and they can
  have got longer: look at the ground under every signal on a render of both sides, and compare `length_back` in
  `data.look_before` and `data.look_after`, the signal tracks on the back.
- The function texts are not laid: run `board place-texts`, then `board place-labels` (step 14).

1. Settle the open facts above.
2. Place the immovable parts: outline, connectors, mounting holes, controls and anything an enclosure fixes.
3. Place the power entry chain from the input connector (rule 16), then the regulator with its capacitors at its pins
   and its tab copper (rules 14, 17).
4. Place each IC as a cell with its decoupling (rules 10 to 13) and the mixed-signal part on the zone boundary (rules
   7, 8).
5. Place the analog front end at the converter (rules 19, 20), then the rest in signal order (rule 1).
6. Untangle: turn movable parts half a turn where that lowers the airwire crossings (`Placer.untangle`), never
   the locked parts, edge connectors, mounting holes or parts the enclosure fixes; review every turned IC (rule 7)
   and polarised part (rule 28) it lists before routing. A part turns together with its decoupling and bulk
   capacitors, about the part's own centre, so each capacitor keeps its place at the pin it serves (rules 11 to 13);
   the crossings are counted with the capacitors moved, and the result's `caps_along` names those capacitors. When a
   capacitor cannot come along (locked, fixed, or it would land on another part or off the board), the part is not
   turned and the result's `no_room` names it; untangle does not move other parts to make room, so make it by hand
   and run untangle again, or leave the part as it is. Afterwards put the rows back in line (rule 28): a few crossings
   more are no reason to leave a row crooked, nor to keep a larger outline.
7. Place the reference designators (rule 30). `Placer` keeps room beside each part for its label while it packs
   (`PlacementSpec.label_room`), so every reference finds a spot; that room costs board area, and a board packed
   without it leaves references wedged between parts with no spot that reads as theirs.
8. Check: `kicad-skill drc` clean of courtyard overlaps; measure every drawer rule above that the design has a number
   for (decoupling distances, edge distance, hot-part distances) from the pad positions, and prove each check goes red
   on a part moved out of place.
   To let Claude Code look at the placement before you route, run
   `kicad-skill board review-placement BOARD [--roles roles.toml] [--netlist BOARD.net]` (MCP
   `board_review_placement` with `board` and `review: {roles, netlist, llm_model, llm_max_usd}`). It starts Claude
   Code headless (the `claude` command, installed and logged in) on a copy of the board with this page, the roles
   file and the netlist, whose sheet paths name the blocks and which the agent's `board problems`, `board area` and
   `board judge-moves` read (`board nearest-fit` takes none); the
   agent reads the copy with
   `board problems`, `board area` and `board nearest-fit` (step 10) and judges each list of moves it proposes (parts,
   or blocks as one piece, step 10) with
   `kicad-skill board judge-moves`, which writes the copy only when the list makes it better. On an unrouted board
   better means a smaller placement key: refused parts (off the board, on another part), then lint errors, lint
   warnings (the reference label rules left out), airwire crossings and airwire length, the ground nets left out;
   on a routed board it means what `board apply-moves` (step 10) judges, the moved parts routed again. The calls
   kept are judged again in order on a fresh copy; when they make the placement better, a folder
   `<name>.review-<YYYYmmdd-HHMMSS>` is written beside the board, and the board itself is never written. The
   folder holds `changes.json` (one list of moves per judged call), `report.json` (the keys before, after and after
   each call, the agent's calls and cost), the judged board, and `before.png` and `after.png`. Look at the
   pictures and the keys, and delete from `changes.json` each call you reject. Then
   `kicad-skill board apply-review FOLDER` (MCP `board_apply_review` with `proposal`) writes the judged board
   through the write guard. With calls removed, reordered or edited it writes nothing at first: it applies every
   call left, in order, on a fresh copy and judges the list as a whole. When the end result is better than the board
   as it is, it stores it and answers `no` with its keys (`data.step` is `rejudged`); when it ends no better, it
   shows the keys and stores nothing (`not-better`). On a routed board it takes every call's moves first and then
   routes the moved parts once, judged as in step 10, so a part one call puts on another and a later call moves clear
   stops nothing. On either board, a part the list leaves where it does not fit is named in `data.misfits`, and
   nothing is stored. With `data.copper_misfits` nothing is routed, and `data.after` is the key of the board with
   the moves applied and the moved parts' nets left unrouted.
   `kicad-skill board apply-review FOLDER --accept` (MCP `accept: true`) then writes that stored board. A board,
   project file, roles file or netlist changed since the review, or a project file added since, is refused
   (`data.changed` names it). The review
   spends at most `--llm-max-usd` US dollars (default: `[llm] max_usd` in the configuration) and stops at its
   timeout (an hour) or at that cap, proposing what it reached (`data.run.timed_out`, `data.run.stopped_at_cap`);
   an agent that ends with an error before any judged call (a `claude` not logged in) is an error, never a `no`, and
   so is a review whose every judged call ended in an error (`data.errored` and `data.first_error` count and show
   them in any other review). On
   a routed board the review judges each kept call again by routing its moved parts: up to 32 calls, each router
   run up to 1800 s, so it can take far longer than the agent. To have the parts placed for
   such a review, `kicad-skill board place-auto BOARD --place-only` (MCP `place.place_only`) lets KRT place every
   seed, routes none, and writes the best seed: no refused misfits or lint errors first, then a seed whose traced
   ground pour cuts no other ground's pour in two (`data.seeds[].pour_split`), then the fewest parts off their
   ground's pour (`outside_pour`), then the fewest errors in KRT's own floorplan grade of the seed
   (`data.seeds[].krt_floorplan_errors`: unmet proximity claims such as a bulk capacitor held at its pin, a supply
   pin's cap beyond the decap limit; a seed KRT could not grade after every graded one; KRT grades the seed as it
   placed it, before its electrolytics move into their window), then the rest of its placement key
   (`data.seeds[].key`). The written seed can therefore carry a floorplan error: read
   `data.seeds[].krt_floorplan_rules` and shorten that distance afterwards. A routed run ranks its
   seeds the same way, with unconnected items and DRC errors in place of the misfits and lint errors and copper cost
   in place of the key. A placement key does not foretell the routed result, so route the reviewed board and judge
   it as step 9 says.
9. Route (`kicad-skill route all`): supply nets first and wide while the board is empty, a bulk capacitor's supply
   net among them, then the signals, ground last through its pour; only the ground pads the filled pour leaves
   unconnected get tracks. Heat parts get their cooling copper laid out anew where they stand after untangling (rule
   17), never carried over from before a turn, and stopping short of every electrolytic (rule 18).
   No signal net gets a via where a way without one exists, and free room is shared evenly between tracks, pads and
   vias on both sides of the board, not used up on one of them: the router keeps only the clearance.
   Then judge the routed board and the rendered board (`kicad-skill board move` and re-route only the nets a fix
   touches, see SKILL.md; for a part of a block that `board route-blocks` routed, `board move` routes the block and
   its nets again itself and writes only a better board, with `--keep always` a worse one too, as step 10 says).
   - **Blocks on their own first.** When a schematic block shall stand as one piece, moved later with its tracks, run
     `kicad-skill board route-blocks BOARD --netlist BOARD.net --roles roles.toml` (MCP `board_route_blocks` with
     `request: {netlist, roles}`) before `route all`, on the placed, checked and committed board. It routes each block
     alone, locks its tracks and vias and puts them with its parts into a KiCad group `block:NAME`. A block with a
     fault is left off and the answer is `no`, although the others are written: read `faults` in `data.blocks`.
     `data.held_back` names what keeps the whole board from being written. Then commit and run `route all`: it routes
     a block left off, joins the blocks and pours the ground, and leaves the blocks' copper alone. What
     it cannot connect keeps the board from being written; `--keep-partial` writes it, for step 10.
   - `route-blocks` refuses a board with tracks or vias outside the block groups on a net that is no ground. So on a
     board that is routed already, to route one block again: `board route-blocks BOARD --remove NAME`, then
     `--clear-loose`, then the run itself, then `route all` and the steps after it. `--clear-loose` deletes every
     track and via outside the block groups, locked and hand-drawn ones too, but for the ground: commit the board
     first. To give the blocks up, `--remove` each and run `route all`. `--remove` and `--clear-loose` each need a
     call of their own: any other option but `--force` beside them is refused, `--netlist` and `--roles` too.
   - **Back to a bare board**, for `board place-auto`, which takes no board with tracks, vias or routed blocks:
     `board route-blocks BOARD --remove NAME` with every block (`--remove` repeats), then
     `board route-blocks BOARD --clear-loose`, which leaves the ground, then `route undo BOARD GND` with every ground
     net. A locked ground track or via has to be unlocked in KiCad first. The refusal and `data.not_placed` give these
     commands with the names of your board.
   - **A broken block group** is refused by every command that moves parts or writes copper, with the group and what
     is wrong. `skipped` says when it could not be checked whether a group holds exactly the parts of its block: give
     the netlist.

     | What is wrong with `block:NAME`                     | What to do                                                        |
     |-----------------------------------------------------|-------------------------------------------------------------------|
     | another group is inside it                          | ungroup the inner one in KiCad and save; nothing else is accepted |
     | it is named only `block:`                           | ungroup it in KiCad and save, then `route-blocks --clear-loose`   |
     | a member names nothing on the board                 | `route-blocks --remove NAME`                                      |
     | a member is in another group too                    | `route-blocks --remove NAME`                                      |
     | the block has two groups                            | `route-blocks --remove NAME`                                      |
     | a footprint of another block is in it               | check the netlist and the roles file, then `--remove NAME`        |
     | a footprint of the block is missing from it         | check the netlist and the roles file, then `--remove NAME`        |
     | the netlist and the roles file know no block `NAME` | `--remove` with the old name, when the block was renamed          |

     Then route the block again as above. Saving the board in KiCad is no repair: KiCad drops a member that names
     nothing and leaves a shared one in one group only, both without a word, so the group can look whole with copper
     missing.
10. Repair what is still open by proposing moves and letting the tool judge them. Start from
    `kicad-skill board problems BOARD [--roles roles.toml] [--netlist BOARD.net]` (MCP `board_problems`, with
    `files: {roles, netlist}`; it never writes; the netlist's sheet paths name the blocks): every open problem, errors
    first, from KiCad's DRC, the lint above, the ground pads the fill leaves cut off and the parts outside their
    ground's pour, each with its place (`at`, mm) and the parts and pads there (`items`). To see what surrounds one
    problem, `kicad-skill board area BOARD --x X --y Y [--radius R] [--roles roles.toml] [--netlist BOARD.net]` (MCP
    `board_area` with `files: {roles, netlist}`; R in mm, default 8; it never writes) lists the parts whose courtyard
    reaches into the square of side 2R around it (courtyard centre and box, angle, locked, block, roles), the nets
    there with their pads, track segments, vias and zones, the board area no courtyard covers (`free_mm2`) and the
    lint findings in it. With `--render FILE.png` (MCP `board_area_render` with `output`) it also draws the window
    into that PNG, y pointing down as on the board, so look at it before you decide: front copper red, back copper
    blue, silkscreen yellow, courtyards magenta, holes white, a small magenta cross at (X, Y) in the middle. Then
    write the moves as a JSON list (`[{"reference": "U1", "rotate": 180}, {"reference": "R3", "shift": [0, -4]}]`;
    `rotate` turns the part counter-clockwise about its courtyard centre, then `shift` moves it in mm, y pointing
    down; an entry `{"block": "mcu", "rotate": 90, "shift": [0, 5]}` names a block as `board area` gives each part's,
    and `{"parts": ["U1", "R3"], ...}` lists two or more parts: the group turns as one piece about the centre of the
    box around all its courtyards, then shifts) and run
    `kicad-skill board apply-moves BOARD --moves FILE [--roles roles.toml] [--netlist BOARD.net]` (MCP
    `board_apply_moves` with `board` and `moves: {moves: [...], roles, netlist, keep}`). On the board it writes it
    places again the reference labels of the moved parts and of every part whose silkscreen label a moved part now
    covers (`data.labels`); the other labels stay where they are. A label it finds no legal spot for stays where it
    was and is named in `data.labels.unchanged`: move the part that covers it, then
    `board place-labels BOARD --ref REF` places that label again. To find where one part fits,
    `kicad-skill board nearest-fit BOARD REF --x X --y Y` (MCP `board_nearest_fit`; it never writes) gives the move
    that puts its courtyard centre on the free spot nearest (X, Y), at its own angle or a quarter turn, in the shape
    the list takes (`data.move`); free means what apply-moves accepts, the courtyard clear of every other, with no
    packing gap and no room kept for labels (rule 29's assembler spacing is yours to check). When no spot on the board
    is free at either angle, the answer is `no` and `data.move` is null. Only the part is fitted there; its caps are
    judged when the move is applied. Where the router found no good way, draw the tracks yourself:
    `kicad-skill board draw-routes BOARD --routes FILE [--roles roles.toml]` (MCP `board_draw_routes`) takes a JSON
    list of routes (`[{"net": "S", "width": 0.25, "legs": [{"layer": "F.Cu", "points": [[x, y], ...]}]}]`; each leg
    starts where the one before ends, on another layer, with a via there), bends every corner into an arc (3 x the
    width unless `radius` says otherwise, shrunk to half of each straight beside it; a corner that then cannot hold
    half the width is refused), takes the net's tracks off first with `"replace": true` (its vias stay), and is judged
    and kept like a set of moves. To let the router do it your way instead,
    `kicad-skill board steer-routes BOARD --steer FILE [--roles roles.toml]` (MCP `board_steer_routes` with `board`
    and `steer: {passes, keepouts, keep_away, roles, keep}`) takes a JSON object: `passes`, router runs in order, each
    `{"nets": ["S"], "layers": ["B.Cu"], "width": 0.4}` (`layers` and `width` may be left out: all copper layers, the
    board's net classes; its nets' copper is undone first unless `"reroute": false`, and a ground net needs false),
    `keepouts`, rectangles `{"x0": .., "y0": .., "x1": .., "y1": ..}` (mm, y down) no routed copper of the passes may
    reach, and `keep_away`, a list of `{"first": [...], "second": [...], "gap": 0.5}`, which the router keeps where it
    can (a cost, not a wall). `data.runs` lists every router run and `data.entered` any keep-out its copper reached
    anyway (such a result is not kept, unless `keep` is `always`); otherwise it is judged and kept like a set of
    moves. The moves apply in list order, and the fit is judged once, after the last, so an earlier move may clear the
    spot a later one needs. A part's decoupling and bulk caps (as the roles name them) go with it as one rigid group,
    turned about the part's courtyard centre, unless the move sets `"caps_along": false`; they count as moved parts in
    everything below. A block entry takes each member's caps along the same way, a part it names twice moves once, and
    a list names at most 256 parts; a block the board does not have refuses the proposal as bad input
    (`the board has no block 'middle'; its blocks are left, right`). A move naming a missing or locked part, a locked
    cap of its group included, refuses the whole proposal as bad input, and nothing is applied. A proposal leaving any
    moved part off the board or on another part is refused before routing (`data.misfits`). Otherwise every moved part
    is routed again on a copy, the ground pours drawn anew, and the result is compared with the board as it was on
    unconnected items, then DRC errors, then parts left off their ground's pour (`outside_pour`), then narrowed
    grounds, then copper cost (`data.before`, `data.after`). Only a strictly better result is written, back to BOARD
    through the write guard: the answer is `yes` and `data.kept` true exactly when it was written; a tie is not
    written. `--keep always` (MCP `keep: "always"`) writes a result that is no better too, but never one with a
    misfit, with a routed block's copper on other copper, or with a routed block that could not be routed again or
    lost something. Open connections count although the project ignores `unconnected_items`. The board without the
    moves is routed again the same way too, about as long again, and the moves must beat that board (`data.unmoved`)
    and the board as it was: what the new routing alone gains, such as open nets closed or a detour shortened, is no
    gain of theirs. When that board cannot be routed, nothing is written and `data.not_written` says why. Moves no
    better than the board as it was and `--keep always` do not route it, and drawn or steered routes, which move no
    part, are compared with the board as it was alone.
    - A move that takes every part of a routed block takes its tracks and vias along; one that takes some of them has
      the whole block routed again (`data.blocks`), then the nets that leave it.
    - A net routed again keeps the width its tracks had. One that does not fit at it is routed narrower, and `skipped`
      names it with both widths. The cooling copper `route all` laid for a heat part goes with the part, with or
      without `--roles`.
    - Loose ground vias under or beside a pad of a moved part, or a moved block's copper, are deleted
      (`data.deleted_ground`, by net), and those nearer to a hole of such a part than the board's hole distances allow,
      whatever net the hole is on. The ring round a screw hole that moved stays where it was, and `skipped` names it.
      Run `board ground-vias` (step 13) after the moves: it lays both anew.
    - The thermal vias of a heat part that stays, and locked ground vias, never give way. A move that puts a pad or a
      moved block's copper on one, or nearer than the clearance of the two nets, is refused before any routing, also
      with `--keep always`; `data.copper_misfits` names the pad, the heat part and the place. Move the part further.
      Only how near a whole moved block comes to a locked ground via is left to the DRC.

    Better is not clean: read `data.after` for what is still open. Check each proposal against the rules above before
    sending it, the parts the enclosure fixes included: the tool judges connectivity and the score, not the drawer
    rules. `kicad-skill board place-auto BOARD ... --repair-llm` (MCP `place.repair_llm`) does this step without you,
    once, on the board it chose, and only when `board problems` lists an error there: it starts Claude Code headless
    (the `claude` command, installed and logged in; place-auto refuses before placing anything when it is missing) in
    a folder holding a copy of the board, the roles file, the netlist (passed to `board problems`, `board area` and
    `board apply-moves`) and this page, with this step's tools and a budget of 6 writing calls; Bash is fenced to the
    six board commands and their `--help`, and writing to the folder's `proposals/`. `--llm-model` names the model
    (default `opus`), `--llm-max-usd 3` caps what the run may spend in US dollars (default: `[llm] max_usd` in the
    configuration). The run stops at that cap or after an hour; what its commands kept by then is judged all the same.
    An agent that ends with an error and made no writing call (a `claude` not logged in) fails the repair:
    `data.llm.failed` says why, and place-auto ends with an error after writing the chosen seed without the repair.
    When the write was refused too, there is no error: the answer is `no` (exit 1), `data.chosen` is null,
    `data.not_written` says why, and `data.llm.failed` is there to read. The agent's board is taken only when it
    scores better than the chosen seed by the key above and every pad keeps its net; `data.llm` reports whether it ran
    (`ran`, and `errors_before` when it did not), each writing call with its verdict (`writes`), `before` and `after`,
    whether its board was taken (`kept`), in `refused` the pads whose net changed when a better board was not taken,
    and under `run` how the agent's run went: every call it made (`calls`, each with its `tool`, `target` and whether
    it `failed`), the denied calls (`denials`), `cost_usd`, `turns`, `timed_out`, and what stopped it (`subtype`,
    `is_error`, `stopped_at_cap`, `max_usd`). `kicad-skill board review-placement` (step 8) takes a routed board too:
    each list of moves is then judged as `board apply-moves` judges it, and `board apply-review` writes the result
    once you have looked.
11. Draw the tracks anew, after the repairs: commit the board, then run `kicad-skill board redraw-tracks BOARD` (MCP
    `board_redraw_tracks` with `board` and, when you want other than the usual, `request: {nets, widths, via_price}`).
    It takes all loose tracks away and draws all nets together: 0 and 90 degrees with short 45s, round bends, few
    signal vias, room between the tracks, one width per net. Then go on with step 13; it replaces
    `board finish-tracks` and, on a board without routed blocks, `board round-bends`. `board finish-tracks` after it
    would break the one width per net. On a board with routed blocks run the command `board round-bends` (step 12)
    after the redraw and before step 13: the redraw leaves the blocks' tracks with the router's angular corners, and
    `board round-bends` makes them round and leaves the tracks the redraw drew as they are.
    - It takes minutes and prints nothing until it is done: up to five drawings of a few minutes each, 6 to 13 minutes
      in all on boards of about 50 parts on a busy computer. The first run builds the router too.
    - It does not move parts, match lengths or keep differential pairs together, and it refuses a board of more than two
      copper layers. Lock a net in KiCad first when its way is on purpose. Locked and grouped copper, routed blocks and
      the grounds that are not poured on both sides stay: `data.kept` names them with the reason.
    - The ground tracks go, since the pours join the ground pads; a pad the pours leave apart gets a way of its own
      (`data.ground_ways`). A pad of a ground poured on ONE side that no pour reached gets room instead, so that the
      pour comes to it, and no way for that reason alone. `data.roomy_pads` names it, beside the pads whose relief
      spokes needed room.
    - Between copper of two nets it keeps the larger of the clearances their own net classes ask for, never less than the
      board's minimum; copper of no net counts as `Default`.
    - No track is drawn narrower than the board's least track width. A net that has no way at that width is named in
      `data.without_way`, and nothing is written.
    - `--net NAME` draws only that net and leaves the others, `--width NET=MM` sets a net's width where there is room
      (from the board's least track width to 10 mm), `--via-price MM` says how long a way round saves a via (18 unless
      given, 0 to 1000). `--net` and `--width` repeat. Where a track visibly goes a long way round, also draw the board
      with `--via-price 12`, each time from the board as it was before this step, and take the nicer one.
    - The loose ground vias go and are laid again in the lattice the board had. `data.ground_lattice` is its step in mm:
      two vias of one row stand that far apart, and the row between them is moved by half of it (a square lattice comes
      back as such a staggered one). It is `null` on a board that had none (vias in rows along the edges are none); that
      one gets only the vias that join its pours. Rings round the screw holes are never laid here: step 13 lays
      them, and the lattice of a board that had none. `skipped` names a ground that had ten loose vias or more and got
      less than half as many back: lay them with `board ground-vias BOARD --spacing MM`.
    - `no` means that a net has no way (`data.without_way`), that the result was worse than the board (more errors of any
      one type, open connections, holes too near each other, a ground pour in more pieces, a routed block not
      whole) or that the write was refused. `data.not_written` says which, and the board is as it was.
    - `yes` says nothing about the look. Compare `data.before` with `data.after`: signal vias, narrow gaps, the longest
      45, `length_back`, the signal tracks on the back, which cut the ground there and can have doubled, and
      `pour_areas`, the area of each ground pour, which may be smaller. All ground pours together keep 95 % of their
      area, so a small one beside a large one can lose more: `data.shrunk_pours` names each that keeps less than 95 %
      with its net, both areas and the share it keeps (`percent`), and the command ends with a warning about it. The
      board is written all the same: tell the user, and look at that pour. The tracks may be longer than before.
      `data.widths` names where a net stayed narrower, `data.narrow_gaps`, `data.slanted_pads` and
      `data.slanted_branches` the places to look at.
    - Then look at the picture. Detours, small steps and S-bends can be left where a part is in the way: move the part
      (step 10) or lock the track that is right, and run it again. A second run on its own result draws the same tracks
      and vias, but not where `data.ground_ways` names a ground poured on one side: there it draws others, or is refused
      and leaves the board as it is.

    A board you do not redraw (more than two copper layers, matched lengths, pairs, tracks drawn on purpose) gets the
    rest of this step and step 12 instead. Commit it, then run `kicad-skill board finish-tracks BOARD` (MCP
    `board_finish_tracks` with `board`). KiCad refills the zones and checks the result of each change below before it is
    kept.
    - Centring, first: a straight track with foreign copper close on both sides moves to the middle of its gap, only
      where neither side could hold the ground pour anyway (narrower than the pour's clearance plus its minimum width).
      Its neighbours keep their directions; the joints slide along them. The centring is kept or refused as a whole:
      `data.centred` lists the moved pieces, `data.centring_kept` says whether they are in the result and
      `data.centring_reason` why not.
    - Widening: the supply nets, the widest-routed first and each on top of those kept, grow into the room their copper
      has at the project's clearances. Each run of joined pieces between pads, vias and branches gets one width: at most
      twice its routed width and 3.0 mm, and only as wide as its tightest spot allows, so widening adds no width step
      that `board round-bends` would have to skip. `--max-width 'PATTERN=MM'` puts another ceiling, higher or lower, in
      place of the 3.0 mm for the nets it matches (the first match wins; twice the routed width still holds). A net
      counts as supply when it is not ground (a name holding `GND` or starting with `VSS`, or `0V`) and a pin on it is
      typed as power (`power_in` or `power_out`: a regulator's input or output, an IC's supply pin); on an IC with no
      typed pin, its pins on supply-like net names (`+5V`, `VCC`, `VIN`) count, and `data.notes` says so.
    - A net keeps one width along its whole way, but its runs are widened one by one. When `widths_after` of a net in
      `data.nets` lists several widths, go back to the board committed before this step and run it again with
      `--max-width 'NET=MM'` at the width most of the net can take; only a run with no room for it stays narrower. Do
      not take the narrowest run's width: one tight place would make the whole net thin. A run routed wider than the
      ceiling keeps its width: route such a net again in one width first (`board steer-routes`, `width` in its pass).
    - The power entry chain (rule 16) widens too, with no option: the nets between a supply net and an edge connector,
      through fuses, diodes, inductors and ferrite beads (references `F`, `D`, `L`, `FB`) whose pads sit on exactly two
      nets, neither of them ground. An edge connector is a part whose footprint takes a wire or cable from outside (a
      terminal block, a JST socket), never a pin header, pin socket, IDC box header or test point. `J` and `CN` are
      connectors whatever the footprint; any other reference (`P1`, `X1`, `TB1`) needs a connector's footprint, and
      one that names another part (`U`, `R`, `JP`, `SW`) is none. All board commands tell connectors this way. A
      resistor never passes the chain on, so a pull-up from a supply to a terminal pin stays a signal; any other part
      (a MOSFET for reverse protection, a part on three nets) ends the chain too, so name the nets beyond it with
      `--net`. `data.entry_nets` names the chain's nets (empty when there is none) and `data.notes` each path, from the
      connector inward.
      `--net PATTERN` adds any other net, under the same limits. Every net tried, whichever way it was chosen, takes its
      turn in the widest-routed order. Both options repeat and take fnmatch patterns. Signal and ground tracks keep
      their width unless `--net` names them.
    - A change (the centring, or one net's widening) is kept only when it adds no DRC error and no unconnected item,
      leaves each ground pour in as many pieces as before (no option relaxes that), and leaves each pour at least 95% of
      its area (`--keep-pour 90` allows a loss of 10%). Read `data.nets`, one entry per net tried: its `kept` and, when
      it was left out, its `reason`; `data.grounds` gives each pour's pieces and area before and after. `yes` means
      written, some changes left out or none, or nothing to centre or widen; `no` means every change was refused, or
      the write was, or a routed block would have lost copper, a lock or a part: `data.not_written` then says why, and
      nothing is written. `kept` is then false for every net and `data.centring_kept` for the centring; the reason
      "it was as good, but the board was not written" marks a change that had passed its own check. A written board
      carries the refilled zones.
    - Run it once: where room is left, a second run widens the widened tracks again, up to twice their new width and
      the ceiling, which breaks the limit of twice the routed width (on one board a second run changed nothing,
      on another it took a 0.6 mm track to 3.0 mm in three runs). To route a net again afterwards, go back to the board
      committed before this step (`git checkout COMMIT -- BOARD`, which drops every change made to the board since),
      route there, and run this step again.
12. On a board that step 11 drew anew only the command `kicad-skill board round-bends BOARD` of this step applies, and
    only when it has routed blocks. On a board that step 11 did not draw anew, tidy the tracks and make the bends
    round, as the last change to the tracks. Look at the tracks enlarged with the pours hidden. A track runs at 0 and
    90 degrees, leaves its pad straight, changes direction over a short 45 degree piece and branches at 90 degrees.
    Redraw each one that does not, such as the stairs of the router's grid, with `board draw-routes`,
    `"replace": true` and `--keep always` (step 10): `board round-bends` does not, and stairs that are only rounded
    become waves. Commit the board, then run `kicad-skill board round-bends BOARD` (MCP `board_round_bends` with
    `board`). The tracks keep their way. Every corner left, 45 and 90 degrees or any other angle, becomes an arc where
    one fits, and one arc replaces a whole straight-diagonal-straight bend where that fits. Run it after the repairs
    and before the final checks and `fab export`: a net routed again later, a moved part's nets included, has the
    router's angular corners again, so run it once more after that.
    - A corner no arc fits is skipped on its own; the others are still rounded. KiCad then refills and checks the
      whole result. When that has more unconnected items than the board had, or more DRC errors of any one type,
      nothing is written at all, the answer is `no`, and `data.not_written` says why, with the type. The
      same goes for a result on which a routed block lost copper, a lock or a part. A written board carries the
      refilled zones.
    - The answer `yes` means written, or no angular corner found; it does not mean none is left. `no` also comes when
      there are corners and none could be rounded. With either, read `data.left`: each corner that stayed angular, with
      `net`, `layer`, `x`, `y`, `turn` and `reason`. Two kinds are not listed: a branch where three tracks meet (look at
      those on a render) and a bend covered by its own pad or via, which needs nothing.
    - `no arc keeps clear of what lies beside it`: move what stands in the corner (step 10), or redraw the whole net
      with `board draw-routes`, `"replace": true`, along a way with more room.
    - `a straight beside it is too short`: redraw the net the same way, with a straight of at least the track width on
      both sides of a 90 degree corner.
    - `the two tracks differ in width`: redraw the net in one width.
    - `the two tracks are not in the same group (block:mcu, no group)`: a routed block or a group of your own ends at
      this corner. Leave it: one arc for both tracks would take copper out of the group.

    A redraw or a move made only for a round corner scores no better on a clean board, so give `draw-routes` or
    `apply-moves` `--keep always` and check `data.after` yourself: still 0 unconnected and 0 DRC errors. Then commit and
    run `board round-bends` again.
13. Lay the ground vias anew, when the tracks are done and before anything is printed. After `board redraw-tracks` this
    is needed when the board had no lattice before or a screw hole has no ring. Commit the board, then run
    `kicad-skill board ground-vias BOARD` (MCP `board_ground_vias` with `board` and, when you want other than the usual,
    `request`). A row of vias follows the board's edge, an even lattice fills the inside, and a ring of 12 stands round
    each screw hole. Every new via lies in the pour of its own ground on both sides, so each ground needs one on both
    outer layers.
    - The old ground vias go first. Those that are locked, in a routed block or another KiCad group, in a cooling zone,
      in a pad of their own net or at the end of a ground track stay, counted in `data.standing` by reason. To keep a
      via of your own, lock it in KiCad or put it into a group. Only one kept for its pad gives way when it lies in a
      hole, or nearer to one than the board allows: a screw hole you moved onto the lattice clears it that way. Any
      other stays there too; take it away yourself, or move the hole or the track that ends on it.
    - `--spacing 4` sets the step (2.5 mm unless given, 1.1 at least), `--via 0.6/0.3` the via, `--net GND` one ground
      out of several, or one whose name does not say it is a ground. Many holes can cost extra: `data.notes` says so from
      150,000 per square metre, and a wider spacing leaves fewer.
    - With `--net` the vias and the rings of every other ground stay as they are, with `--remove` and `--no-rings` too.
      `data.rings_left_out` names a hole of theirs as `other-ground` and says which one. A ring whose ground
      has no pour any more stays too: run without `--net` to clear it.
    - The copper of a ring is bare of solder mask on both sides and closed to tracks, for the screw's head and the case.
      Unplated holes of 2.5 mm or more get one. `data.other_holes` names the rest that would take a screw: add those
      with `--hole REF`, once: a later run lays such a ring again unasked, until `--no-rings` or `--remove` takes it.
      Not a plated mounting hole with a pad as wide as the screw's head (KiCad's `MountingHole_3.2mm_M3_Pad`): with that
      pad on the ground net (`net` of the hole) the screw is grounded through the pad itself and needs no ring, and the
      pad fills the place of one (`no-via`, the pad as `cause`). A pad on no net joins no ground: give it the ground net.
      `data.rings_left_out` says why a hole has none, such as a track or a part too near.
    - A metal case screwed to rings of two grounds joins these grounds at the screws. `data.notes` says when that would
      happen: decide whether you want it (rule 9), else run it with `--no-rings`.
    - A point of a signal track further than 3 mm from every ground via gets one more via where there is room.
      `data.way_after` names the worst point left (`net`, `x`, `y`) and in `far_mm` how much track stays that far: no
      place for a via was found there. Move a part or a track there when the signal is a fast one, else leave it.
    - `no` means the result was worse than the board (`data.not_written`: more errors of any one type, open
      connections, or a ground pour in more pieces, a routed block that lost copper, a lock or a part) or the write
      was refused; the board is as it was. A board with a broken block group (`block:NAME`) is refused before anything is laid. A new via the filled
      pour does not hold is taken off again and named in `data.dropped`.
    - On a board that had DRC errors before, read `data.new_errors`, also after `yes` and also after
      `board redraw-tracks`, `board finish-tracks` and `board round-bends`: it names each error between items that had
      none, with both items and the type. A board is written with such errors when it had as many of that type before.
      A track drawn, moved, widened or bent anew is another item, so an old error of it is named again.
    - A second run changes nothing. Run it again after a part or a track moved. Before you route ground again, take the
      vias off with `kicad-skill board ground-vias BOARD --remove`: it leaves the vias that stay above and those that
      join a pour's pieces. Ground tracks a ring replaced do not come back.
14. Print the texts, then place the labels, both after the last change to the copper and before the checks. Whatever a
    person reads or operates is labelled with its function: the signal at every connector pin, the setting at every
    switch or jumper, the function of every pot, and what every LED shows (power present, fault). Skip the texts only on
    a board that has none of these. What finds no room beside its part goes into the table on the back. Write them to a
    file and run `kicad-skill board place-texts BOARD --texts FILE` (MCP `board_place_texts` with `board` and `texts`,
    the same object), then `kicad-skill board place-labels BOARD` (rule 30). No text ends up on a reference label, in
    either order of the two: a label in the way moves to another spot at its part (`data.moved_labels`), and when it has
    none the text takes another place. When neither has one, the name of a pin wins and the label is hidden, as the
    list below says; the text of a part or the table stays off that side, and `skipped` names it with the label. To get
    such a text printed, add the label's part to `hide` or make room for it, then run both commands again.

    ```json
    {
      "pins": [{"pad": "J1.1", "text": "+12-24V", "side": "both"}, {"pad": "J1.2", "text": "GND", "side": "both"}],
      "parts": [{"ref": "RV1", "text": "SPEED", "side": "any"}, {"ref": "D8", "text": "POWER", "side": "any"}],
      "table": {"side": "back", "groups": [{"name": "SW1", "rows": [["1 ON", "POT"], ["2 ON", "0-10V"]]}]},
      "hide": ["H1", "H2"]
    }
    ```

    - You choose the words and the side: `front`, `back`, `both` or `any` (the front first, the back when the front has
      no room); a table takes no `both`. The command chooses places, angles and one size for all, the smallest the
      board's rules allow. Every row of the table has the same number of cells.
    - Take each pin's word from its net, then compare `data.pins` (pad, net, text) with what you meant: the command
      does not judge the words.
    - Where a part has several pads of one number, give the position as well: `{"pad": "RV1.1", "at": [20.6, 2.3],
      "text": "CW", "side": "back"}` takes the nearest. The refusal lists the positions.
    - `no` means a text or the table found no room (`data.not_placed`: the reason, and whether the other side has room)
      or the write was refused. The other texts are printed. `labels` of such a text names the reference labels in its
      way. Shorten the text yourself, choose the other side, hide or move what is in the way, and run it again.
    - No text stands under a part, not under its own connector either: the fitted part would hide it. Where only such
      places are free, the reason says so and names the part; with side `any` the text goes to the other side instead.
      Do not print it there by hand.
    - A plug or cable hides what is printed between its connector and the board's edge. Such a place is taken only when
      no other is free, and `at_plug` marks the text: look whether it can be read with the plug in.
    - Every text stands nearer to its own pin or part than to any other part on that side. Where it cannot, it counts as
      without room. Text and label keep 0.6 of the letter height apart along a line, so they never read as one word.
    - The ground vias of step 13 lie under the texts too. Places are tried every 0.1 mm and the one with the fewest
      holes under the letters wins (`holes` of each text). A hole in the middle of a minus, a dot, a plus or a slash
      changes what the text says: such a place is taken only when no other is free, and `data.cut_signs` names the
      text. Move the via or the part, or choose the other side.
    - Everything printed is one KiCad group, `kicad_skill:texts`. Each run replaces all of it, so the file always holds
      every text; an empty object `{}` takes them off. `data.removed` lists each text the last run printed that the file
      does not name any more, and `skipped` counts them: put back into the file what went by mistake. Ungroup the texts
      in KiCad to keep them as your own: the command then never touches them, and prints beside them.
    - The name of a pin wins over a reference label: a person at the board needs the name, and the reference stays in
      the file, the netlist, the BOM and on the fabrication layer. Tell the user which labels went:
      `data.labels_hidden_for_names` gives each `label` with the `name` it went for, `skipped` says the same, and the
      answer stays `yes`. The label of the named part itself is never hidden, and with side `any` a place on the other
      side comes first. As few labels go as possible; that of a connector, jumper or switch (`J1`, `X1` on a
      terminal block, `JP1`, `SW1`) or of another part with a named pin goes only when no other label makes the room.
    - A label hidden by `hide` or for a name stays hidden: `place-texts`, `place-labels`, `place-auto` and `apply-moves`
      leave it so, also when there is room again. Only the run that hides a label for a name lists it in
      `labels_hidden_for_names`; the same file run again changes nothing. When you take that name out of the file, or
      it finds no place any more, every run lists the label in `data.labels_left_hidden` and in `skipped`: show it in
      KiCad. To get back one whose name is still printed, make room, show it in KiCad and run `place-texts`, then
      `place-labels`: it is hidden again only when a name still needs its place.
    - The board remembers which labels the command hid for a name: a hidden field of the part,
      `kicad_skill:label_hidden_for`. A label without it counts as hidden by the user and is never listed: one hidden
      in KiCad or by `hide`, and one whose field KiCad removed when it updated the board from the schematic. A field of
      that name with anything else in it than `PAD: TEXT (front)` or `(back)` is not the command's: it is not read and
      not changed.
    - A moved part or a renamed net can make a text false. `board move`, `board apply-moves`, `board apply-review`,
      `board place-auto`, `board align-parts` and `board rename-net` say so in `data.texts_note`; correct the file and
      run `place-texts`, then `place-labels`, again.
    - A text the board has of its own, not printed by `place-texts`, stays where it is when its part moves, and no
      command corrects it. After a move `data.texts_note` says how many there are and quotes the first three: look at
      all of them, and put one that names a part's function back at that part in KiCad.
    - Look at both sides on a render before you call the names readable.
15. Check and export, on the board as it will be ordered: `kicad-skill schematic check`, `drc`, `board pour-check`,
    `netlist same SCHEMATIC BOARD`, `fab export BOARD --positions` and `jlc` each answer `yes` with nothing in
    `skipped`. A change after this step starts the way again at the step that makes it.
