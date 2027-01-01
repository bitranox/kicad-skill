# JLCPCB: board rules, assembly and part selection

The manufacturing limits, assembly options and part-selection rules to design a board for JLCPCB, and the KiCad
settings each limit maps to.

Sources:

- PCB capabilities: https://jlcpcb.com/capabilities/pcb-capabilities
- PCBA capabilities: https://jlcpcb.com/capabilities/pcb-assembly-capabilities
- PCBA price guide: https://jlcpcb.com/help/article/pcb-assembly-price

These were checked on 2026-11-19 (by the upstream author of this table). JLCPCB changes its limits and fees: re-check
every value at the source before relying on an edge value, and update this date when you do.

The custom rules templates `templates/jlcpcb_2layer.kicad_dru` and `templates/jlcpcb_4layer.kicad_dru` hold JLCPCB's
limits. Copy one next to the board as `<board>.kicad_dru` and append the project's own rules (net-class keep-aways).
Do not hand it to the board copy exported for autorouting: custom rules there gave the upstream
author dozens of DRC errors and starved the router. Route with net classes only, then check the routed board against
the full rules.

## 1. Board rules

"JLC min" is the fab limit. "Design to" is what to put in Board Setup and the net classes, with margin and without
surcharges. Values in mm.

| Item                            | JLC min, 1-2 layers                                              | JLC min, 4/6 layers                | Design to                                                                            | KiCad setting                                            |
|---------------------------------|------------------------------------------------------------------|------------------------------------|--------------------------------------------------------------------------------------|----------------------------------------------------------|
| Track width (1 oz outer)        | 0.10                                                             | 0.09                               | 0.15 (2-layer), 0.127 (4-layer); 0.1 only for necks                                  | `min_track_width`, net class                             |
| Clearance (1 oz)                | 0.10                                                             | 0.09                               | 0.15 (2-layer), 0.127 (4-layer); 0.1 board minimum                                   | `min_clearance`, net class                               |
| Track and space, 2 oz outer     | 0.16                                                             | 0.15                               | 0.2                                                                                  | net class                                                |
| SMD pad to pad (different nets) | 0.15                                                             | 0.15                               | from footprints                                                                      | template rule                                            |
| Pad to track                    | 0.10                                                             | 0.10 (0.09 at BGA pads)            | = clearance                                                                          |                                                          |
| Via drill / diameter            | 0.15 / 0.25 (extra cost)                                         | same                               | 0.2 / 0.45, the smallest with no surcharge; 0.3 / 0.6 for power                      | `min_via_diameter` 0.45, `min_through_hole_diameter` 0.2 |
| Surcharge                       |                                                                  |                                    | drill 0.1-0.15 (any via size), or drill 0.2-0.25 with via diameter below 0.45        |                                                          |
| Via annular ring                | via diameter >= drill + 0.1 (+ 0.15 preferred)                   | same                               | 0.125 (0.45 / 0.2)                                                                   | `min_via_annular_width`                                  |
| PTH annular ring (1 oz)         | 0.18 min, 0.25 recommended                                       | 0.15 min, 0.20 recommended         | the recommended value                                                                | template rule                                            |
| NPTH hole                       | 0.50                                                             | same                               |                                                                                      | template rule                                            |
| Via hole to via hole            | 0.2                                                              | same                               | 0.25                                                                                 | `min_hole_to_hole`                                       |
| Pad hole to pad hole            | 0.45                                                             | same                               |                                                                                      | template rule                                            |
| Via hole to track               | 0.2                                                              | same                               | 0.2                                                                                  | `min_hole_clearance`                                     |
| PTH hole to track               | 0.28 (0.35 recommended)                                          | same                               | 0.35                                                                                 | template rule                                            |
| Inner layer: via hole to copper |                                                                  | 0.2                                | 0.2                                                                                  | `min_hole_clearance`                                     |
| Inner layer: PTH pad to copper  |                                                                  | 0.3                                | 0.3; set a local pad clearance on PTH connector pads, zone fills ignore it otherwise | template rule (layer inner)                              |
| Copper to routed edge           | 0.2                                                              | same                               | 0.3                                                                                  | `min_copper_edge_clearance`                              |
| Copper to V-cut                 | 0.4                                                              | same                               | 0.5                                                                                  |                                                          |
| Silk line / text height         | 0.15 / 1.0                                                       | same                               | 0.15 / 1.0                                                                           | `min_text_thickness`, `min_text_height`                  |
| Silk to pad                     | 0.15                                                             | same                               | 0.15                                                                                 | `min_silk_clearance`                                     |
| Solder mask bridge between pads | 0.10 (green and other colours), 0.13 (black, white), 0.20 (2 oz) | same                               | green                                                                                | solder mask minimum web width                            |
| Mask expansion                  | 1:1                                                              | same                               | 0 to 0.05                                                                            | pad mask margin                                          |
| Plated slot width               | 0.5                                                              | 0.35                               |                                                                                      |                                                          |
| Non-plated slot width           | 1.0                                                              | same                               |                                                                                      |                                                          |
| Castellated holes               | hole >= 0.5, hole to edge >= 1, board >= 10 x 10                 | same                               | Standard assembly only                                                               |                                                          |
| Board size                      | >= 3 x 3 (>= 10 x 10 for Economic assembly)                      | same                               |                                                                                      |                                                          |
| Thickness                       | 0.4-2.0 standard, 1.6 default                                    | same                               | 1.6                                                                                  | stackup                                                  |
| Copper weight                   | outer 1-4.5 oz                                                   | outer 1/2 oz; inner 0.5 oz default |                                                                                      | stackup                                                  |

