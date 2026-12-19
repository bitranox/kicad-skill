# PCB placement

The rules for placing parts on a board from code, who checks each rule, the facts to settle before the first
coordinate, and the order to place in. The sources behind each rule, their numbers and where they disagree are in
the project's `docs/research/2026-12-05-pcb-placement-rules.md`.

A placement is not judged by how it looks, nor by a placer's own score: it is judged by the checks below, by the
routed board, and by a person reading the rendered board.

## Who checks a rule

Each rule, or each part of a rule, ends with who handles it in kicad-skill today:

- **DRC**: `kicad-skill drc` (KiCad's own DRC) reports it, given the footprints' courtyards and the board's rules.
- **place-auto**: `kicad-skill board place-auto` (MCP `board_place_auto`) places each seed by it and lists, per
  seed, the parts it could not bring into line. On a board placed any other way it is a drawer rule.
- **route all**: `kicad-skill route all` lays the copper out that way. Nothing checks a board routed any other way.
- **pour-check**: `kicad-skill board pour-check BOARD` (MCP `board_pour_check`) answers whether each ground net is
  one piece of copper without its tracks: KiCad refills a copy with the ground tracks taken off and its DRC names
  the pour pieces only tracks joined. A pad outside every pour of its net is listed, never counted as a split.
- **lint**: `kicad-skill board problems BOARD` (MCP `board_problems`) reports it under the rule id named.
- **drawer**: nothing in kicad-skill checks it. A clean DRC says nothing about a drawer rule; measure it from the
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
- Which grounds exist and where they meet (rules 6 to 9), and the power lost in each hot part (rule 17).

## Rules

### Partitioning and signal flow

1. Place the blocks in signal-path order: input connector, protection, regulator, analog front end, converter or MCU,
   driver, output connector. Short paths and fewer crossings follow from the order. **drawer**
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

6. Prefer one unbroken ground plane and separate analog from digital by where the parts sit, not by cuts in the plane.
   A design that already has two grounds follows rules 8 and 9, and each ground's pour is unbroken in itself: no
   piece of it joined to the rest only by a track. **pour-check**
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

17. A power package sheds heat through the copper on its tab. Size it from the part's thermal resistance against
    copper area (a TO-252 with 2 oz copper: about 103 C/W on the minimum pad, 60 C/W at 194 mm2, 47 C/W at 645 mm2)
    and the power lost in it, and put thermal vias in and around the tab pad. Copper of the tab's net on the other
    layer, joined by those vias, counts toward the area. With 1 oz copper the figures are higher: use the part's own
    table. Vias across the rest of the board add little to cooling. **drawer**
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
    from behind screw terminals so the screws stay reachable. Put the analog input connector apart from the power
    input. **drawer**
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
    name those parts. **drawer**

### Assembly

26. Courtyards do not overlap. **DRC** (`courtyards_overlap`; `kicad_skill.check.courtyard_overlaps` in Python), which
    only sees a courtyard KiCad could join: an open or self-crossing one is its `malformed_courtyard`, and two outlines
    whose lines cross on one courtyard layer are **lint** `courtyard-drawing` (KiCad joins them silently and can lose
    area). Draw each courtyard as one closed outline.
27. All SMD parts on one side; THT parts on top. **drawer**
28. Parts of one kind face the same way, with polarity marks and pin 1 toward one direction; rows of like parts share
    an x or a y and an equal pitch. Do not force one rotation on every IC. Rule 12 wins for a decoupling capacitor: it
    faces its own pin. **drawer**
29. Keep the assembler's part-to-part spacing (JLCPCB: chip to chip 0.15 to 0.35 mm, chip to SOIC 0.4 mm, SOIC to SOIC
    0.5 mm, QFN to anything 1.0 mm). **drawer**

### Silkscreen

