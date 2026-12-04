# Review: Sheet draws no-connect flags and PWR_FLAG (OPEN-WORK [40], the ERC gaps)

## references/schematic-readability.md

- [x] Changed text: convention 9 (a no-connect on every unused pin with `sheet.no_connect`, a
      `PWR_FLAG` on a connector-fed rail with `sheet.power_flag`, why a passive pin drives
      nothing), two API bullets (`no_connect(at)`, `power_flag(at, rotation=0)` and why never
      `power("PWR_FLAG", at)`), the `problems()` bullet (a pin the netlist leaves open is no
      problem; the new flag problems), and the "does not do yet" line, which keeps only
      hierarchical sheets and hierarchical and global labels.
- [x] Every call the text names was executed: `kicad-cli sch erc` (10.0.8) on a generated sheet
      reported `power_pin_not_driven` twice without flags and none with two `power_flag` calls,
      and `pin_not_connected` twice without no-connects and none with two `no_connect` calls
      (tests/test_schematic_erc_kicad_oracle.py). `power("PWR_FLAG", at)` on the GND rail gave
      `problems()` = `label PWR_FLAG sits on net GND (C1.2, R2.2, U1.2)`; `power_flag` at the same
      point gave none.
- [x] RED (opus, haiku), old text, a sheet with an unconnected U3 pin 7 and a +12V rail fed by a
      connector: both added no code, quoting "`Sheet` does not draw no-connect flags yet" and "A
      design that needs them is split by hand or finished in KiCad."
- [x] GREEN (opus, haiku), new text, same scenario: both wrote `sheet.no_connect(u3["7"])` and
      `sheet.power_flag((76.2, 30.48))`, quoting convention 9 verbatim, and kept away from
      `power("PWR_FLAG", ...)`.
- [x] Gaps reported and decided:
  - Whether "a pin left unconnected" in `problems()` blocks a pin the netlist leaves open (RED,
    both tiers) - closed in the `problems()` bullet.
  - Whether a connector's passive pin drives a rail (RED) - closed in convention 9.
  - Whether `power("PWR_FLAG", ...)` works (RED, haiku) - closed in the `power_flag` bullet.
  - "Through a connector or another sheet" against "no hierarchical sheets" (GREEN, haiku) -
    closed by dropping "or another sheet"; the haiku re-probe on the final convention 9 wrote
    `sheet.power_flag((76.2, 30.48))` and quoted it verbatim with no new gap on that point.
  - Which point of the rail to flag, one flag per rail or per connector (GREEN, both tiers) -
    declined: a placement judgement the reference leaves to the drawer; any point the bullet
    lists is accepted by `problems()` and by ERC.
  - Call order against `position_on_page()`, `write()` and `force`, ERC flags and severities, and
    that an empty `problems()` is no ERC pass (GREEN, opus) - declined, covered on the same page:
    "call it after drawing", the `write(path, force=False)` bullet, and step 4 of "Restructuring
    a netlist-style schematic" (the `kicad-cli sch erc ... --exit-code-violations` line).

Tiers: opus and haiku, RED 2 cells, GREEN 2 cells, re-probe 1 cell (haiku).

Decisions: d-20261204-35d1b627
