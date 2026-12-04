# Readable schematics: rules from published guides (2026-12-04)

Grounding for the rule set in `skills/kicad-skill/references/schematic-readability.md`: what published guides, KiCad's
own documentation and the drafting standards say about drawing a schematic a person can read, and where they disagree.
The reference page records which of these rules the skill follows and who checks each one.

Each rule carries its strength as the sources state it (MUST or SHOULD) and the keys of the sources that state it.

## Limits of this survey

- IEEE 315, IPC-2612 / IPC-2612-1, ASME Y14.44 and IEC 61082-1 are paywalled. Only previews, tables of contents and
  secondary summaries were read; a rule credited to one of them is "per secondary summary" (IPC-S for IPC-2612-1,
  WIKI-RD for the reference designators of IEEE 315 and ASME Y14.44).
- The KiCad Library Convention pages (klc.kicad.org) refused automated fetches (HTTP 403). The KLC items below (S3.2,
  S4.1, S4.2, S4.7) come from rule titles shown in search results, not from the rule text.
- The schematic guide by Olin Lathrop on Electrical Engineering Stack Exchange (question 28251) could not be fetched;
  the claims attributed to it are unverified.
- HH is a web page that matches Appendix E of Horowitz and Hill, The Art of Electronics; the book itself was not read.
- OSU was read as a search excerpt only.

## Sources

| Key      | Source                                                                                                                                                                         |
|----------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| ALT-R    | Altium, Creating elegant and readable schematics: https://resources.altium.com/p/creating-elegant-and-readable-schematics                                                      |
| ALT-CK   | Altium, Schematic review checklist: https://resources.altium.com/p/schematic-review-checklist                                                                                  |
| ALT-CONN | Altium Designer documentation, Creating connectivity: https://www.altium.com/documentation/altium-designer/creating-connectivity-ad                                            |
| CC       | Circuit Cellar, Drawing schematics: https://circuitcellar.com/resources/quickbits/drawing-schematics/                                                                          |
| HH       | Good schematic drawing (xcircuit; matches Horowitz and Hill, App. E): https://xcircuit.sourceforge.net/goodschem/goodschem.html                                                |
| HC       | Hack Club, Schematic tips: https://blueprint.hackclub.com/resources/schematic-tips                                                                                             |
| FLUX     | Flux, PCB schematic best practices: https://www.flux.ai/p/blog/pcb-schematic-best-practices                                                                                    |
| SC-KB    | Sierra Circuits, Schematic design rules: https://www.protoexpress.com/kb/schematic-design-rules/                                                                               |
| SC-BL    | Sierra Circuits, How to draw a PCB schematic: https://www.protoexpress.com/blog/how-to-draw-design-pcb-schematic/                                                              |
| KDOC     | KiCad 9 Schematic Editor manual: https://docs.kicad.org/9.0/en/eeschema/eeschema.html                                                                                          |
| KLC      | KiCad Library Convention: https://klc.kicad.org/ (S4.1, S4.7 and others, see the limits above)                                                                                 |
| KF       | KiCad forum, Local v. global/hierarchical labels: https://forum.kicad.info/t/local-v-global-hierarchical-labels/36319                                                          |
| TI       | Bruce Trump, TI E2E, Resistor puzzle solution and a rant on schematics: https://e2e.ti.com/blogs_/archives/b/thesignal/posts/resistor-puzzle-solution-and-a-rant-on-schematics |
| HAD      | Hackaday, Suggested schematic standards: https://hackaday.com/2025/08/15/suggested-schematic-standards                                                                         |
| AEE-N    | Applied EE notebook, Signal naming and documentation: https://applied-ee.github.io/ee-notebook/docs/design-development/schematic-design/signal-naming-and-documentation        |
| AEE-G    | Applied EE notebook, Grounding strategy in schematics: https://applied-ee.github.io/ee-notebook/docs/design-development/schematic-design/grounding-strategy-in-schematics      |
| CATI     | CATI blog: https://www.cati.com/?p=122959                                                                                                                                      |
| JLC      | JLCPCB, How to read and design effective schematics: https://jlcpcb.com/blog/how-to-read-and-design-effective-schematics                                                       |
| ESD      | Embedded systems design, Schematic checklist: https://embedded-systems-design.github.io/schematic-checklist                                                                    |
| AZ       | azonenberg, pcb-checklist, schematic checklist: https://github.com/azonenberg/pcb-checklist/blob/master/schematic-checklist.md                                                 |
| WIKI-RD  | Wikipedia, Reference designator: https://en.wikipedia.org/wiki/Reference_designator                                                                                            |
| RKM      | Wikipedia, RKM code (IEC 60062): https://en.wikipedia.org/wiki/RKM_code                                                                                                        |
| IPC-S    | Secondary summary of IPC-2612-1: https://pcbsync.com/ipc-2612-1/                                                                                                               |
| IEC-SYM  | IEC graphical symbols document A00269: https://library.iec.ch/grasymb/grasymb.nsf/bfd81b91ec98490ec12566af007e4d43/a3c983643675b55ec125718e0047b35b/$FILE/A00269_EN.pdf        |
| OSU      | Oregon State ECE 112 lecture on schematic symbols (search excerpt only): https://web.engr.oregonstate.edu/~traylor/ece112/beamer_lectures/schematic_symbols.pdf                |

