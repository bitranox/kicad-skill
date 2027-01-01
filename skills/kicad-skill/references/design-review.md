# Design review

The contract for a design review of a board made with this skill: which checks it must account for, what counts as
evidence, and what the report must contain.

## Review contract

When the user asks for a design review, a complete report, a ready-to-fab assessment or anything equivalent, running
one or two checks and summarising them is not a review. A review here:

1. Runs every check below that applies to the files present, and says for each one whether it ran, was skipped, or
   failed, with the reason for every skip or failure.
2. Calls something verified only with the evidence beside it: the command that ran, its exit code, and the count or
   output it produced. A check that was reasoned about but not run is reported as not run.
3. Triages each finding before raising it to a blocker: is it a real defect, an expected artefact of the layout (for
   example a test point that is meant to be unconnected), or a false positive of the check? Say which, and why.
4. States a gap as a gap. A check that could not be done limits the confidence of the verdict, and the report says by
   how much; it is never left out silently.

## Minimum checklist

Account for every item in the report.

| Check | How | Passes when |
|---|---|---|
| ERC | `kicad-cli sch erc --format json --severity-all --exit-code-violations -o erc.json <root>.kicad_sch` | 0 errors; every warning listed and explained |
| DRC with schematic parity | `kicad-cli pcb drc --format json --schematic-parity --severity-all --exit-code-violations -o drc.json <board>.kicad_pcb` (add `--refill-zones` when the board has zones) | `violations`, `unconnected_items` and `schematic_parity` empty, or each remaining item explained |
| Custom rules active | the `<board>.kicad_dru` (for example from `templates/jlcpcb_2layer.kicad_dru`) sits beside the board, and a planted rule that must fire does fire | the planted rule appears in the DRC JSON; then remove it |
| Schematic and board netlists equivalent | export the schematic netlist (`kicad-cli sch export netlist`) and compare its joined pin groups with the board's netlist, net names ignored (`schematic-readability.md` shows the comparison) | the sets of pin groups are identical |
| BOM sanity | `kicad-cli sch export bom` with the fields Reference, Value, Footprint, LCSC (or MPN), DNP | every fitted part has a value, a footprint and an ordering number; DNP and hand-fitted parts are marked as such |
| Fab outputs present and current | regenerate Gerbers, drill, position file and BOM from the committed board and schematic; compare with the committed outputs | every output exists, and a fresh export differs from the committed one at most in date lines and render noise (`gotchas.md`) |
| Placement rules | the numbered rules in `pcb-placement.md`: DRC for the DRC rules, a measurement from the pad positions for each drawer rule with a number (decoupling distance, pad-to-edge distance, distance of hot parts) | every rule met, or the exception stated with its reason |
| Design rules | the checklist at the end of `design-rules.md`, line by line | every line answered with a number, a command's answer or "looked at", or the exception stated with its reason |
| 3D render looked at | `kicad-cli pcb render --side top` and `--side bottom`, then open the images | a person or the reviewer has looked at them: part orientation, polarity marks, connectors at the edge, nothing floating |
| Datasheet check of critical parts | for regulators, power transistors, ICs and connectors: pinout against the symbol and footprint, absolute maximum ratings against the circuit's worst case, land pattern against the recommended one | each critical part named with the datasheet section read; parts not checked are listed as not checked |
| Fab rules | board settings and net classes against `fab-jlcpcb.md` (or the chosen fab) | every design-to value met, or the exception stated |

If an item does not apply, say why. If it was skipped, say why. If it failed, say how that limits the verdict.

## Report

A review without these parts is incomplete:

- Verdict: ready for fabrication, ready after the blockers are fixed, or not ready.
- Blockers table: each blocker with its location (reference, net or coordinates), the evidence, and the fix.
- Verification basis: per check, the command, its exit code and the result; per datasheet check, the document and the
  section read.
- Findings triaged as expected or false positive, with the reason.
- Checks skipped or failed, with the reason and what that leaves open.

## Common failure modes

- Running ERC and DRC and calling that a complete review.
- Reporting raw check findings without asking whether they are expected for this layout.
- Writing "verified" or "per datasheet" without having read the datasheet or run the check.
- Leaving out the netlist comparison, the fab-output regeneration or the render without saying so.
- Trusting a check's exit code alone: `kicad-cli` exits 0 with violations unless `--exit-code-violations` is given, and
  a custom rules file it cannot parse is ignored without a message (`gotchas.md`).
- Writing a report without a verdict, a blockers table or a list of skipped checks.

Adapted from the design-review contract in the `kicad` skill of aklofas/kicad-happy (MIT); see
`THIRD_PARTY_NOTICES.md`.
