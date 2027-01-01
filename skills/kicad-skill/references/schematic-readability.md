# Schematic readability

The rules a schematic drawn from code follows so a person can follow the circuit, who checks each rule, how to draw a
sheet or a design of several sheets from code, how to change a generated drawing with a change list and let Claude
Code review it, and the procedure to turn a netlist-style schematic (every pin on its own net label) into a readable
one without changing a single connection.

KiCad does not care how a schematic looks; people do. A sheet where every pin ends in a label is electrically correct
and unreadable. The goal is a page where each functional block is drawn as a circuit and only the connections between
blocks use labels. The sources behind these rules, and where they disagree, are in the project's
`docs/research/2026-12-04-schematic-rules.md`. The rules on which parts to choose (switches, connectors, capacitors)
and the checklist to go through before a sheet is shown are in the skill's `references/design-rules.md`: read that
page first when you work with the skill. A review that has this page only goes by the rules below.

## Who checks a rule

Each rule ends with who handles it in kicad-skill today:

- **refused**: the `Sheet` or `Layout` call raises at once (`ValueError`, `KeyError`, `LookupError`, `OverlapError`).
- **problems()**: `sheet.problems()` (or `design.problems()`) reports it, and `write()` refuses while any problem is
  listed.
- **lint()** `rule-id` (severity): `sheet.lint()` (or `design.lint()`) reports it as a `Finding` with that rule id and
  severity (`error`, `warning` or `info`). Lint never blocks `write()`: fix each finding of any severity, or accept it
  and name the reason when you report the sheet.
- **Layout**: the named `Layout` helper places parts so the rule holds. Parts placed by hand with `place()` get no such
  help, and lint checks what a helper drew like anything else.
- **built in**: `Sheet` does it on its own, or has no call that could break it.
- **ERC**: only KiCad's ERC reports it (step 4 of "Restructuring a netlist-style schematic").
- **drawer**: nothing in kicad-skill checks it. An empty `problems()`, an empty `lint()` and a clean ERC say nothing
  about a drawer rule; check each one by eye on the rendered sheet before showing it.

A part's value and a net's name come from the netlist; `Sheet` only shows them. Rules about names and values are
applied where the netlist is made (SKiDL, or the schematic being restructured).

## Rules

### Sheets and blocks

1. One sheet per function (power, MCU, each analog front end, interfaces), analog and digital functions on separate
   sheets, and a root sheet that shows how the sheets connect: a `Schematic` with one `design.new_sheet()` per
   function, each put on the root with `design.add_sheet()` (see "Drawing a design from code"). **drawer** for the
   split; **problems()** for a sheet pin without its hierarchical label or the reverse, and for a part placed on two
   sheets or on none.
2. A4 on every sheet, the same size on all sheets of a design: `paper="A4"`, the default of `Sheet`, `Schematic` and
   `new_sheet`. **drawer** for the size; `position_on_page()` and `notes()` refuse a sheet whose paper is not one of
   A5, A4, A3, A2, A1 (`ValueError`), and `position_on_page()` refuses frames that do not fit above the title block. A
   function too large for A4 is split over two sheets (two `new_sheet()`s of one `Schematic`); the page stays A4.
3. One block per function: power input with protection; regulator; MCU with its decoupling, crystal and reset;
   programming header; each analog front end; each output driver; LEDs and buttons. Each block sits in a dashed frame
   with its title, with blank space between blocks. **drawer** for the split; **Layout** `frame(title)` draws the frame
   around everything that `Layout` drew (`sheet.frame(top_left, bottom_right, title)` by hand). A wire drawn with
   `sheet.wire` is not counted and can stick out of the frame: draw hand-made branches and bends between placed parts
   with `layout.wire(*points)`.
4. Signal flows left to right: inputs left, outputs right. Supply at the top, ground at the bottom. A feedback path is
   the one run that may go right to left. **Layout** `chain()`: series parts left to right on one line, each turned so
   its pin on the incoming net faces left, columns hanging down to a ground bus below the block; every helper draws a
   supply symbol above and a ground symbol below its pin. **lint()** `flow-direction` (info): an output pin right of
   an input pin it drives on the same net (a feedback path shows up here too). **drawer** for the rest.
5. Decoupling capacitors sit at the supply pin they serve, wired: the smallest capacitor (the 100 nF) nearest the pin,
   then the bulk capacitor, each wired to ground, on a regulator's input and output alike, so the drawing says which
   connection must be shortest on the board; every supply pin gets its own, the pins taken in pin order. For a
   multi-unit part they sit at the unit that holds the supply pins (`place(ref, at, unit=n)`). Never grouped in a corner
   or on another sheet. **Layout** `decouple(ref, pin, caps)`: each capacitor wired to the pin, smallest capacitance
   nearest, each to its own ground symbol. **Layout** `chain()`: among the single capacitors hung after a part
   (`hang("C3", "C4")`), the smallest is drawn nearest the part driving the net when that part's pin there is a power
   pin (a regulator's OUT), else nearest the next part when its pin is (a regulator's IN); other columns (a diode
   `"D2"`, a series `("R1", "D3")`) keep their places, a capacitor whose value it cannot read goes farthest out, and
   `hang(..., keep_order=True)` keeps the order given. **lint()** `decoupling-distance`: the pins a capacitor `C<n>`
   between a ground net (a name holding `GND` or starting with `VSS`, or `0V`) and another net serves are the pins on that net,
   on the same sheet, that are a `power_in` pin of any IC (any reference `U<n>`) or a `power_out` pin of any part (a
   regulator's output). A capacitor joined to one of them by wires passes whatever the wire's length; one reached only
   through a label or a power symbol, whose non-ground pin lies farther than 12.7 mm in a straight line from the nearest
   of them, is a warning ("wire it to the pin or keep it within 12.7 mm"; `lint(decoupling_distance=...)` sets the limit
   in mm); one on a rail with no such pin on the sheet is an info. **lint()** `decoupling-order` (warning): a capacitor
   nearer the served pin than a smaller one serving the same pin ("draw the smallest capacitor nearest the pin it
   serves"); each capacitor serves the served pin on its net nearest to it, distances in a straight line from its
   non-ground pin, and a value it cannot read is not compared (RKM and plain notation are read: `100n`, `4u7`,
   `47u/50V`, `0.1uF`). **drawer** for a capacitor on every supply pin.
6. A pull-up sits above the line it pulls, a pull-down below it. Series resistors and RC filters sit at the pin or
   label they belong to, wired. **Layout** `pull(ref, at)`: above when the resistor's rail pin is a supply, below when
   it is a ground; each on a stub of its own from the line. A pair that pulls one point both ways (two clamp diodes to
   the supply and to ground) stands in one column, one above and one below the line, both from one junction on the
   line, so it reads as one pair: a cross with its dot, which rule 13 allows. That junction is not the point where the
   incoming net's label sits (rule 16): the label stands on its own stub, the pair a step further along the line.
   With the default `gap`, `layout.edge_label(net, (2 * GRID, y), "left")` draws the label at x 0 on a stub from x
   `2 * GRID`; draw the line on from there with `layout.wire((2 * GRID, y), (12 * GRID, y))`, then
   `layout.pull("D6", (6 * GRID, y))` and `layout.pull("D5", (6 * GRID, y))`.
   **drawer** for series parts and filters.
7. Design intent is written on the sheet: divider ratios and the voltage they set, the shunt voltage at full current,
   LED current, switch and solder-bridge settings and the mode each gives, why a value or a part was chosen (heat and
   lifetime included), every ERC warning that stays. Settings are made with DIP switches, not jumpers. They go in the
   notes area left of the title block: `sheet.notes("Notes", [...])`. **drawer** for the content; `notes()` refuses text
   that does not fit there (`ValueError`). Write an active-low name in a note as plain words ("the reset pin"), not with
   KiCad's overbar markup: KiCad draws the bar in the gap between the note's lines, where it reads as an underline of
   the line above.
8. The title block: `Sheet` writes the sheet title (`title=...`) and nothing else. Revision, date and author are filled
   in KiCad (File > Page Settings). **drawer**.

### Wires and junctions

9. Every connection point on the 1.27 mm grid. **refused**: `place`, `wire`, `label`, `hierarchical_label`, `power`,
   `power_flag`, `no_connect` and every `Layout` helper that takes a point raise `ValueError` for a point off the
   grid.
10. Wires only horizontal or vertical. **built in**: `sheet.wire(a, b, first="h")` adds one corner between two points
    not in line, so no diagonal is drawn.
11. A junction dot at every T and at every four-way junction, and none at a crossing. **built in**: `Sheet` adds a
    dot wherever wire ends and pins, a power symbol's pin included, make three or more connections (the last drop of
    a chain's ground bus, the bus and the ground symbol's own wire), or a wire ends on the middle of another; a label
    does not count, and wires that only cross do not connect and get no dot.
12. No hop-over arcs. **built in**: `Sheet` has no arc, so a crossing is two straight wires without a dot. Keep
    crossings few by mirroring, turning or moving a part. **lint()** `crossings` (info): one finding per crossing,
    with its position. The `Layout` helpers keep clear of parts and text, not of wires, so a crossing a helper draws
    shows up only here: read the info findings too.
13. At most four connections at one point: a T, or a cross with its dot (two lines joining, a clamp pair on a line);
    never five or more, which no reader can follow. Split such a point into two junctions at least one grid step
    apart. **lint()** `crowded-junction` (error): more than four wire ends, wires passing through (two each), pins and
    power symbols at one point. Nothing else reports it: five wires ending at one point give an empty `problems()`, a
    junction dot, and no ERC violation with `--severity-all` (KiCad 10.0.8).
14. No wire runs through a pin or a part's body, and no wire end is left loose. **problems()**: "pin ... lies on the
    middle of a wire", "wire end ... is connected to nothing". **lint()** `wire-through-body` (error): a wire entering
    a part's body outline or a sheet symbol's box, or touching a pin's line anywhere but its end. A wire that leaves
    a pin straight outward is not reported when the part's graphics beside the pin (an LED's light arrows) reach past
    its end.
    Parts never touch: a piece of wire leads out of every pin, and where it meets other wires the junction, with its
    dot, sits on the wire, never on the pin. So no pin ends on another part's pin, and no two wires leave one pin (a
    jumper's common pins joined by one wire through the middle pin: lead each pin out to a line beside them instead).
    Otherwise the reader cannot tell where one part ends and the next begins, nor see the connection point. **Layout**:
    every helper leads a stub out of each pin it wires. **lint()** `pin-needs-wire` (warning): a pin on another
    part's pin, or a pin two or more wires leave.