Notes:

- 4-layer stackup: pick one of JLCPCB's named stackups (for example JLC04161H-7628: 1.6 mm, 1 oz outer, 0.5 oz inner,
  7628 prepreg with a relative permittivity of 4.4). For impedance-controlled traces (USB at 90 ohm differential, RF)
  use JLCPCB's impedance calculator for that exact stackup; never reuse widths from another stackup.
- Inner copper is 0.5 oz by default: keep high current off inner layers.
- Hatched zones: grid line width and spacing >= 0.25 mm. The same 0.25 mm applies to same-net track spacing, for
  example in meanders.
- Via covering: tented vias are the default and free. "Epoxy filled and capped" (via in pad) costs extra on 4-6
  layers. A plugged via must be <= 0.5 mm in diameter and >= 0.35 mm from other mask openings.
- Surface finish: ENIG for QFNs at 0.4 mm pitch and BGAs (BGA pads of 0.2-0.25 mm require ENIG). Lead-free HASL is fine
  for 0.5 mm pitch and coarser.

## 2. Assembly (PCBA)

| Item                                          | Economic                                               | Standard                                              |
|-----------------------------------------------|--------------------------------------------------------|-------------------------------------------------------|
| Sides                                         | one side (SMT and THT)                                 | one or both sides                                     |
| Layers / thickness                            | 2, 4, 6 / 0.8-1.6 mm                                   | 1-32 / any                                            |
| Board size                                    | 10 x 10 to 470 x 500 mm                                | 70 x 70 to 460 x 500 mm (smaller boards need a panel) |
| Quantity                                      | 2-50                                                   | 2-80 000                                              |
| Smallest package                              | 0402                                                   | 01005                                                 |
| Minimum IC pitch / BGA pitch                  | 0.4 mm / 0.5 mm                                        | 0.35 mm / 0.3 mm                                      |
| Edge rails and fiducials                      | not needed                                             | needed                                                |
| Castellated holes, gold fingers, edge plating | no                                                     | yes                                                   |
| Setup fee                                     | USD 8.18                                               | USD 25.56 (one side), USD 51.12 (two sides)           |
| Stencil                                       | USD 1.53                                               | USD 8.21 (one side)                                   |
| Feeder loading fee                            | USD 3.07 per extended part type                        | USD 1.53 per part type (basic and extended)           |
| Hand soldering (THT)                          | USD 3.58 per order plus about USD 0.016 per joint      | same                                                  |
| X-ray (BGA, QFN, LGA; automatic)              | USD 1.64 per component for 1-10 boards, less at volume | same                                                  |

Rules that follow:

- Economic assembly means a single-sided board: every part JLCPCB places sits on one side (normally the top); only
  hand-fitted parts go on the other side.
- QFNs at 0.4 mm pitch and 0402 passives are the Economic limit. Use 0402 or larger; no 0201.
- Boards under 70 x 70 mm need a panel for Standard assembly, not for Economic.
- In Economic assembly, the per-type loading fee is what makes extended parts expensive (section 3).

## 3. Part selection (while drawing the schematic)

1. Every part JLCPCB places gets an `LCSC` field with its C number. Check stock in the JLCPCB parts library when you
   choose it, and note the class (Basic, Preferred extended, Extended).