30. Every part's reference designator sits next to it: not under its body, not on pads or open vias, inside the board,
    readable from at most two directions; pin 1 and polarity marks stay visible after assembly. **DRC** for silk over
    copper and silk past the edge (`silk_over_copper`, `silk_edge_clearance`), **lint** for a label under a part, over a
    pad or nearer another part than its own (`reference-over-courtyard`, `reference-over-pad`,
    `reference-nearer-other`), **drawer** for the rest. `board place-auto` and `board apply-moves` place the labels by
    this rule; on any other board `kicad-skill board place-labels BOARD [--ref REF ...]` (MCP `board_place_labels` with
    `board` and `refs`) places every shown label, or only those of the named parts, the others kept clear of. It moves
    silkscreen text only, so it runs no DRC and refills no zone. It writes the labels that found a spot and names each
    one that found none in `data.unchanged`; that label stays where it was, and the command's answer is `no`. When no
    label moved, nothing is written (`data.not_written` says why).

## Placement workflow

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
   and run untangle again, or leave the part as it is.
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
   routes the moved parts once, so a part one call puts on another and a later call moves clear stops nothing. On
   either board, a part the list leaves where it does not fit is named in `data.misfits`, and nothing is stored.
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
   Then judge the routed board and the rendered board (`kicad-skill board move` and re-route only the nets a fix
   touches, see SKILL.md).