15. A wire never joins two nets, and a net on one sheet is one connected piece. **problems()**.

### Labels and power symbols

16. Inside a block, wires; labels only between blocks and between sheets. Feedback dividers, gate networks, switching
    loops and filter chains are wired, never drawn as pairs of labels. **drawer**: a sheet where every pin ends in a
    label passes `problems()` and `lint()`.
    - On one sheet: local labels (`sheet.label(name, at)`), at the block edge on a short wire, not at the pin. An MCU or
      connector pin whose net goes to another block carries its label at the end of a stub of its own; group these
      labels by function along the pin side. A part that belongs to an MCU pin on the same sheet (its reset pull-up, a
      status LED and its resistor, a mode switch) is wired to that pin: a reader takes two parts joined only by a label
      for unconnected. Lead the wire out of the pin and around the pins between, on the side away from them: the top
      pin's part above the MCU, the bottom pin's below it, a part on a middle pin out on that pin's own line. A header
      whose pins share several nets with the MCU (an ISP header: MISO, MOSI, SCK, RESET) may stay joined by local
      labels, one on each of those nets at the MCU, where wiring it would cross the other pins. **Layout**
      `edge_label(net, at, hierarchical=False)` draws the stub and the label. **lint()** `label-anchor` (warning): a
      hierarchical label on the middle of a wire, or a local label on the middle of a vertical wire, instead of a wire
      end, pin or sheet pin.
    - A local label that names a line drawn between parts, and whose name also joins labels elsewhere on the sheet
      (the MCU's reset line to its pull-up, which the ISP header's RESET label joins), sits on that line itself: on
      the middle of a horizontal wire, clear of pins, junctions and bends, its text above the line like a name, with
      no wire of its own. A stub off the line to a label reads as a branch to a part that is not there. Draw the line
      through that point as one wire. **Layout** `line_label(net, at)`; `chain()` puts the label of a net leaving
      the chain on its line. **lint()** `label-on-stub` (warning): a local label at the free end of a stub whose
      other end joins a line.
    - A hierarchical label, and a local label on a pin or wire end that the sheet wires to nothing else (an ISP
      header's pins, joined only by their names), stand at the free end of a wire of their own: never on a pin,
      never on a junction, and never where two wires meet (a bend, or a line between two parts), since the label is
      itself a connection and the reader sees a junction there. Lead a stub out of the pin and put the label at its
      end. A hierarchical label's arrow touching a part reads as part of the name: `AIN_SEL` on the joint of two
      clamp diodes read as "AIN_SELD". **Layout**: `edge_label` draws the stub, and a wire a later call draws onto a
      label or power symbol the same `Layout` placed is refused (`ValueError`: "join the line beside it").
      **lint()** `label-needs-wire` (warning): a label or power symbol on a pin or where two or more wires meet.
    - A net's name inside a block, where a wire already carries the connection (the source lines running into a
      jumper drawn on the same sheet), is plain text just above the line, never a label: a label is a connection
      point, and on a stub of its own it reads as a branch to nothing. **Layout** `annotate(name, at)`
      (`sheet.annotate` by hand), and `chain(..., fit=Fit(names="annotation"))` for the nets a chain would label because
      they have pins outside it. **drawer**: an annotation joins no net, so `problems()` and lint do not read it,
      and a wire drawn through it later is not reported.
    - Between the sheets of a design: hierarchical labels (`sheet.hierarchical_label(name, at, shape=...)`, or
      **Layout** `edge_label(net, at)`, hierarchical by default). **lint()** `hierarchical-label-once` (warning): a
      hierarchical label whose name no sheet pin and no other label carries. Global labels are not drawn.
    - A label reads level: rotation 0 or 180. **Layout** `edge_label` draws the label at the end of a stub running
      up or down at rotation 0; the stub still leaves the pin the way the pin faces. **lint()** `text-not-level`
      (warning): a label at 90 or 270.
    - A local label's text sits above its wire, a hierarchical label's is centred on it. On pins 2.54 mm apart, a
      local label on the pin below a hierarchical one reaches up into it; `edge_label` refuses that when it drew both
      (`OverlapError`), and lint reports it as `label-spacing` (next bullet but one). Start the hierarchical label past
      the end of the local label's text, on a longer stub drawn with `layout.wire`: `8 * GRID` clears a three-letter
      name, and `text_width(name)` gives a longer one's length in mm. A stub end is no pin, so name the label's shape
      (`edge_label` would take `"passive"` and put the sheet pin on the left edge). **drawer**.

      ```python
      layout.edge_label("LED", u2["7"], hierarchical=False)  # stays on the sheet
      end = (u2["6"][0] + 8 * GRID, u2["6"][1])  # past the end of the local label's text
      layout.wire(u2["6"], end)
      layout.edge_label("PWM_OUT", end, "right", shape="bidirectional")  # leaves the sheet; U2 pin 6 is bidirectional
      ```
    - A label's text stands clear of its connection point: a hierarchical label's name starts a visible gap past its
      flag, so the flag never reads as a letter (`AIN_SEL` 0.19 mm behind its flag reads as "DAIN_SEL"). KiCad sets
      that gap, and the height of a local label's text above its wire, with one project setting, the label offset
      ratio (Schematic Setup > Formatting; `schematic.drawing.text_offset_ratio` in the `.kicad_pro`), as a fraction
      of the text size: 0.15 by default, a 0.19 mm gap. **built in**: `Sheet.write` and `Schematic.write` set it to
      0.5 (`LABEL_OFFSET_RATIO`, a 0.64 mm gap) in the `.kicad_pro` named like the sheet or the design's root beside
      it, keeping every other setting, and create a minimal one when there is none: KiCad and kicad-cli read the
      ratio only from the project named like the schematic they open, and draw with 0.15 without it. Lint and the
      `Layout` helpers measure label text at that ratio.
    - Lines whose local labels stack stand at least 5.08 mm apart (`LABEL_LINE_SPACING`): at the 0.5 ratio a local
      label's text rises half its size off its wire, so on lines 2.54 mm apart it sits nearer the line above than its
      own and reads as that line's name. Header pins 2.54 mm apart that are joined only by their labels (an ISP
      header) are the common case: lead each pin out on its stub and bend it to a line of its own, the lines 5.08 mm
      apart, the labels at their ends in one column. **Layout**: each local label claims the height its text rises to,
      so `edge_label` refuses a second label on the next pin 2.54 mm away (`OverlapError`). **lint()** `label-spacing`
      (warning): a local label with a level wire or label less than 5.08 mm above its own line, over its text; a line
      below it, one beside its text and its own line are not reported.