2. Prefer Basic, then Preferred extended, then Extended.
   - Basic parts carry no loading fee.
   - JLCPCB's FAQ says Preferred extended parts are exempt from the loading fee in Economic assembly (re-check).
   - Every unique Extended part type costs the loading fee in Economic assembly.
3. Consolidate values: one pull-up value (4.7k or 10k), one bulk MLCC value, one transistor type for two similar
   positions, wherever the circuit allows. That saves fees and feeder changes.
4. The package must match the footprint: the LCSC part's package (0402 or 0603, SOT-23 or SOT-23-6, QFN body size and
   exposed pad) must be the KiCad footprint's. Check the land pattern against the datasheet for anything that is not a
   standard chip part.
5. MLCC DC bias: a 10 uF X5R 0805 at 12 V keeps only about 4 uF. Choose voltage rating and size for the effective
   capacitance, and write the reason in the BOM notes.
6. Power ratings: check each resistor's dissipation (a pull-up to 12 V can need a 1206), and each MOSFET's on-resistance
   and package thermal limit.
7. Hand-fitted parts (connectors from your own stock, expensive or large parts, bottom-side parts) are marked in the
   schematic, so updating the board from the schematic does not reset them: Exclude from BOM, Exclude from position
   files, and an `Assembly` field (`JLC` or `hand`) that documents the intent.
8. Parts not fitted: mark the symbol DNP; `kicad-cli sch export bom --exclude-dnp` and `pcb export pos --exclude-dnp`
   leave it out.
9. Keep connectors cheap: through-hole connectors JLCPCB solders by hand cost labour; fitting them yourself is free.
   Which connectors, switches and capacitors to take, and that a saving never decides against a better capacitor, is in
   `design-rules.md` ("Parts and connectors").

Looking parts up by script: see the jlcsearch entry in `gotchas.md`.

## 4. Order checklist

- Production files, all regenerated from the saved board and schematic (`kicad-versions-and-backends.md` lists the
  commands): Gerbers for every layer used, PTH and NPTH drill files, the zip, the BOM and the position file (CPL).
- PCB settings: layers, thickness 1.6, the stackup for 4-layer boards, finish, via covering. "Remove order number" (or
  "specify a location") when the silkscreen has no room.
- PCBA settings: Economic, top side, quantity. Upload BOM and CPL, then check the rotation preview for QFN pin 1,
  SOT-23 and SC-70 parts, diodes, LEDs and polarised capacitors: KiCad and JLCPCB can differ by 90 or 180 degrees.
- After any change to the board or the schematic, export again. The exports read the saved files only.

## Open discrepancies

The board-rules module of an earlier board built with this tooling (`fab_rules.py`, which writes the KiCad board
settings and a `.kicad_dru`) uses its own JLCPCB values. Both agree on every JLC minimum. They disagree on these design
values; neither side is resolved here.

| Item                                                  | This file (design to)                  | `fab_rules.py`                                                                                 | KiCad setting                                   |
|-------------------------------------------------------|----------------------------------------|------------------------------------------------------------------------------------------------|-------------------------------------------------|
| Via drill / diameter                                  | 0.2 / 0.45 (0.3 / 0.6 for power)       | 0.30 / 0.60 for every via                                                                      | `min_through_hole_diameter`, `min_via_diameter` |
| Via annular ring                                      | 0.125                                  | 0.15                                                                                           | `min_via_annular_width`                         |
| Hole to hole                                          | 0.25 (via to via); pad to pad no value | 0.50 for every hole                                                                            | `min_hole_to_hole`                              |
| Hole to copper                                        | 0.2 (via hole to track)                | 0.30 for every hole                                                                            | `min_hole_clearance`                            |
| PTH hole to track                                     | 0.35                                   | 0.30 (`min_hole_clearance`)                                                                    | template rule                                   |
| Plated holes up to 0.5 mm inside a pad (thermal vias) | PTH annular ring rule (0.18 min)       | treated as vias: annular ring 0.15                                                             | `.kicad_dru` rule                               |
| Silkscreen line width                                 | `min_text_thickness` 0.15              | states KiCad has no DRC constraint for silk line width; lines are widened by the build instead |                                                 |

Adapted from `reference_jlcpcb.md` of forstnernoqq/kicad-claude-skills (Unlicense); see `THIRD_PARTY_NOTICES.md`.