## 1. Layout and flow

- MUST: Signal flows left to right: inputs left, processing in the middle, outputs right. (ALT-R, CC, HC, FLUX, TI, HH,
  CATI, IEC-SYM)
- MUST: Positive rails at the top, ground and negative rails at the bottom; current flows downward. (CC, HH, FLUX, ALT-R,
  TI, SC-BL)
- SHOULD: A new row does not run right to left; go back to the left edge or use a label or port. Feedback paths are the
  accepted exception. (CATI)
- SHOULD: NPN emitter down, PNP emitter up. (HH)
- SHOULD: A boost converter's output stays on the right although its voltage is higher. (ALT-R)
- MUST: Parts are grouped by function into blocks, so only a few wires leave each block. (ALT-R, CC, HC, FLUX, SC-KB,
  JLC)
- SHOULD: A dashed box around each block, with a title readable when zoomed out. (FLUX, HAD, ESD)
- SHOULD: Block names match the block diagram. (ESD)
- SHOULD: Generous blank space between blocks; the page is not filled. (CC, HH, HAD, FLUX)
- MUST: Decoupling capacitors, feedback resistors and crystal load capacitors sit next to the IC pin they serve, not on a
  separate sheet. (HC, ALT-R, CATI, SC-BL)
- SHOULD: One sheet per logical function (power, MCU, analog front end, interfaces), with a top sheet or block diagram
  showing how the sheets connect. (ALT-R, ALT-CK, SC-KB, CATI, FLUX)
- SHOULD: A sheet that no longer fits legibly on A4 or A3 is split; several smaller pages beat one huge page. (CATI,
  ALT-CK)
- SHOULD: Analog, digital and power domains sit on separate sheets or in boxed areas, each labelled with its ground
  domain. (AEE-G)
- MUST: Symbols and wires on the 50 mil (1.27 mm) grid in KiCad; other grids "will result in schematics without proper
  connectivity". (KDOC)
- MUST: Symbol pin origins on a 100 mil grid. (KLC S4.1; IPC-2612-1 per IPC-S)
- SHOULD: Standard printable sheet sizes, all of one size, no larger than A3 or Tabloid. (ALT-CK, ALT-R, CATI)
- MUST: Every sheet has a filled-in title block at the lower right: title, document number, revision, date, author,
  sheet N of M. (SC-KB, SC-BL, ALT-CK, JLC)
- SHOULD: Common sub-circuits are drawn in their textbook form, and repeated sub-circuits identically. (CC, HH, TI)
- SHOULD: Symmetric circuits are drawn symmetrically; placement may hint at a good PCB layout. (TI)

## 2. Wires and labels

- MUST: Wires only horizontal or vertical; a diagonal only to show two signals swapping. (CC, HH, HAD)
- MUST: Crossing wires without a dot are not connected; a connection always gets a dot. (SC-KB, FLUX, HH, ESD, KDOC)
- MUST: No four-way junctions; two T junctions offset by at least one grid step instead. (HH, CC, FLUX, HAD, OSU)
  KDOC lists an ERC check "Four connection points are joined together", off by default.
