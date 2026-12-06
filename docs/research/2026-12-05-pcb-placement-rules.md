# PCB component placement: rules from published guides and placement skills (2026-12-05)

Grounding for the rule set in `skills/kicad-skill/references/pcb-placement.md`: what vendor application notes,
datasheets, assembly-house guides and other placement skills say about where parts go on a small mixed-signal board
(analog front end, microcontroller with ADC, linear regulator, switched output; two layers; THT or SMD), and where
they disagree. The reference page records which of these rules the skill follows and who checks each one.

Each rule carries its strength as the sources state it (MUST or SHOULD) and the keys of the sources that state it.
A number measured by another project on real boards is marked "measured" with its project key.

## Limits of this survey

- analog.com timed out on every request. MT-031 and MT-101 were not read on analog.com: MT-101 was read on a mirror
  (MT101), and the ADI grounding position comes from James Bryant's "Grounding ADCs and DACs" lecture (BRY, full text)
  and May Anne Porley's ADI article reprinted by Electronic Design (POR).
- Henry Ott's 2001 mixed-signal article was not read; claims credited to it come from TI's summary in SLYT512 (TI-G).
- A few TI datasheet points were read as search snippets only; they are marked "(snippet)".
- No authoritative source was found for a TO-220 laid flat on copper; use the part's own RthJA-versus-copper table.
- The placement skills were read from their repositories on 2026-12-05; their numbers are theirs, not re-measured
  here.
- Two search summaries misread their sources and are not used: the Chemi-Con table of 2, 3 and 5 mm by can
  diameter is the clearance over the pressure vent, not a distance from heat; the Cornell Dubilier "spaced 25 mm or
  more" is a life-test condition, not a layout rule.

## Sources