17. A label carries its net's name from the netlist. **problems()**: "label ... sits on net ...". A net that continues
    on another sheet carries a label on this one: **problems()** ("net ... continues off this sheet but carries no
    label here"). A label that leads nowhere is reported like KiCad's `label_dangling`: **problems()** ("label ...
    reaches no pin" for a local label whose net reaches no pin on its sheet, "hierarchical label ... connects to
    nothing").
18. Never give a label the name of a power net: it joins that net and confuses the reader. **drawer**.
19. Rails and grounds use power symbols, not labels: `sheet.power("GND", at)`, supplies pointing up, ground pointing
    down. `rotation=0`, the default, draws the stock symbols that way: a supply points up, a ground down. A rail made
    inside a block (the regulator's output) gets a power symbol at that output. **refused** for a name the KiCad
    `power` library does not have (`LookupError`); **Layout**: every helper draws power symbols at rotation 0 and
    `chain()` puts a rail's symbol after the part that drives it; **lint()** `power-orientation` (warning): a power
    symbol at a rotation other than 0 (`PWR_FLAG` excepted). A power symbol, like a hierarchical label (rule 16), stands at the free
    end of a wire of its own, never on a pin or a junction: a chain's ground symbol hangs on a stub below the bus's
    last corner, a decoupled supply pin's symbol on a stub above the corner its capacitors' wire leaves from.
    **lint()** `label-needs-wire` (warning). A `PWR_FLAG` names no net and stands the same way: `sheet.power_flag(at)`
    draws a wire of its own, 2.54 mm from `at` toward the flag's graphic, and puts the flag at its free end, so `at`
    may be a bend, a tee or the middle of a line (the sheet draws the junction dot there) and the flag never sits on
    one. A wire that would run into a part's body, over a pin or along the line itself is refused, the message naming
    the rotation that clears it, and so is one off a label's, hierarchical label's or power symbol's point, which it
    would leave where two or more wires meet: flag the line beside the label instead; a move or turn of what the wire leaves takes the wire and the flag along. **lint()**
    `label-needs-wire` (warning) for a flag on a pin, a bend or a tee; `power-near-body` (warning): a power symbol's or
    `PWR_FLAG`'s graphic closer than 2.54 mm to a part's body, where it reads as that part's (one on a pin of that
    part is `label-needs-wire`'s finding alone).
20. Every unused pin gets a no-connect flag (`sheet.no_connect(u3["7"])`). **problems()** for a flag on no pin or on a
    connected pin; **ERC** (`pin_not_connected`) for a missing flag, since `problems()` accepts a pin the netlist
    leaves open.
21. A rail that enters through a connector gets a `PWR_FLAG` (`sheet.power_flag(at)`): only a power-output pin drives a
    rail for ERC, and a connector's passive pin does not, so without the flag ERC reports `power_pin_not_driven` there.
    **Layout** `chain(..., flags=True)` puts a flag on each net of the line, its ground bus included, that holds a power
    input and no power output, each on a wire of its own one `gap` off the line (use it on the sheet where the rail
    enters; off by default). **problems()** for a flag
    that touches nothing or sits on the middle of a wire; **ERC** for a missing one. The finished sheet has 0 ERC
    errors.
22. Each unit of a part is placed once. **problems()** for a unit placed twice, and for a part on two sheets or on
    none of a design; **refused** for a reference the netlist lacks (`KeyError`) or a unit the symbol lacks
    (`ValueError`).

### Names and values

23. Net names say the function and the interface, in upper case: `SPI1_MOSI`, `ADC_IN`, `PWM_OUT`, `ISP_SCK`; never a
    pin number, never an automatic name on a net that leaves a block, no near-duplicates (`SPI_CLK` beside
    `SPI1_CLK`). **lint()** `net-name-case` (error): two names among the netlist's nets, the labels and the power
    symbols that differ only by case. **drawer** for the rest.
24. Active-low signals carry KiCad's overbar: `~{RESET}`, `~{CS}`; not an `n` prefix or an `_N` suffix, which reads as
    the negative half of a differential pair (`USB_P` / `USB_N`). **drawer**.
25. Rail names as the KiCad `power` library spells them, with the unit as the decimal point: `+5V`, `+3V3`, `+1V8`,
    `+24V`; not `+3.3V`. **refused** for a name the library lacks: the stock library has no `3V3` symbol, and
    `sheet.power("3V3", at)` raises `LookupError` ("no symbol '3V3' in library 'power'"); **drawer** for choosing
    `+3V3` over `+3.3V`, which the library also has.
26. Use one ground, `GND`, for the whole design, analog parts included: the analog parts are grouped on the board, not
    given a ground of their own. Split the grounds only when the user asks for it. A design that splits grounds names
    each domain, instead of `GND`, with the library's symbols `GNDA` (analog), `GNDD` (digital) and `GNDPWR` (power),
    and joins them at exactly one point, drawn as a net tie (`Device:NetTie_2`, a part of the netlist placed with
    `place()` or `Layout.part()` like any other) with a note saying why there. `GNDA` and `GNDD` are KiCad's names for
    the analog and digital grounds that most guides call `AGND` and `DGND`. **refused** for `AGND`, `DGND` and `PGND`:
    the stock library has no such symbols, and `sheet.power("AGND", at)` raises `LookupError` ("no symbol 'AGND' in
    library 'power'"); **problems()** for a wire drawn from one ground to another ("a wire joins nets ..."); **drawer**
    for one tie and its note. KiCad's ERC does not follow a net tie: a `PWR_FLAG` on one ground does not drive the
    other, and ERC reports `power_pin_not_driven` on the other ground's power symbols. Put a `sheet.power_flag(at)` on
    the ground the connector's flag does not reach, on that ground's line at the tie (`at`: a bend or the middle of the
    wire from the tie's pin; the flag stands on its own wire off it, never on the power symbol's stub). **ERC** for a
    missing flag.
27. Values in RKM notation (IEC 60062): `4k7`, `10k`, `100n`, `2R2`, `1M`. A rating only where it matters: `47u/50V`,
    the 1 % tolerance of a divider resistor. RKM covers resistance and capacitance; a fuse's value is its current
    rating (`0.5A`). **drawer**.
28. Reference and value stay next to their part, never over a wire, another part or other text: choose the side with
    `place(..., fields="right" | "left" | "above" | "below" | "corner" | "auto")`; `"corner"` puts the reference above
    the top-right corner of the part's body (its graphics, pins left out) and the value below the bottom-right one,
    the left corners where a pin line runs through the text there, and past the pins' ends only where pins block
    both corners; `"above"` and `"below"` stack both lines off the body's top or bottom edge, centred, else from its
    right or left edge where a pin leaves that side, and past the pins' ends only where pins block all three spots;
    `"auto"`, the default, puts both beside an upright part and the reference above and the value
    below a lying one. **built in**: the text reads level whatever the
    part's rotation, in 1.27 mm characters; **refused** for an unknown side; **Layout**: a helper puts the text on a
    side the part's pins do not use, or `"corner"` for a part with pins on all four sides, and refuses
    (`OverlapError`) text that would cover something it placed before;
    **lint()** `field-distance` (warning): a reference or value whose text stands more than 5.08 mm from its own body,
    or nearer another part's body than its own;
    **lint()** `text-overlap` (warning): reference or value text over other text, a part's body (its own too), a wire, a label
    or a power symbol, and a wire through a label's text other than the label's own line (a ground drop running down
    through a column of header labels). The netlist's other fields reach the sheet as hidden properties (`LCSC`, MPN and the like; the
    `Datasheet` field when the netlist has one), so a BOM KiCad takes from the sheet keeps them. Part selection: see
    `fab-jlcpcb.md`.

### Alignment

These make a block read as a grid. Each holds only where it adds no crossing: an alignment that needs a crossing
is skipped, not forced. The helpers do not apply them, and `lint()` does not report them.

29. Ground and supply symbols of neighbouring groups stand at one height. Where a part's ground pin ends higher than
    the ground symbol of the group beside it, run its wire down to that height and put the symbol there; the same for
    supplies upward. Within one group, give the parts that end at different heights one level the same way (a shunt
    regulator's anode level with the capacitor next to it: place it with `ByPin(anode, (x, capacitor_bottom))`).
    Take the height from the group that hangs lowest, a signal route counted too: when a pull-up's line loops below
    the IC, the block's lowest line is that loop, and the ground row stands at its height rather than just under the
    IC, so the grounds form the block's bottom edge. One that would cross a wire or land on a part to reach it stays
    where it is. A decoupling capacitor takes part too: it stays at its supply pin (rule 5) and only its ground wire
    runs on down to the level. **Layout** `power_pin(ref, pin, level=y)` and `chain(..., fit=Fit(ground_y=y))` put
    the symbol (a chain's: the one under its ground bus, which runs one `gap` above it) at that height, `decouple(..., ground_level=y)` each capacitor's ground symbol, and
    refuse one nearer the part than its own stub would end (`ValueError`);
    **drawer** for choosing the height.

    ```python
    divider = layout.chain(["R2", hang("R3")], start=start, ground="GND")
    layout.power_pin("J2", "3", level=divider.ground_symbol[1])  # the connector's return, level with R3's symbol
    ```
30. Where signals enter and leave, they line up. The hierarchical labels leaving one side of a block end in one
    column: end the shorter lines where the longest one ends (`layout.rail(net, start, (right, y))`, then
    `edge_label` from there). Local labels of lines running side by side stand in one column, and the input
    connectors and parts on the left edge have their pin ends in one column (place each by its signal pin:
    `layout.part(ref, ByPin(pin, (x, y)))`). **drawer**.
31. Groups stacked in one block share columns: a part of the lower group stands under the part of the upper group
    with the same role, a resistor under a resistor, a capacitor under a capacitor, an IC under the series part
    before it. Give both groups the same x for each column instead of spacing each group on its own. Parts that are
    alternatives for one input (an on-board trimmer and the terminal for a panel pot, where one of them is fitted)
    stand in one column, one above the other, with their supply symbols in one column and their ground symbols in
    one column: route the pins of the one whose pins point elsewhere out to that column. The power symbols of stacked
    groups follow their parts into the shared columns, and the connectors and jumpers of one block (its interfaces
    to the outside and its settings) stand in one column at the block's edge. That column is the block's rightmost
    part column when one exists below or above: a chain's output connector stands over the last part of the row
    under it, and the line stretches to it. **Layout** `chain(..., fit=Fit(end_x=x))` puts the chain's last series
    part with its line pin at `x`; **drawer** for choosing the column.
32. Two wires that enter one part from above and from below (a line coming down to a jumper's top pin and another
    coming up to its bottom pin) run in one column. The wire to the middle pin between them stays clear, since the
    two stop at their own pins. **drawer**.
33. Spacing is even. Where the sheet has room, the columns of a group stand at one pitch, the groups of a block are
    the same distance apart, and the rows of stacked groups too, in both directions; a cramped corner beside an
    empty half of the frame reads as an afterthought. Spread the parts over the room the frame has instead of
    packing them at the left and top. The same holds between unrelated items: a wire, label or flag that keeps only
    the minimum distance from a symbol it does not join, while the room beside is free, moves out to the block's
    pitch. **drawer**.
34. A block's frame keeps a clear margin to the page border above it and to the title block below it, about 7 mm
    or more on A4 (a frame 2 mm from both reads as squeezed onto the page). `position_on_page()` shares out whatever
    height the frames leave and refuses only frames that do not fit at all, so a tall block comes out with a few mm
    on each side and no refusal. When a margin is that small while the block has empty space inside (a row standing a
    full pitch below a group that hangs nothing), close the inner gaps first, the space under each group then even
    (rule 33), and redraw; only a block that is still tight goes to a second sheet (rule 2). **lint()**
    `frame-margin` (warning): the frames stand less than 6.35 mm below the page border or above the title block, on a
    sheet whose paper is known; **drawer** for the margins of a sheet drawn without frames.

## Drawing a design from code

`kicad_skill.schematic` draws from the board's netlist: each part's reference, value, footprint, fields and symbol come
from the netlist and the installed KiCad symbol libraries. `Schematic` is a root sheet with child sheets; `Sheet` is one
sheet; `Layout(sheet)` places parts on a sheet by role, so the script gives one point per block (a chain's `start`, an
anchor part's position) and every other position in the block follows. Sheet boxes on the root, and anything drawn by
hand with a `Sheet` call (`no_connect`, `power_flag`), still get their points from the script. `Part.sheetpath` holds
the sheet path the netlist puts a part on (`"/power1/"`: SKiDL writes each `Group` there, KiCad each sheet; `""` when
the netlist gives none), so a script can pick one block's parts (`netlist = read_netlist(path)`):
`[p.ref for p in netlist.parts.values() if p.sheetpath == "/power1/"]`. `Layout(sheet, gap=...)` sets the length of
every stub and the clearance between neighbouring items (default `2 * GRID`, 2.54 mm; `GRID` is 1.27 mm); `gap=4 * GRID`
leaves the room of a hand-drawn sheet (`GRID` from `kicad_skill.schematic`).

1. `design = Schematic(netlist, project=..., title=...)`, then one `design.new_sheet(title=...)` per function.
2. Per sheet, `layout = Layout(sheet)` and the helpers below; where a net leaves the sheet, a hierarchical label
   (`edge_label`). `layout.frame(title)`, then `sheet.position_on_page()` last.
3. `design.add_sheet(child, name=..., file=..., at=...)` draws the child's sheet symbol on the root, one sheet pin per
   hierarchical label the child has at that moment, so draw the labels first (`shape="input"` and `"passive"` on the
   left edge; `"output"`, `"bidirectional"` and `"tri_state"` on the right). `edge_label` takes the shape from the
   electrical type of the pin in its library symbol (`input`, `bidirectional` and `tri_state` give their own shape,
   `output` and `power_out` give `"output"`, every other type and a point that is no pin `"passive"`), so an output's
   sheet pin lands on the right edge; pass `shape=` only to override it. It returns the box: `box["PWM_OUT"]` is that
   sheet pin's point; wire it on `design.root`. A sheet whose block shares only power nets with the others (a power
   supply) has no hierarchical labels and its box no pins: power symbols are global, so `+5V` on one sheet is `+5V` on
   every sheet, and `problems()` and ERC accept the box without pins.
4. `design.problems()` must be `[]`: fix every line.
5. `design.lint()`: fix each finding, or accept it and name the reason in your report. Findings name their sheet
   (`root sheet: `, `sheet <name>: `, `design: `).
6. `design.write(path)` writes the root file and one file per sheet beside it, and sets the label offset ratio in the
   `.kicad_pro` named like the root (rule 16), all through the write guard. A missing folder is created once the guard
   allows the write. A `sheet-changes.json` beside the root is applied first ("Changing a generated drawing" below).
7. Look at every sheet, and check the drawer rules there: `kicad-cli sch export pdf -o board.pdf sheets/board.kicad_sch`
   (one page per sheet), then `pdftoppm -png -r 100 board.pdf board` and read each PNG. Then prove the connections
   (step 4 of "Restructuring a netlist-style schematic").

```python
from pathlib import Path

from kicad_skill.schematic import Layout, Schematic, hang, read_netlist

design = Schematic(read_netlist(Path("board.net")), project="board", title="PWM controller")

power = design.new_sheet(title="Power supply")
layout = Layout(power)
line = layout.chain(  # J1 -> F1 -> D1 -> U1 left to right; the hang() columns drop to one ground bus
    ["J1", "F1", "D1", hang("D2", "C1", "C2"), "U1", hang("C3", "C4", ("R1", "D3"))],
    start=(0.0, 0.0),
    flags=True,  # VIN and GND enter through J1: a PWR_FLAG on each, listed in line.flags
)
layout.frame("Power supply")
power.position_on_page()

mcu = design.new_sheet(title="MCU")
layout = Layout(mcu)
u2 = layout.part("U2", (0.0, 0.0))
layout.decouple("U2", "VCC", ["C5", "C6"], side="left")  # 100n nearest the pin, then 4u7
layout.power_pin("U2", "GND")
layout.pull("R4", u2["5"])  # to +5V: drawn above the line
layout.pull("R5", u2["1"])  # to GND: drawn below it
layout.edge_label("PWM_OUT", u2["6"])  # leaves the sheet; PB1 is bidirectional: sheet pin on the right
for pin in ("2", "3", "7"):
    mcu.no_connect(u2[pin])
layout.frame("MCU")
mcu.position_on_page()

design.add_sheet(power, name="power", file="power.kicad_sch", at=(25.4, 25.4))
box = design.add_sheet(mcu, name="mcu", file="mcu.kicad_sch", at=(76.2, 25.4))
root = Layout(design.root)
j2 = root.part("J2", (152.4, 30.48), facing={"1": "left"})
design.root.wire(box["PWM_OUT"], j2["1"])
root.power_pin("J2", "2")

assert design.problems() == [], design.problems()
for finding in design.lint():  # fix each one, or accept it with a reason
    print(finding.rule, finding.severity, finding.message)
design.write(Path("sheets/board.kicad_sch"))  # board, power and mcu .kicad_sch
```

The `Layout` helpers (`help(Layout)` has every argument):

| Helper | Draws |
|---|---|
| `chain(items, start=, ground="GND", flags=False, fit=None)` | series parts left to right from `start`; a `hang(...)` after a part hangs upright columns (`"C1"`, or a series `("R1", "D3")`) from its output net, the single capacitors among them smallest nearest the part they decouple (rule 5; `hang(..., keep_order=True)` keeps the order given); ground pins drop to one ground bus, whose ground symbol hangs on its own stub under its last column (`fit=Fit(ground_y=y)` puts that symbol at height `y` and the bus one `gap` above it, rule 29; `fit=Fit(end_x=x)` puts the last series part's line pin at `x`, rule 31); `flags=True` adds a `PWR_FLAG` on each net of the line, its ground bus included, that holds a power input and no power output; returns a `Line` (`parts`, `rails`, `ground`: the bus, `ground_symbol`: where its symbol sits, and `flags`: the points where a flag went); a net with pins outside the chain gets a label on the line itself, or with `fit=Fit(names="annotation")` (its other pins wired on this sheet) its name as text just above the line |
| `rail(net, start, end)`, `shunt(refs, x=, top=, bottom=)` | a horizontal wire ending in its power symbol or a label; upright parts between two such `Rail`s |
| `decouple(ref, pin, caps, side="right")` | capacitors beside a supply pin toward `side`, each wired to the pin, smallest capacitance nearest, each to its own ground symbol |
| `pull(ref, at)` | a resistor from the line at `at` up to its supply, or down to its ground |
| `part(ref, at, facing={pin: side}, unit=1)`, `pins(ref, side)` | an anchor part (or one unit of it) turned so the named pins face the named sides (without `facing` it keeps its library orientation), its symbol origin at `at`, or with `at=ByPin(pin, point)` that pin's end at `point` (`ByPin("K", (50.8, 30.48))`: a TL431's cathode on a line; `pin` a number or a unique pin name as a string, `KeyError` otherwise; `ByPin` from `kicad_skill.schematic`); the pin numbers facing a side |
| `line_label(net, at)` | a local label on the middle of a horizontal wire, its text above the line, no stub: the name of a line between parts that also joins labels of that name elsewhere; its room is claimed like a part's |
| `annotate(value, at)` | free text from `at` to the right that names and never connects (a net's name where a wire carries the connection); its room is claimed like a part's |
| `wire(*points)` | a wire through the points, counted in the room `frame()` encloses: draw hand-made branches and bends with it, not with `sheet.wire` |
| `edge_label(net, at, side=None, hierarchical=True, shape=None)` | a stub from a pin or wire end (`side=None`: the way that pin faces), ending in a hierarchical label (`shape=None`: from the pin's electrical type, `passive` for a point that is no pin) or a local one; the label reads level |
| `power_pin(ref, pin, around=None, level=None)`, `frame(title)` | a pin to its net's power symbol on a stub, returning where the symbol sits, first one step outward from a pin facing left or right (`ValueError` when the net has none, or when the pin faces away from its symbol, a supply pin facing down or a ground pin facing up: turn the part with `part(..., facing=)`, or pass `around="left"` or `"right"` to run the wire out past the part's body, pins and text on that side to a symbol the right way up there, for a gate whose input and output must stay left and right); `level=y` puts the symbol at that height (rule 29); a dashed frame around everything the layout drew |

The netlist decides which pin of a part faces where, so polarity follows the board: a diode's cathode and an
electrolytic's + face the net the netlist puts them on. A pin faces the way its line points, from the body to its tip,
whatever graphics reach past the tip (an LED's light arrows). Each unit of a multi-unit part is measured on its own, so
a gate takes the room of its own graphics, not that of the unit with the power pins. Every helper refuses a point off
the grid (`ValueError`) and a part, text or symbol that would cover something the same `Layout` placed before
(`OverlapError`). They do not keep clear of wires: a helper's wire may cross a wire drawn before (lint `crossings`,
info) and a part may land on one (lint `wire-through-body`, error), so read every lint finding, info included.

A one-sheet design uses `Sheet` alone, placed by hand or with a `Layout`:

```python
from pathlib import Path

from kicad_skill.schematic import Sheet, read_netlist

sheet = Sheet(read_netlist(Path("board.net")), project="board", title="Output capacitor")
c4 = sheet.place("C4", (50.8, 50.8))  # rotation 0: pin 1 up, pin 2 down
sheet.wire(c4["1"], (50.8, 45.72))
sheet.power("+5V", (50.8, 45.72))
sheet.wire(c4["2"], (50.8, 55.88))
sheet.power("GND", (50.8, 55.88))
sheet.frame((40.64, 35.56), (63.5, 63.5), "Output")
sheet.position_on_page()
print(sheet.problems())  # []
print([(f.rule, f.severity) for f in sheet.lint()])  # [('decoupling-distance', 'info')]: no pin on +5V it serves
sheet.write(Path("output.kicad_sch"))  # raises SheetError while problems() is not empty
```

- `place(ref, at, orient=Orientation(rotation, mirror), unit=1, fields="auto")` returns the placed pins;
  `c4["1"]` (or a pin name, `u2["VCC"]`) is that pin's sheet position. Rotation is 0, 90, 180 or 270 degrees
  counterclockwise; `mirror` is KiCad's left-right flip, applied after the turn. Do not compute pin positions by hand.
- `wire(*points, first="h")`, `label(name, at, rotation=0)`, `power(name, at, rotation=0)`,
  `hierarchical_label(name, at, shape="input", rotation=0)` and `frame(top_left, bottom_right, title)` add drawing
  items.
- `no_connect(at)` puts a no-connect flag on the pin at `at` (`u3["7"]`); the netlist must leave that pin open (in no
  net, or alone in its net).
- `power_flag(at, rotation=0, stub=FLAG_STUB)` puts KiCad's `power:PWR_FLAG` on a wire `stub` mm long (2.54 by
  default) that leaves `at`, a point of the rail, toward the flag's graphic, and returns where the flag stands;
  `stub=0` puts it on `at` itself, which must then be a wire end, a pin, a label or a power symbol. The flag names no
  net. A wire that would run into a body, over a pin or along the line at `at` raises `ValueError` naming the
  rotation that clears it; with a `stub`, a label, hierarchical label or power symbol at `at` raises `ValueError`
  too (`power flag at (38.1, 50.8): the label IN stands there, and the flag's wire would leave it where two or more
  wires meet; put the flag on the line beside it`). Use it, never `power("PWR_FLAG", at)`: `power()` names a net after its symbol.
- `notes(title, lines)` writes text in the area left of the title block, below the drawing.
- `position_on_page()` moves the whole drawing above the title block, centred, on the grid; call it after drawing.
- `problems()` lists every way the drawing disagrees with the netlist: a wire joining two nets; a net drawn in two
  pieces; a net that continues off the sheet with no label here; a pin left unconnected that the netlist connects (a
  pin the netlist leaves open is no problem); a pin on the middle of a wire; a label naming the wrong net; a local label
  whose net reaches no pin; a hierarchical label that connects to nothing; a part placed twice; a loose wire end; a
  no-connect flag on no pin or on a connected pin; a power flag that touches nothing or sits on the middle of a wire;
  a sheet pin not wired, on the middle of a wire, or on the wrong net. `design.problems()` runs it on every sheet and
  adds: sheet pins against the child's hierarchical labels in both directions, a part on two sheets or on none, and
  the connections of all sheets together (sheet pins followed, power symbols global) against the netlist.
- `lint(decoupling_distance=12.7)` returns `Finding(rule, severity, message, at)` records; `RULES` lists the rule ids
  in report order.
- `write(path, force=False)` writes through the write guard and raises `SheetError` with every problem while the list is
  not empty. An unchanged file is left untouched; a changed one is refused while KiCad has it open, or while it holds
  uncommitted changes, staged or not, and `force` is not set (`WriteRefusedError`). A file outside git or untracked gets
  a `<file>.bak` copy before it is replaced, so a project that draws its sheets from code lists `*.bak` in its
  `.gitignore`. A missing folder is created once the guard allows the write. `design.write` checks every file before it
  writes any, and a lock on the root refuses a change to any sheet. Both also set the label offset ratio in the
  `.kicad_pro` named like the sheet or root beside it (rule 16), cleared and written with the sheets, creating a minimal
  one when there is none; a project file that is not KiCad's JSON is refused (`ValueError`) and nothing is written. The
  returned paths are the sheets only.

What the builder does not do yet: global labels; more than two levels (the root and the sheets on it); the KiCad 10
file format (it writes version 20250114, the KiCad 9 form, which KiCad 10 reads and upgrades when it saves the sheet).

## Changing a generated drawing: the change list and the schematic review

A generator draws its design the same way on every run, so an edit made in KiCad to a sheet it writes is lost at the
next run. A change on top of the generator's drawing goes into a change list instead, `sheet-changes.json` beside the
root sheet: `design.write` (a `Schematic`) applies it to a copy of the design before it writes, on every run, and
nothing in the generator changes. `Sheet.write` (one sheet, no root) reads no list, and while a review runs the
generator it refuses (`SheetWriteInReviewError`): a generator to be reviewed writes a `Schematic`, even of one sheet.
`kicad-skill schematic review`
lets Claude Code propose such a list, and `kicad-skill schematic apply-review` writes it (below).

The file is one JSON object, its entries applied in order, each to the drawing the entries before it left:

```json
{"changes": [
  {"kind": "move", "sheet": "mcu.kicad_sch", "ref": "R2", "unit": 1, "from": [76.2, 50.8], "dx": 2.54, "dy": 0},
  {"kind": "label", "sheet": "top.kicad_sch", "net": "MID", "from": [63.5, 50.8], "dx": 2.54, "dy": 0},
  {"kind": "turn", "sheet": "mcu.kicad_sch", "ref": "R8", "unit": 1, "from": [101.6, 76.2], "angle": 90},
  {"kind": "block", "sheet": "mcu.kicad_sch", "block": "mcu", "from": [114.3, 88.9], "dx": 0, "dy": 5.08},
  {"kind": "block", "sheet": "mcu.kicad_sch", "parts": ["R7", "D7"], "from": [152.4, 50.8], "angle": 180},
  {"kind": "field", "sheet": "out.kicad_sch", "ref": "U3", "field": "value", "from": [152.4, 83.82], "dx": -2.54, "dy": 0},
  {"kind": "flag", "sheet": "mcu.kicad_sch", "from": [113.03, 105.41], "dx": -2.54, "dy": 0}
]}
```

| `kind`  | Changes                                                                                 | `from`                |
|---------|-----------------------------------------------------------------------------------------|-----------------------|
| `move`  | unit `unit` (default 1) of part `ref`, shifted by `dx`, `dy` mm (y down)                | the symbol's origin   |
| `label` | the label, hierarchical label or power symbol showing `net`, shifted by `dx`, `dy`      | its connection point  |
| `turn`  | unit `unit` of part `ref`, turned counterclockwise about its origin by `angle`          | the symbol's origin   |
| `block` | the units of block `block`, or of the parts in `parts`, turned by `angle`, then shifted | the block's centre    |
| `field` | the `reference` or `value` text (`field`) of unit `unit` of part `ref`, shifted         | the symbol's origin   |
| `flag`  | the `PWR_FLAG`: where its own wire leaves its line, slid along that line by `dx`, `dy`  | where the flag stands |

A turn's `angle` is 90, 180 or 270, and the origin stays where it is. A block entry gives exactly one of `block`, a
netlist block named as the board side names it (`mcu` for SKiDL's `/mcu1/`), and `parts`, at most 64 references; it
turns by `angle` (0, the default, 90, 180 or 270) about its centre, then shifts by `dx`, `dy` (default 0). Its centre
is the centre of the box around the members' symbol bodies (their outlines, pins left out), snapped to the nearest
1.27 mm grid point.

`sheet` is a sheet's bare file name, the root's own file for the root sheet. `from` is where the symbol, label, block
or flag sits when its entry comes: where the generator draws it, unless an earlier entry of the list moved it, so a
turn or a text move listed after a move of its unit names in `from` where that move put the origin, and a flag an
earlier move, turn or block entry carried names where it stands after that entry. Every coordinate and shift lies on the
1.27 mm grid, within +-1000 mm. The list is read as untrusted input and refused as a whole (`InputError`, every problem
named) before anything is drawn: a file over 2 MiB, more than 65536 JSON values, more than 256 entries, an unknown
`kind` or key, a name over 256 characters or holding a control character, a `sheet` that is a path, a number off the
grid, out of range, a boolean or a string, a block entry with both or neither of `block` and `parts`, or a part listed
twice. For example:

```text
InputError: .../sheet-changes.json: changes.0.move.sheet: Value error, must be a sheet's bare file name ending in .kicad_sch, not a path; changes.0.move.from.1: Value error, must lie on the 1.27 mm grid; changes.0.move.dx: Value error, must lie on the 1.27 mm grid
```

What each kind does:

- **move**: the wire ends on the symbol's pins go along; a wire left diagonal gets one corner (the one keeping the
  wire's direction from its fixed end tried first, at most 16 combinations an entry), and the labels, power symbols,
  power flags and no-connect flags on its pins move with it.
- **label**: one on a wire's middle (a tee included) may only slide along that wire, its ends included, and no wire
  changes; one anywhere else (a wire end, a stub end, a pin) takes the point it sits on along, as a symbol's pin does.
- **turn**: never dragged. The part's wires are deleted up to their far points, the symbol turned, and each pin routed
  back on the grid. It is kept only when the drawing stays as readable: connections unchanged, no lint error and no
  wire crossing added, no stretch of wire added running 1.27 mm beside another, and the wires it draws shorter than
  1.5 times the wires it deleted or else the lint strictly lower (fewer errors, else as many and fewer warnings, else
  as many of both and fewer crossings): a longer route is worth it only when it makes the sheet cleaner. A part with
  more than 6 wired pins is not turned. All turns of one list share one route search budget of 10,000,000 steps
  (about 53 s of searching), so a list's routing time is bounded whatever it holds; a turn that needs a step more is
  refused.
- **field**: only the text moves, no wire and no connection; the shift stays with the unit, so a later move or turn
  of the symbol carries it along, and so does the corner of the body the text stood at: a pin line a later entry
  moves there never sends the text to the other corner. It is refused when the text then lies over something or away
  from its part, as the lint's `text-overlap` and `field-distance` see it, or over a pin's line (`field-over-pin`).
  Any later entry, of any kind, that would leave a moved text so is refused for it, with the same reason (`it would
  spoil the moved text of U3 unit 1: U3 text '74AHCT1G125' at (58.42, 59.055) lies over the line of pin R1.1`).
- **flag**: the wire is drawn again from the new point toward the flag's graphic, as long as before, and the flag
  stands at its end; a flag drawn on its line itself (`power_flag(at, stub=0)`) gets a wire of its own, 2.54 mm long,
  even with `dx` and `dy` 0. Refused when two or more flags stand at its point (`flags-share-point`), when the new
  point is on no wire through the old one, when the flag then stands closer than 2.54 mm to a part's body (the lint's
  `power-near-body`), when the flag and its wire leave a frame they sat in or the drawing area (`left-frame`), and by
  the move checks (`wire-overlap`, `wire-on-wire`, `connections-changed`).
- **block**: the wires that join only members, with the labels and flags on them, move rigidly with the members, and
  so does a frame holding every member and no other unit, with the free texts in it. The wires to other parts are
  dragged for a move and deleted and routed again for a turn, which is refused when more than 6 member pins are on
  such wires.

Each entry ends one of three ways, listed in the receipt:

- **applied**: drawn.
- **stale**: the entry names a sheet, part, unit, label or block that is not where it says (the generator draws it
  elsewhere now, or it does not exist). Nothing is drawn, the entry is skipped with a warning
  (`.../sheet-changes.json: entry 0 (move of R2 unit 1 on top.kicad_sch) is stale and skipped: R2 unit 1 sits at
  (76.2, 50.8), not at (78.74, 50.8)`), and the write goes on. A block's warning says where its centre is: `block
  R1+R2 on top.kicad_sch is centred at (63.5, 50.8), not at (0, 0)`.
- **refused**: the change would damage the drawing; the sheet is put back as it was before the entry, and the later
  entries still run. The reasons:

| Reason                | The entry would                                                                                                                                                                                                                                                      |
|-----------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `connections-changed` | add a `problems()` line the drawing before it did not have: the connections no longer match the netlist                                                                                                                                                              |
| `body-overlap`        | put the symbol's (or the block's) body on another one                                                                                                                                                                                                                |
| `wire-overlap`        | leave two wires on one stretch                                                                                                                                                                                                                                       |
| `wire-on-wire`        | put a wire's end on another wire's middle                                                                                                                                                                                                                            |
| `diagonal`            | leave a wire drawn at an angle                                                                                                                                                                                                                                       |
| `left-frame`          | take the symbol, or a flag with its wire, out of the frame it sat in (one outside every frame: out of the page's drawing area)                                                                                                                                       |
| `off-wire-label`      | move a label on a wire's middle off that wire                                                                                                                                                                                                                        |
| `no-clean-corners`    | need corners, and no corner choice passes the checks above (the detail names the first choice's reason)                                                                                                                                                              |
| `turn-too-many-pins`  | turn a part with more than 6 wired pins (a block: more than 6 member pins on wires to other parts)                                                                                                                                                                   |
| `no-route`            | turn a part one of whose pins finds no route back                                                                                                                                                                                                                    |
| `turn-new-lint-error` | add a lint error                                                                                                                                                                                                                                                     |
| `turn-new-crossing`   | add a wire crossing                                                                                                                                                                                                                                                  |
| `turn-too-long`       | draw 1.5 times the wire it deleted or more and leave the lint no lower (`it draws 33.02 mm of wire for 17.78 mm deleted, 1.86 times as long; at 1.5 times or more a turn must lower the lint (errors, warnings, crossings), which went from (0, 0, 0) to (0, 1, 0)`) |
| `turn-parallel-run`   | add a stretch of wire running 1.27 mm beside another                                                                                                                                                                                                                 |
| `field-overlap`       | leave a part's text over other text, a part's body (its own too), a power symbol, a label or a wire (`U3 '74AHCT1G125' overlaps the body of R10`)                                                                                                                    |
| `field-far`           | leave a part's text more than 5.08 mm from its own body, or nearer another part's body than its own                                                                                                                                                                  |
| `field-over-pin`      | leave a part's text over a pin's line, its own part's or another's (the drawer sets a corner text off every pin line where a corner is clear; Layout keeps every text off them)                                                                                      |
| `off-line-flag`       | slide a flag's wire off its line: the new point is on no wire through the old one                                                                                                                                                                                    |
| `flag-near-body`      | leave a flag's graphic closer than 2.54 mm to a part's body                                                                                                                                                                                                          |
| `flags-share-point`   | slide a flag where two or more flags stand on one point (each would need its own wire; the entry names only the point)                                                                                                                                               |
| `route-budget-spent`  | need a route search step after the list's turns used up their budget (with a budget of 10 steps: `the turns of one list may take 10 route search steps; the entries before this one took 0 and this turn needed more`)                                               |

A refused entry stops a real write: `design.write` raises `ChangeListError`, writes no sheet, and writes the receipt
beside the root:

```text
ChangeListError: design/sheet-changes.json: 1 entry refused, no sheet written: entry 0 (move of R2 unit 1 on top.kicad_sch) wire-overlap: wires (54.61, 50.8)-(97.79, 50.8) and (88.9, 50.8)-(105.41, 50.8) lie on one stretch. Remove it from design/sheet-changes.json and write again; design/drag-receipt.json lists every entry
```

**The receipt.** Every write that read a list writes `drag-receipt.json` beside the root it wrote: `protocol` (1),
`kicad_skill` (the version that wrote it), `applied`, `stale` and `refused` (each entry with its `index` in the list,
the `entry`, the `reason` of a refused one and a `detail`), `lint_before` and `lint_after` (the design's lint errors,
warnings and crossings without and with the list), and `written` (the sheet files written). A write without a list
writes none and leaves an old receipt alone.

**Two environment variables are the review judge's**, not a generator's: `KICAD_SKILL_SHEET_CHANGES` names a list to
apply instead of the one beside the root, and `KICAD_SKILL_DESIGN_OUT` an existing folder every file is written into
instead of beside the root (the root's file name kept, its `.kicad_pro` made from the real one beside the root, so
ERC reads the same settings). Under `KICAD_SKILL_DESIGN_OUT` a refused entry is put back and listed, the rest is
written, and a receipt is written even when no list was named or found. A variable set but empty is refused
(`ValueError: KICAD_SKILL_DESIGN_OUT is set but empty; unset it or name a path`).

### The schematic review

The review needs `claude` (logged in) and `kicad-cli`, and a generator: a program that draws the design with
`kicad_skill` and calls `design.write(ROOT)`, importing a `kicad_skill` that applies change lists (this version or
newer). The board's netlist is the oracle every judged drawing must reproduce.

1. `kicad-skill schematic review ROOT [--netlist BOARD.net] [--llm-model M] [--llm-max-usd USD] GENERATOR...`, from
   the folder the generator is run from: `GENERATOR...` is its command line as you would type it there, split by your
   shell (`--` before it when one of its arguments starts with `-`), its words held to the same rule as the file's
   below. `--netlist` defaults to `<root>.net` beside
   ROOT. The MCP tool `schematic_review` takes `root` and `review: {netlist, llm_model, llm_max_usd}` and no
   generator: it runs only the one named by `schematic-generator.json` beside ROOT, committed with the project,
   `{"argv": ["python", "attiny/schematic.py", "smd"], "workdir": "../.."}` (`argv` the program and its arguments,
   run without a shell, at most 64 words of 1 to 4096 characters with no control character; `workdir` read against
   the file's folder, default `.`; the file at most 64 KiB). Without that file the tool is refused
   (`GeneratorFileMissingError: no .../schematic-generator.json: the MCP tool runs only the generator that file
   names; commit one beside the root sheet, such as ...`), so an MCP client can run no program the project did not
   name. The root, the netlist, the generator's program, `claude` and `kicad-cli` are checked before anything runs
   (`GeneratorMissingError: the generator nosuchgen is not on PATH; name it with its path`). A bare program name
   such as `python` is looked up on `PATH` without kicad-skill's own environment (the venv or uvx archive it runs
   from), and the generator runs with that `PATH`, so the name means what it means in your shell; a name found only
   there is refused, saying so: name such a program with its path (`.venv/bin/python`).
2. The generator runs first with the list approved so far (the `sheet-changes.json` beside ROOT, if any) into a
   temporary folder: that drawing's key is the one to beat. Each generator run is stopped at 300 s, its whole process
   tree killed. A generator whose `kicad_skill` ignores `KICAD_SKILL_DESIGN_OUT` writes no receipt there and is refused
   (`ReceiptMissingError: the generator wrote no drag-receipt.json into ...: its kicad_skill does not apply a change
   list (update the kicad_skill the generator imports), or the generator writes with Sheet.write, which applies none
   (a review needs a design written with Schematic.write)`); a run during which a sheet, project, list or receipt
   beside ROOT changes is refused naming the files (`RealFolderWrittenError`), whether the generator wrote them (its
   kicad_skill ignores the folder, or an older one let `Sheet.write` write the real sheet) or another program did
   meanwhile. A generator that writes with `Sheet.write` fails while the judge runs it (`SheetWriteInReviewError`, in
   the end of its output). A receipt of another protocol, or one that does not
   read, is refused naming both kicad_skill versions when they differ (`ReceiptProtocolError: the generator's
   drag-receipt.json speaks protocol 2, this kicad_skill reads 1 (written by kicad_skill 0.0.1-other, this judge runs
   kicad_skill 0.5.0): use the same kicad_skill for the generator and the review`). When the approved drawing joins
   other pins than the netlist, the review stops here, before the agent starts, since every list would be judged
   against that netlist (`NetlistDiffersError: the approved drawing of .../top.kicad_sch joins other pins than the
   netlist .../top.net: update the board's netlist from the schematic, or name the right one with --netlist`).
3. Claude Code works in a folder of its own on read-only copies of that drawing (and a PDF of it), with this page and
   the approved list as `proposals/changes.json`. It may run `kicad-skill schematic judge-changes`, `kicad-skill
   schematic check` and `--help`, and write only under `proposals/`. Each list it makes is judged by `schematic
   judge-changes` merged with the approved one (an approved entry stays unless the list holds an entry for the same
   thing, which replaces it; `data.restored` names those kept): the generator runs with it, the sheets it writes must
   join the board's netlist's pins (kicad-cli's netlist), and the key is counted, lowest best: entries refused or
   stale (plus one when the pins differ from the netlist), ERC errors, lint errors, lint warnings, crossings. Only a
   strictly better list whose sheets join the netlist's pins is kept; calls run in parallel compare under a lock, so
   a worse list judged last never replaces a better one kept meanwhile. The judge refuses to run in a folder at or under
   `proposals/` beside a `schematic-setup.json` (`ProposalsWorkspaceError`), so the agent cannot judge with a setup it
   wrote there.
4. The list its judge kept last is judged again by the review itself, reading the judge's journal as a stream and
   taking the kept list with the lowest key, whatever order overlapping calls journaled in; a kept list with two
   entries of one key is passed over for the best one without. When it makes the drawing better and joins
   the netlist's pins, a folder `<root>.review-<YYYYmmdd-HHMMSS>/` is written beside ROOT and the answer is `yes`
   (`data.proposal`): `changes.json` (the whole list), `report.json` (the keys before and after, every input's sha256,
   the generator's setup, the agent's run), the judged sheets under `judged/`, and `before.pdf` and `after.pdf`. The
   sheets themselves are never written. Otherwise the answer is `no` and nothing is written. An agent that ends with an
   error before any judged list is an error (exit 2), as is a review whose every judged list ended in an error; the run
   stops at its cost cap (`--llm-max-usd`, default `[llm] max_usd`) or at its timeout (3600 s) and proposes what it
   reached.
5. Look at both PDFs. Delete from `changes.json` an entry you do not want, or change it.
6. `kicad-skill schematic apply-review FOLDER [--force] [--] GENERATOR...` (MCP `schematic_apply_review` with
   `proposal`, `accept`, `force`) runs only the generator you name: GENERATOR is the command the review ran, given
   again from the folder it ran in (the MCP tool reads `schematic-generator.json` beside ROOT and refuses without it).
   It must equal the command `report.json` stores, its program made absolute as the review made it, else
   `GeneratorDiffersError` names both and nothing runs. It merges `changes.json` into the `sheet-changes.json` beside ROOT by key: the approved entries whose key
   `changes.json` lacks come first, in their order, then `changes.json` whole in its own order, each entry replacing
   the approved one of its key (a turn listed after a move of its unit stays after it). The keys: a move and a turn
   each by sheet, part and unit (so a part has at most one of each), a label by sheet, net and `from`, a block by
   sheet and name, or sheet and its parts in any order. A list with two entries of one key is refused (`InputError:
   changes.json holds two entries for the move of R2 unit 1 on top.kicad_sch (entries 0 and 1); apply-review replaces
   entries by what they move, so keep one of them`). With the entries as the review wrote them and a merge that
   changes none of them, the judged sheets, their project, the merged list and the receipt are written as they are
   (`step: written`, answer `yes`), once the generator, run again with the list they were judged with, writes the
   same files byte for byte (`data.reproduced: true`). When it no longer does (a module the generator imports was
   edited since the review, say), or when the only refusals the stored key counts are stale entries, the list is
   judged again as below instead. A generator must draw the same files for the same inputs: when that judge's run
   of the same list writes other files again, nothing is written or stored (`step: not-reproducible`,
   `data.unreproduced` names the files); make the generator deterministic (a set iterated, a time or a random
   number drawn) and review again. Otherwise the call runs the generator with the merged list and judges it again;
   entries the generator finds stale are dropped (`data.stale`) and the rest judged once more. When nothing is
   refused and it ends better than the drawing as approved, the result is stored in the folder (`rejudged/`, `step:
   rejudged`, answer `no`); then `kicad-skill schematic apply-review FOLDER --accept GENERATOR...` writes it (refused if
   `changes.json` changed again). Otherwise `step` is `refused` or `not-better` and nothing is stored. A sheet, the
   root's project, the list beside ROOT, the netlist or a file the generator's command names that changed since the
   review, or a sheet, project or list added beside ROOT, refuses it (`step: inputs-changed`, `data.changed` names
   them); KiCad's autosave copy of a sheet (`_autosave-top.kicad_sch`, written while the sheet is open) is no sheet
   and changes nothing. Every file goes through the write guard, `sheet-changes.json` included: a tracked one with uncommitted
   changes needs `--force`.
7. Commit `sheet-changes.json` with the generator: the next generator run draws the same result.

## Restructuring a netlist-style schematic

1. Baseline.
   - Keep the old schematic (it is in git; otherwise copy it).
   - Export its netlist: `kicad-cli sch export netlist -o before.net old.kicad_sch`. This netlist is the truth the new
     drawing must reproduce, and the input `Sheet` reads.
2. Plan the blocks from the netlist and the design notes: which parts belong together, and which nets cross blocks
   (only those keep labels). Write the plan (blocks, sheets, page areas, signal flow) and show it to the user before
   drawing anything.
3. Draw one block at a time in code, as above. Run `problems()` and `lint()` after each block; fix every problem, and
   fix or accept every finding, before the next.
4. Prove that nothing changed electrically. `Sheet`'s own check is not the proof; KiCad's netlist is.
   - `kicad-cli sch export netlist -o after.net new.kicad_sch` (for a design, name the root file: the export and the
     ERC below cover every sheet)
   - Compare the joined pin groups of both netlists, net names ignored:

     ```python
     from pathlib import Path

     from kicad_skill.schematic import read_netlist


     def joined(path: str) -> set[frozenset[tuple[str, str]]]:
         return {pins for pins in read_netlist(Path(path)).nets.values() if len(pins) > 1}


     assert joined("before.net") == joined("after.net")
     ```

   - `kicad-cli sch erc --format json --severity-all --exit-code-violations -o erc.json new.kicad_sch`: 0 errors;
     every remaining warning explained. When footprints come from a library in the project's own `fp-lib-table`,
     keep the `.kicad_pro` beside the root schematic: kicad-cli reads that table only then, and without it ERC
     reports `footprint_link_issues` for every such part.
   - Render it (step 7 of "Drawing a design from code") and check the drawer rules. The user opens the sheet, checks
     it, and runs Update PCB from Schematic (F8). The board must show no changes except, at most, net names.
5. Repeat per block. Small steps keep each diff reviewable.

## Rules when touching schematic files

- KiCad must be closed while a schematic is written by code or edited as text. An open schematic editor overwrites the
  file on its next save, and the edit is lost without a warning.
- Never change a symbol's UUID or reference when rearranging: the board links footprints to symbols through them.
- Every `(uuid ...)` in a file must be unique.
- Power symbols are global: two GND symbols on different sheets are one net.
- Multi-unit parts (an op-amp package) are one instance per unit (`place(..., unit=n)`); the power pins belong to a
  unit of their own or to every unit, depending on the library symbol.
- Library pins are in y-up coordinates and the schematic is y-down; `place` does that conversion. A symbol's
  `(at x y angle)` turns it counterclockwise on screen, `(mirror x)` flips it vertically and `(mirror y)` horizontally.

Adapted from the `kicad-schematic` skill of forstnernoqq/kicad-claude-skills (Unlicense); see `THIRD_PARTY_NOTICES.md`.