- MUST: At most three wires per junction dot. (SC-KB, CC)
- MUST: No hop-over arcs at crossings. (CC, HH, HAD; CATI disagrees, see below)
- MUST: No wire runs through a symbol or through several pins; each pin gets its own wire; symbols do not touch pin to
  pin. (HC)
- SHOULD: A short lead out of each pin before any bend or junction; junctions away from symbol bodies. (HH, CC)
- SHOULD: Crossings are kept few by flipping or mirroring symbols, rearranging, or a label. (FLUX, TI)
- MUST: Within a block, wires; labels for long-distance links and for every link to another sheet. (CC, ESD, ALT-CONN)
- MUST: Connections between sheets use global or hierarchical labels; a local label works within one sheet only. (KDOC,
  ESD)
- SHOULD: Local labels for nets that stay on one sheet, global labels only for nets that really span sheets; a global
  label used once is a warning sign. (KF, KDOC)
- MUST: A label's connection point sits on a wire end or a pin, never floating (ERC "Label not connected", "Wires not
  connected to anything"). (KDOC, HC)
- MUST: A label does not sit on a crossing or touch more than one wire (ERC "Label connects more than one wire").
  (KDOC)
- MUST: Each net has exactly one name; several labels on one net give a warning. (KDOC, ESD)
- MUST: No two labels differ only in letter case (ERC). (KDOC)
- MUST: A local and a global label do not share a name. (KDOC)
- MUST: Power and ground use power symbols, not wires across the sheet or plain labels. (ALT-R, ESD, HH, CC)
- MUST: Power symbols point up, ground symbols point down; never sideways or upside down. (ALT-R, HC, FLUX, HAD)
- MUST: Every intentionally unused pin gets a no-connect flag. (KDOC, ESD)
- MUST: A PWR_FLAG on every power net fed through a connector, a passive part or a filter; often on ground too. (KDOC)
- MUST: Every important net is named; no automatic names such as Net0012. (ALT-R, FLUX, AEE-N, HAD)
- SHOULD: Net names in upper case. (ALT-R, SC-BL)
- SHOULD: Names by function and source, prefixed by bus or interface (SPI1_MOSI, MCU_TX), never by pin number. (AEE-N)
- SHOULD: Voltages in rail names with the unit as the decimal point (3V3, 1V8); the domain is included when two rails
  share a voltage. (ALT-R, AEE-N)
- MUST: Active-low signals are marked consistently: KiCad's overbar ~{RESET} (KLC S4.7); alternatives are an n prefix
  (AEE-N) or an _N suffix.
- MUST: Differential pairs end in _P and _N. (ALT-CK)
- MUST: KiCad bus syntax DATA[0..7] and NAME{SIG1 SIG2}. (KDOC)
- SHOULD: Signal groups between sheets are bundled into buses. (ALT-R, ALT-CK, CATI)
- SHOULD: Off-sheet connections are easy to find (clear names, sheet references). (CC)

## 3. Symbols and text

- MUST: Reference prefixes R, C, L, FB, D, Q, U, J (jack), P (plug), JP, F, K, S or SW, T, Y or X, TP, BT, RN, RT, RV,
  H, FD, A. (IEEE 315 and ASME Y14.44 per WIKI-RD; SC-BL)