| Key     | Source                                                                                                                                                                                                                                                                                        |
|---------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| TI-G    | TI, Analog Applications Journal SLYT512, Grounding in mixed-signal systems demystified: https://www.ti.com/lit/pdf/slyt512                                                                                                                                                                    |
| POR     | M. A. Porley (ADI), Basic guidelines for mixed-signal PCB layout, Electronic Design: https://www.electronicdesign.com/technologies/analog/article/21263439/analog-devices-basic-guidelines-for-mixed-signal-pcb-layout-design                                                                 |
| BRY     | J. Bryant (ADI), Grounding ADCs and DACs (lecture): https://www.hit.bme.hu/~papay/edu/Acrobat/GndADCs.pdf                                                                                                                                                                                     |
| MT101   | ADI MT-101, Decoupling techniques (mirror): https://pdf4pro.com/view/mt-101-decoupling-techniques-analog-devices-396d74.html                                                                                                                                                                  |
| AN2519  | Microchip AN2519, AVR microcontroller hardware design considerations: https://ww1.microchip.com/downloads/en/Appnotes/AN2519-AVR-Microcontroller-Hardware-Design-Considerations-00002519B.pdf                                                                                                 |
| ALT-ADC | Altium, How to properly ground ADCs: https://resources.altium.com/p/how-properly-ground-adcs                                                                                                                                                                                                  |
| TI-REF  | TI Precision Hub, SAR ADC PCB layout: the reference path: https://e2e.ti.com/blogs_/archives/b/precisionhub/posts/sar-adc-pcb-layout-the-reference-path                                                                                                                                       |
| TI-LDO  | TI LP38852 datasheet, layout section (also LP2980, TPS715A, TPS7A90; snippet): https://www.ti.com/document-viewer/LP38852/datasheet/layout                                                                                                                                                    |
| TI-252  | TI LM117 datasheet, heatsinking the TO-252 package: https://www.ti.com/document-viewer/LM117/datasheet/heatsinking-the-to-252-ndp-package-snvs7743279                                                                                                                                         |
| TI-TV   | TI SLVAE85, thermal vias: https://www.ti.com/document-viewer/lit/html/SLVAE85A/GUID-F9A2E4B1-1404-4BB6-82DF-EE4D891A582F                                                                                                                                                                      |
| TI-B81  | TI TPS7B81 datasheet, layout guidelines (snippet)                                                                                                                                                                                                                                             |
| TI-TVS  | TI SLVA680, ESD and surge protection layout: https://www.ti.com/lit/an/slva680/slva680.pdf                                                                                                                                                                                                    |
| TI-RD   | TI reference design TIDUED7A (input protection order)                                                                                                                                                                                                                                         |
| WE      | Wurth Elektronik SN008a, electrolytic capacitor lifetime: https://www.we-online.com/components/media/o173043v410%20SN008a%20EN.pdf                                                                                                                                                            |
| KEM     | KEMET and ROHM electrolytic lifetime notes (10 degree rule)                                                                                                                                                                                                                                   |
| NIC     | Nichicon, Application guidelines for aluminum electrolytic capacitors: https://www.nmr.mgh.harvard.edu/~reese/electrolytics/tec2.pdf                                                                                                                                                          |
| CHEMI   | Nippon Chemi-Con, Precautions for aluminum electrolytic capacitors (12, Mounting): https://www.chemi-con.co.jp/products/relatedfiles/capacitor/catalog/al-precaution-e.pdf ; Technical Notes (life against temperature): https://chemi-con.com/wp-content/uploads/2021/04/Technical-Notes.pdf |
| CDE     | Cornell Dubilier, Aluminum electrolytic capacitor application guide (mirror): https://o.pinside.com/4/11/ae/411ae94b701bf5f8f2bdbc76e46b8b111d0fd6ff.pdf                                                                                                                                      |
| TI-78   | TI LM340 (78xx) datasheet 8.2.1.1 and 10.1: https://www.ti.com/lit/ds/symlink/lm340.pdf ; TI LM317: https://www.ti.com/lit/ds/symlink/lm317.pdf ; ST L78: https://www.st.com/resource/en/datasheet/l78.pdf                                                                                    |
| MCHP-T  | Microchip current-sense layout note (sense amplifier away from the MCU; snippet)                                                                                                                                                                                                              |
| MAX6079 | ADI MAX6079 datasheet, reference placement and board stress                                                                                                                                                                                                                                   |
| ALT-DFA | Altium, DFA guidelines: https://resources.altium.com/p/dfa-guidelines-efficient-pcb-design                                                                                                                                                                                                    |
| SC-DFA  | Sierra Circuits, DFA handbook: https://www.protoexpress.com/pcb-design-guides/dfa-handbook/                                                                                                                                                                                                   |
| SC-DFT  | Sierra Circuits, Design for testing guidelines: https://www.protoexpress.com/blog/design-for-testing-guidelines-pcb-manufacturing/                                                                                                                                                            |
| PCBW    | PCBWay assembly and DFM guidelines                                                                                                                                                                                                                                                            |
| JLC-SP  | JLCPCB, Minimum spacing for SMD components: https://jlcpcb.com/help/article/minimum-spacing-for-smd-components                                                                                                                                                                                |
| JLC     | JLCPCB assembly guidelines (fiducials, edge rails)                                                                                                                                                                                                                                            |
| SIE     | Siemens, DFA component orientation                                                                                                                                                                                                                                                            |
| IPC7351 | IPC-7351 land pattern standard (courtyard excess; per secondary summaries)                                                                                                                                                                                                                    |
| MF      | Macrofab, Mounting holes and what to watch out for: https://www.macrofab.com/blog/attaching-your-project-to-things-mounting-holes-and-what-to-watch-out-for/                                                                                                                                  |
| ALT-SLK | Altium, Your guide to PCB silkscreen: https://resources.altium.com/p/your-guide-pcb-silkscreen                                                                                                                                                                                                |
| KRT     | KiCadRoutingTools, skill plan-pcb-placement (MIT; numbers measured on 437 hand-made boards): https://github.com/drandyhaas/KiCadRoutingTools                                                                                                                                                  |
| KH      | kicad-happy, pcb-emc-rules and pcb-layout-analysis (MIT): https://github.com/aklofas/kicad-happy                                                                                                                                                                                              |
| KT      | 2AMLogic kicad-tools, placement scoring (MIT): https://github.com/2AMLogic/kicad-tools                                                                                                                                                                                                        |
| KCS     | kicad-claude-skills (Unlicense): https://github.com/forstnernoqq/kicad-claude-skills                                                                                                                                                                                                          |
| HDT     | hardware-design-toolkit, pcb-engineer (MIT): https://github.com/ctresb/hardware-design-toolkit                                                                                                                                                                                                |
| KS      | kistack, layout-placement (ideas only; logo clause and unclear upstream terms): https://github.com/BackplaneWorks/kistack                                                                                                                                                                     |