10. Repair what is still open by proposing moves and letting the tool judge them. Start from
    `kicad-skill board problems BOARD [--roles roles.toml] [--netlist BOARD.net]` (MCP `board_problems`, with
    `files: {roles, netlist}`; it never writes; the netlist's sheet paths name the blocks): every open problem,
    errors first, from KiCad's DRC, the lint above, the ground pads the fill leaves cut off and the parts outside their
    ground's pour, each with its place (`at`, mm) and the parts and pads there (`items`). To see what surrounds one
    problem, `kicad-skill board area BOARD --x X --y Y [--radius R] [--roles roles.toml] [--netlist BOARD.net]` (MCP
    `board_area` with `files: {roles, netlist}`; R in mm,
    default 8; it never writes) lists the parts whose courtyard reaches into the square of side 2R around it (courtyard
    centre and box, angle, locked, block, roles), the nets there with their pads, track segments, vias and zones, the
    board area no courtyard covers (`free_mm2`) and the lint findings in it. With `--render FILE.png` (MCP
    `board_area_render` with `output`) it also draws the window into that PNG, y pointing down as on the board, so look
    at it before you decide: front copper red, back copper blue, silkscreen yellow, courtyards magenta, holes white, a
    small magenta cross at (X, Y) in the middle. Then write the moves as a JSON list
    (`[{"reference": "U1", "rotate": 180}, {"reference": "R3", "shift": [0, -4]}]`; `rotate` turns the part
    counter-clockwise about its courtyard centre, then `shift` moves it in mm, y pointing down; an entry
    `{"block": "mcu", "rotate": 90, "shift": [0, 5]}` names a block as `board area` gives each part's, and
    `{"parts": ["U1", "R3"], ...}` lists two or more parts: the group turns as one piece about the centre of the box
    around all its courtyards, then shifts) and run
    `kicad-skill board apply-moves BOARD --moves FILE [--roles roles.toml] [--netlist BOARD.net]` (MCP
    `board_apply_moves` with `board` and `moves: {moves: [...], roles, netlist, keep}`). On the board it writes it places again the reference labels of the moved
    parts and of every part whose silkscreen label a moved part now covers (`data.labels`); the other labels stay
    where they are. A label it finds no legal spot for stays where it was and is named in `data.labels.unchanged`:
    move the part that covers it, then `board place-labels BOARD --ref REF` places that label again. To find where
    one part fits, `kicad-skill board nearest-fit BOARD REF --x X --y Y` (MCP `board_nearest_fit`; it never writes)
    gives the move that
    puts its courtyard centre on the free spot nearest (X, Y), at its own angle or a quarter turn, in the shape the list
    takes (`data.move`); free means what apply-moves accepts, the courtyard clear of every other, with no packing gap
    and no room kept for labels (rule 29's assembler spacing is yours to check). When no spot on the board is free at
    either angle, the answer is `no` and `data.move` is null. Only the part is fitted there; its caps are judged when
    the move is applied. Where the router
    found no good way, draw the tracks yourself:
    `kicad-skill board draw-routes BOARD --routes FILE [--roles roles.toml]` (MCP `board_draw_routes`) takes a JSON list
    of routes (`[{"net": "S", "width": 0.25, "legs": [{"layer": "F.Cu", "points": [[x, y], ...]}]}]`; each leg starts
    where the one before ends, on another layer, with a via there), bends every corner into an arc (3 x the width unless
    `radius` says otherwise, shrunk to half of each straight beside it; a corner that then cannot hold half the width is
    refused), takes the net's tracks off first with `"replace": true` (its vias stay), and is judged and kept like a set
    of moves. To let the router do it your way instead,
    `kicad-skill board steer-routes BOARD --steer FILE [--roles roles.toml]` (MCP `board_steer_routes` with `board` and
    `steer: {passes, keepouts, keep_away, roles, keep}`) takes a JSON object: `passes`, router runs in order, each
    `{"nets": ["S"], "layers": ["B.Cu"], "width": 0.4}` (`layers` and `width` may be left out: all copper layers, the
    board's net classes; its nets' copper is undone first unless `"reroute": false`, and a ground net needs false),
    `keepouts`, rectangles `{"x0": .., "y0": .., "x1": .., "y1": ..}` (mm, y down) no routed copper of the passes may
    reach, and `keep_away`, a list of `{"first": [...], "second": [...], "gap": 0.5}`, which the router keeps where it
    can (a cost, not a wall). `data.runs` lists every router run and `data.entered` any keep-out its copper reached
    anyway (such a result is not kept, unless `keep` is `always`); otherwise it is judged and kept like a set of moves.
    The moves apply in list order, and the fit is judged once, after the last, so an earlier move may clear the spot a
    later one needs. A part's decoupling and bulk caps (as the roles name them) go with it as one rigid group, turned
    about the part's courtyard centre, unless the move sets `"caps_along": false`; they count as moved parts in
    everything below. A block entry takes each member's caps along the same way, a part it names twice moves once, and a
    list names at most 256 parts; a block the board does not have refuses the proposal as bad input
    (`the board has no block 'middle'; its blocks are left, right`). A move naming a missing or locked part, a locked
    cap of its group included, refuses the whole proposal as bad input, and nothing is applied. A proposal leaving any
    moved part off the board or on another part is refused before routing (`data.misfits`). Otherwise every moved part
    is routed again on a copy, the ground pours drawn anew, and the result is compared with the board as it was on
    unconnected items, then DRC errors, then parts left off their ground's pour (`outside_pour`), then narrowed grounds,
    then copper cost (`data.before`, `data.after`). Only a strictly better result is written, back to BOARD through
    the write guard: the answer is `yes` and `data.kept` true exactly when it was written; a tie is not written (`--keep always`, MCP `keep: "always"`, writes any result). Better
    is not clean: read `data.after` for what is still open. Check each proposal against the rules above before sending
    it, the parts the enclosure fixes included: the tool judges connectivity and the score, not the drawer rules.
    `kicad-skill board place-auto BOARD ... --repair-llm` (MCP `place.repair_llm`) does this step without you, once,
    on the board it chose, and only when `board problems` lists an error there: it starts Claude Code headless (the
    `claude` command, installed and logged in; place-auto refuses before placing anything when it is missing) in a
    folder holding a copy of the board, the roles file, the netlist (passed to `board problems`, `board area` and
    `board apply-moves`) and this page, with this step's tools and a budget of 6 writing
    calls; Bash is fenced to the six board commands and their `--help`, and writing to the folder's `proposals/`. `--llm-model` names the
    model (default `opus`), `--llm-max-usd 3` caps what the run may spend in US dollars (default: `[llm] max_usd` in the
    configuration). The run stops at that cap or after an hour; what its commands kept by then is judged all the
    same. An agent that ends with an error and made no writing call (a `claude` not logged in) fails the repair:
    `data.llm.failed` says why, and place-auto ends with an error after writing the chosen seed without the repair. The agent's board is taken only
    when it scores better than the chosen seed by the key above and every pad keeps its net; `data.llm` reports
    whether it ran (`ran`, and `errors_before` when it did not), each writing call with its verdict (`writes`),
    `before` and `after`, whether its board was taken (`kept`), in `refused` the pads whose net changed when a better
    board was not taken, and under `run` how the agent's run went: every call it made (`calls`, each with its `tool`,
    `target` and whether it `failed`), the denied calls (`denials`), `cost_usd`, `turns`, `timed_out`, and what
    stopped it (`subtype`, `is_error`, `stopped_at_cap`, `max_usd`).
    `kicad-skill board review-placement` (step 8) takes a routed board too: each list of moves is then judged as
    `board apply-moves` judges it, and `board apply-review` writes the result once you have looked.
11. Finish the tracks, after the repairs and before the round bends: commit the board, then run
    `kicad-skill board finish-tracks BOARD` (MCP `board_finish_tracks` with `board`). KiCad refills the zones and
    checks the result of each change below before it is kept.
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
      counts as supply when it is not ground (a name holding `GND` or starting with `VSS`) and a pin on it is typed as
      power (`power_in` or `power_out`: a regulator's input or output, an IC's supply pin); on an IC with no typed pin,
      its pins on supply-like net names (`+5V`, `VCC`, `VIN`) count, and `data.notes` says so.
    - The power entry chain (rule 16) widens too, with no option: the nets between a supply net and an edge connector,
      through fuses, diodes, inductors and ferrite beads (references `F`, `D`, `L`, `FB`) whose pads sit on exactly two
      nets, neither of them ground. An edge connector is a `J` or `P` part whose footprint takes a wire or cable from
      outside (a terminal block, a JST socket), never a pin header, pin socket, IDC box header or test point. A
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
      the write was. A written board carries the refilled zones.
    - Run it once: where room is left, a second run widens the widened tracks again, up to twice their new width and
      the ceiling, which breaks the limit of twice the routed width (on one board a second run changed nothing,
      on another it took a 0.6 mm track to 3.0 mm in three runs). To route a net again afterwards, go back to the board
      committed before this step (`git checkout COMMIT -- BOARD`, which drops every change made to the board since),
      route there, and run this step again.
12. Make the bends round, as the last change to the copper: commit the board, then run
    `kicad-skill board round-bends BOARD` (MCP `board_round_bends` with `board`). Every corner of the tracks, 45 and 90
    degrees or any other angle, becomes an arc where one fits, and one arc replaces a whole straight-diagonal-straight
    bend where that fits. Run it after the repairs and before the final checks and `fab export`: a net routed again
    later, a moved part's nets included, has the router's angular corners again, so run it once more after that.
    - A corner no arc fits is skipped on its own; the others are still rounded. KiCad then refills and checks the
      whole result. When that has more unconnected items or DRC errors than the board had, nothing is written at all,
      the answer is `no`, `data.not_written` says why and `data.after.errors_by_type` names the kind of error. A written
      board carries the refilled zones.
    - The answer `yes` means written, or no angular corner found; it does not mean none is left. `no` also comes when
      there are corners and none could be rounded. With either, read `data.left`: each corner that stayed angular, with
      `net`, `layer`, `x`, `y`, `turn` and `reason`. Two kinds are not listed: a branch where three tracks meet (look
      at those on a render) and a bend covered by its own pad or via, which needs nothing.
    - `no arc keeps clear of what lies beside it`: move what stands in the corner (step 10), or redraw the whole net
      with `board draw-routes`, `"replace": true`, along a way with more room.
    - `a straight beside it is too short`: redraw the net the same way, with a straight of at least the track width on
      both sides of a 90 degree corner.
    - `the two tracks differ in width`: redraw the net in one width.

    A redraw or a move made only for a round corner scores no better on a clean board, so give `draw-routes` or
    `apply-moves` `--keep always` and check `data.after` yourself: still 0 unconnected and 0 DRC errors. Then commit and
    run `board round-bends` again.