- MUST: Every part is annotated (R14, not R?) and carries a value or part number. (FLUX, ESD, HH, ALT-CK)
- MUST: Units of a multi-unit part are named U1A, U1B. (WIKI-RD, SC-BL)
- MUST: Each gate or op-amp is its own unit; power and decoupling in a separate unit. (CC, HAD, SC-BL)
- SHOULD: High-pin-count parts are split into units by function. (CC, SC-BL)
- MUST: Text horizontal and right side up. (SC-KB, CATI)
- MUST: Text does not overlap wires, symbol graphics or other text. (CATI, SC-BL)
- SHOULD: Reference and value right next to the symbol. (HH)
- MUST: Symbol text fields 50 mil (1.27 mm). (KLC S3.2)
- MUST: Pins on the symbol's sides, power at the top, ground at the bottom. (CC, IPC-S)
- MUST: Inside a symbol: inputs left, outputs right, power top, ground bottom. (IPC-S, SC-BL; KLC S4.2)
- SHOULD: Pin 1 at the top left. (IPC-S)
- SHOULD: Pins arranged by function, not by package position. (ALT-R, FLUX)
- SHOULD: Pin numbers outside the body, pin names inside. (HH, SC-KB)
- MUST: No hidden power pins. (KDOC, FLUX)
- MUST: One symbol standard per design; op-amps are triangles. (CC, FLUX, TI, HAD, SC-BL)
- MUST: Transistors and MOSFETs keep their conventional orientation. (ALT-R)
- SHOULD: Passives may turn freely for readability. (ALT-R)
- SHOULD: Pull-ups above the line they pull, pull-downs below. (HC)
- SHOULD: Values in RKM notation (4k7, 100n, 2R2; IEC 60062). (RKM, HAD)
- SHOULD: One unit convention throughout. (SC-BL)
- SHOULD: Reference and value shown; a rating added only where it matters, for example 47u/50V. (ALT-R, AZ, AEE-N)
- MUST: Fuses show their current rating. (ESD)
- MUST: Polarized parts are clearly marked. (AZ, SC-BL)

## 4. Annotations and documentation

- SHOULD: Design intent next to the circuit: divider formulas, gains, LED current, nominal node voltages. (ALT-R, TI,
  AEE-N, HH)
- SHOULD: Unusual values are explained; the obvious is not annotated. (AEE-N)
- MUST: Layout constraints in notes: placement distance, impedance, current paths. (FLUX, SC-KB, AEE-N)
- MUST: Jumper and solder-bridge settings and the mode each gives are documented. (AEE-N, SC-KB)
- MUST: The analog-to-digital ground tie is drawn as a real part (0 Ohm, ferrite or net tie) at exactly one point, with a
  note saying why. (AEE-G)
- MUST: Ground nets are named AGND, DGND, PGND or CHASSIS, with a distinct symbol per domain; no generic GND with a
  "split at layout" note. (AEE-G)
- MUST: Test points on every rail, on reset and enable lines and on buses, with ground test points nearby. (AZ, JLC)
- MUST: Parts not fitted (DNP) are marked through a component attribute naming the configuration. (AEE-N)
- MUST: A revision history table on the first or last sheet. (SC-KB, SC-BL, ALT-CK, HH)
- SHOULD: Large designs: a front sheet with contents and block diagram; the naming convention stated; a grounding
  diagram on sheet 1; a power-sequencing diagram where relevant; a table of ICs and their supply pins; connector pinouts
  on the symbol; the current function of multi-function pins. (ALT-R, SC-BL, ALT-CK, AEE-N, AEE-G, HH)
- MUST: Every part has a manufacturer part number field. (ALT-CK, ESD)

## 5. What reviewers flag

A title block complete on every sheet; sheets of one printable size; a top sheet showing how the sub-sheets connect;
consistent net and power names without near-duplicates (SPI_CLK beside SPI1_CLK); everything on grid, wires ending on
pins; everything annotated; no dangling wires and no excessive wiring; dot and no-dot crossings correct; modules
matching the block diagram; symbol pins matching datasheet and footprint; ratings and tolerances stated; the TX/RX
convention stated; annotations current. A region of "all labels, no wires" gets a hard look, because it hides missed
connections (HAD). (ALT-CK, ESD, AZ, FLUX, AEE-N, HAD)

## 6. Checks a linter could run

- MUST: Wire endpoints, pins and label anchors on the 50 mil grid (KDOC, "off connection grid").
- MUST: No junction joins four or more segments, and no point has four segments meeting without a junction. (HH, CC,
  KDOC)