## 1. Partitioning and signal flow

- SHOULD: Plan a floorplan first and place the blocks in signal-path order: input connector, protection, regulator,
  analog front end, ADC or MCU, driver, output connector. (POR, ALT-ADC)
- MUST: Analog, digital and power parts get separate zones that do not overlap; references and op-amps in the analog
  zone, logic and clocks in the digital zone, so digital return currents stay out of the analog area. (TI-G, POR,
  AN2519, ALT-ADC)
- SHOULD: Connectors sit on board edges; power enters on the power or digital side and is filtered or regulated before
  it reaches the analog side. (POR, TI-G)
- SHOULD: Analog nets stay over the analog zone and digital nets over the digital zone on both layers; only the
  converter connects the two. (TI-G, POR)
- SHOULD: Build each functional cell first (an IC with its decoupling, filter or crystal, its critical loop closed),
  then place the cells, then route. (KCS, KRT, KS)
- SHOULD: Place by how much distance each connection tolerates: fixed parts first, then the power loop, decoupling,
  crystals, bulk caps and pull-ups, then the rest; when a large part and a small cap compete for a spot at a pin, move
  the large part. (KS, KRT)
- SHOULD: Do not pull a regulator onto its load; it belongs to the power path. (KRT)
- SHOULD: The MCU sits near the middle of the circuits it serves. (POR)

## 2. Grounding as it affects placement

- MUST: Prefer one unbroken ground plane and get separation from where parts are placed, not from cuts in the plane.
  (TI-G, ALT-ADC, BRY)
- MUST: A mixed-signal converter or MCU with ADC straddles the analog/digital boundary: analog pins toward the analog
  zone, digital pins toward the digital zone. (TI-G, ALT-ADC)
- MUST: For a low-current converter (under about 30 mA) or an MCU with ADC, tie AGND and DGND together at the package,
  to analog ground. (BRY, TI-G, POR)
- MUST: No trace crosses a gap in a plane; if a split is unavoidable, all crossings use one bridge. (TI-G, ALT-ADC)
- SHOULD: The sampling clock or crystal grounds to the converter's ground. (BRY)

## 3. Decoupling and bypass

- MUST: A 100 nF ceramic at every supply/ground pin pair, as close as possible, with the smallest loop through cap and
  pins (ADI example: within 2.5 mm). (MT101, AN2519, POR, BRY)
- MUST: Measure the distance from the cap's pad to the supply pin it serves, never to the IC centre. (KH)
- SHOULD: Warning above 5 mm, error above 8 mm from cap pad to its pin; an IC supply pin with no cap within 10 mm is
  missing its decoupling. (KH)
- SHOULD: Each decap at its own supply pin, not just beside the chip; pad gap measured at about 1.4 mm on 4-layer and
  1.9 mm on 2-layer boards. (KRT, measured)
- MUST: The smallest cap nearest the pin; bulk (10-100 uF) further out, within 25 mm (POR) or 50 mm (MT101). (MT101, POR,
  KRT) POR measures from the power pin ("no more than one inch away from the power pin"), MT101 from the chip ("no
  more than 2 in. away from the chip"); both describe a load IC's charge reservoir, not a regulator's own capacitors.
- SHOULD: A regulator's own capacitors: a PNP LDO's input and output capacitor within 1 cm of its pins, for the output
  capacitor's ESR stability (TI-LDO, LP2985 7.1.2); a 78xx needs its input capacitor only when it sits far (6 in.)
  from the supply filter and no output capacitor for stability, bypass capacitors "as close as possible" (TI-78).
- SHOULD: The cap's supply pad faces the pin and its ground pad points away (89 % of human boards), with the ground via
  just beyond the ground pad. (KRT, measured; KS)
- SHOULD: Each cap reaches ground through its own via or a short trace at its pad. (MT101, POR)
- SHOULD: AVCC and AREF each get their own 100 nF; an external ADC reference cap sits within 2.5 mm of REF on the same
  layer, no via between pin and cap. (AN2519, TI-REF)
- MUST: Regulator input and output caps at their pins on the regulator's side, ground returns short to the regulator's
  GND pin through wide copper, no vias in between. (TI-LDO)
- SHOULD: One cap per supply pin; assign caps to pins before placing. (KT)

## 4. Power entry and high-current paths

- MUST: Power paths short, direct and wide. (POR, TI-LDO) No source gives a width in mm for a bulk capacitor's
  connections: "wide" and "short" to cut inductance and IR drop. (TI-78, POR, MT101)
- SHOULD: Order from the input connector: fuse and TVS first, then reverse protection, bulk cap, ferrite if any,
  regulator. (KRT, TI-RD; see disagreements for the TVS position)
- MUST: The TVS sits nearest the connector, with no stub and the shortest path to ground; the protected part is much
  further from the TVS than the TVS is from the connector. (TI-TVS)

## 5. Thermal

- MUST: A power package needs copper on its tab: TO-252 with 2 oz copper measured 103 C/W on the minimum pad, 60 C/W at
  0.3 in2 and 47 C/W at 1 in2 of top copper. (TI-252)
- SHOULD: Thermal vias go under and around the regulator; stitching vias across the whole board yield little thermal
  benefit, and beyond some area more copper gains little. (TI-TV)
- MUST: Keep the area around a regulator free of other heat sources. (TI-B81)
- SHOULD: Keep precision analog parts (reference, op-amps, ADC) away from heat sources: gradients add thermoelectric
  error. (MCHP-T)
- SHOULD: Keep electrolytic capacitors away from hot parts and never on the board's other side under one; put them at
  the coolest place on the board. Life doubles for every 10 C cooler. (NIC, CHEMI, CDE, WE, KEM) No source gives a
  distance in mm: the 10 mm the lint and the placer use is an estimate.
- SHOULD: Heat reaches an electrolytic through the copper: "exposed to the high temperature transmitted through circuit
  pattern" (NIC). A hot part's cooling copper therefore stops short of an electrolytic, and the capacitor joins the
  ground pour through its relief spokes, not through the cooling copper.
- Not adopted: copper traces 1 mm (preferably 2 mm) from the side of the can and no pattern under it on double-sided
  boards (CHEMI). The reason given is electrolyte leaking from a failed can, not heat, and a pour under parts is the
  normal case on a two-layer board.

## 6. Analog front end

- SHOULD: The ADC input RC filter sits right at the ADC input pin; C0G caps. (TI datasheets, snippet)
- MUST: Reference and analog input nets stay away from noise sources (clocks, PWM edges, busy digital pins). (TI-REF,
  ALT-ADC, TI-G)
- SHOULD: High-impedance input traces as short as possible; guard rings where leakage matters. (ADI and TI op-amp
  datasheets)
- SHOULD: A voltage reference sits where the board flexes least; a short edge or corner reduces stress hysteresis.
  (MAX6079; conflicts with the edge rules, see disagreements)

## 7. Edges, holes and mechanics

- SHOULD: Pads of ICs and passives at least 1.5 mm from the outline (KRT, measured); 1 mm for SMD and 3 mm for tall
  parts (KH); 3 to 5 mm for machine assembly unless edge rails are added (ALT-DFA, SC-DFA, PCBW, JLC).
- SHOULD: A connector's mating face points at the nearest edge. (KRT)
- SHOULD: Mounting holes inset about 1.25 hole diameters (KRT, measured); the keep-out covers the screw head or
  washer plus tool room; no TO-220, large cap or heatsink in it; brittle ceramic caps and ferrites away from holes and
  edges, where the board flexes. (MF)
- MUST: Do not shrink a courtyard or a keep-out to make a placement pass. (HDT)
- SHOULD: Do not hide small parts under large ones (connectors, displays); they cannot be reworked there. (PCBW)

## 8. Assembly

- MUST: Courtyards do not overlap (IPC-7351 courtyard excess 0.25 mm at nominal density). (IPC7351, KT)
- SHOULD: Part-to-part spacing per the assembler's matrix (JLCPCB: chip to chip 0.15-0.35 mm, chip to SOIC 0.4 mm,
  SOIC to SOIC 0.5 mm, QFN to anything 1.0 mm). (JLC-SP)