- MUST: No label anchor floats; each label touches exactly one wire end or pin. (KDOC)
- MUST: No wire segment runs through a symbol body or through a pin it does not end on. (HC)
- MUST: No text box overlaps another, or symbol or wire geometry. (CATI, SC-BL)
- SHOULD: At least one, preferably two grid units of clearance between pins, symbols, labels and designators. (ALT-R)
- MUST: Text rotation 0; 90 only for pin names on vertical pins. (SC-KB, CATI)
- MUST: Power symbols at rotation 0 with the stem down, ground symbols at rotation 0 with the stem up. (ALT-R)
- MUST: One name per net, no names that differ only in case, no global label used once. (KDOC)
- MUST: No R? designators; prefixes from the allowed set. (FLUX, WIKI-RD)
- MUST: Every unconnected pin has a no-connect flag. (KDOC)
- MUST: Every power net has a driver: a power-output pin or a PWR_FLAG. (KDOC)
- SHOULD: Each decoupling capacitor within N grid units of the IC power pin it serves; no source gives N. (HC, CATI)
- SHOULD: Nets that cross sheets use global or hierarchical labels, never local ones. (KDOC)
- SHOULD: No automatic net names on nets that leave a block or sheet. (AEE-N, ALT-R)
- SHOULD: Few crossings; no source gives a number. (FLUX, TI)
- SHOULD: A4 or A3 sheets, one size on all sheets. (ALT-CK)
- SHOULD: Most nets flow left to right; count connections whose driver sits right of the receiver. (CATI)
- MUST: Symbol text fields 50 mil. (KLC S3.2)

## Where the sources disagree

- Labels or long wires: Altium and JLC favour labels; Hackaday readers, element14 forum members and TI say "all labels"
  hides connections. The common ground is wires inside a block and labels between blocks and sheets
  (https://community.element14.com/members-area/f/forum/54530/text-based-schematics/220892).
- Hop-over arcs: CATI says never to cross without a bridge; Circuit Cellar, HH and Hackaday forbid hop-overs.
- Four-way junctions: most sources forbid them; some Hackaday commenters accept them; KiCad's ERC ignores them by
  default.
- Active-low marking: overbar (KLC S4.7, Sierra Circuits), n prefix (AEE-N), _N or _B suffix. An _N suffix clashes with
  the negative half of a differential pair.
- Net name length: Sierra Circuits about four letters; Altium "short"; AEE-N long and descriptive.
- Rail naming: +3.3V_IO (Sierra Circuits), 3V3 (Altium), VCC_3V3 (AEE-N).
- A junction dot where a wire meets a pin: Sierra Circuits says none; KiCad adds dots where a wire ends on another wire.
- Sheet granularity: Altium and Sierra Circuits one sheet per function; Hackaday commenters few pages; CATI more pages
  rather than panning.
- Value notation: RKM (4k7) against an Ohm or E suffix (Sierra Circuits); a US decimal "4.7k" is attributed to the
  Lathrop guide, unverified.
- Symbol orientation: Altium lets passives turn freely and keeps transistors fixed; Hack Club allows a sideways power
  symbol where space is tight, Altium never.
- Logic gates: IEEE rectangular shapes against distinctive shapes.

## Checked against KiCad 10.0.8 and the KiCad symbol libraries

Measured while turning these rules into the skill's rule set:

- Four wires ending at one point, drawn by `Sheet`, give a junction dot, an empty `problems()`, and no ERC violation
  with `kicad-cli sch erc --severity-all` on default project settings. The sources' four-way rule cannot rely on ERC.
- KiCad's stock `power` library has `GNDA`, `GNDD`, `GNDPWR` and `+3V3` (and `+3.3V`), and has no `AGND`, `DGND`,
  `PGND` or `3V3`. AEE-G's ground names and the bare `3V3` rail name therefore have no stock power symbol.
- The `Device` library has `NetTie_2` (and `NetTie_3`, `NetTie_4` variants) for a drawn net tie.

## Items judged weak or out of scope

- The IEC-SYM document is a catalogue of graphical symbols; it is cited for left-to-right signal flow, which a symbol
  catalogue may not state. Unverified.
- The "Four connection points are joined together" ERC check (KDOC) was not seen in the run above; it is either off by
  default, as the notes say, or not present in KiCad 10.0.8. Its name and default were not confirmed.
- Section 3's symbol-drawing rules (pin grid, pin placement inside a symbol, hidden power pins) are rules for drawing
  library symbols, not for placing them on a sheet.
- Test points, DNP attributes and manufacturer part number fields are design and BOM rules more than readability
  rules.