- SHOULD: All SMD parts on one side; THT on top. (ALT-DFA, SIE, SC-DFA)
- SHOULD: Parts of one type face the same way, with polarity marks and pin 1 toward one direction, for placement and
  optical inspection. (SIE, SC-DFA, ALT-DFA)
- SHOULD: Rows of like parts share an x or y and an equal pitch; snap a part to a neighbour's line when it costs no
  wire. (KCS, KRT)
- SHOULD NOT: Force one global rotation on all ICs; human boards do not. (KRT)
- SHOULD: Fiducials for machine assembly: about 1 mm copper dot with 1 mm clearance, three per side with SMD, 3 mm or
  more from the edge. (JLC, SC-DFA, PCBW)

## 9. Silkscreen and test

- MUST: Every part has its reference designator next to it, not under it, not on pads, not over open vias. (ALT-SLK,
  JLC)
- SHOULD: Text at least 1.0 mm high; pin 1 and polarity marks visible after assembly. (ALT-SLK, JLC)
- SHOULD: Test pads 0.9-1 mm, 2.54 mm pitch for bed-of-nails, ground access at the corners. (SC-DFT)

## 10. How placement is judged

- SHOULD: A placement is judged by the routed board and an independent re-measure, not by the placer's own cost.
  (KRT, KS)
- SHOULD: Propose, check, apply: a dry run is checked before anything is written. (KRT, KT)

## Where the sources disagree

1. Split versus single ground. AN2519 joins AGND to ground only at the supply; TI-G calls that a large loop and an
   antenna. TI-G, ALT-ADC and BRY prefer one plane; POR allows split planes with a star point for several converters
   with high digital current; TI-G shows the split at the converter as workable for one board with one converter.
   For one MCU with ADC on two layers: rules in section 2.
2. Ferrite beads in supply lines: optional and useful (MT101, AN2519) against the worst choice when grounds are split
   (ALT-ADC).
3. Bulk cap distance: 25 mm from the pin (POR) against 50 mm from the chip (MT101); a PNP LDO's own capacitors within
   1 cm (TI-LDO). Wide copper to a bulk capacitor cuts inductance (TI-78, POR) but carries a hot part's heat to an
   electrolytic (NIC): the electrolytic keeps its distance from the hot part, its supply side routed wide.
4. TVS position: after the reverse diode (TI-RD) against ahead of the fuse (practice notes, KRT puts fuse and TVS
   first together).
5. Edge clearance: 0.64 mm to 5 mm depending on the source and on whether edge rails are added.
6. IPC courtyard excess values and density letters differ between summaries.
7. A reference near an edge for low stress (MAX6079) against brittle parts away from edges (MF): keep the edge
   clearance and use a corner region.
