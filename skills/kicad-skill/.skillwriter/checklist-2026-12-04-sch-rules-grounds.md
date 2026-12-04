# Review: ground and rail names state the missing stock symbols

## references/schematic-readability.md

- [x] Changed text: rule 25 says the stock `power` library has no `3V3` symbol and quotes the `LookupError` of
      `sheet.power("3V3", at)`; rule 26 says `GNDA` and `GNDD` are KiCad's names for the grounds most guides call
      `AGND` and `DGND`, that the stock library has no `AGND`, `DGND` or `PGND` symbol, and quotes the `LookupError`
      of `sheet.power("AGND", at)`.
- [x] Executed: `SymbolLibrary().load("power:AGND")` raises `LookupError("power:AGND: no symbol 'AGND' in library
      'power'")`, and `load("power:3V3")` raises `LookupError("power:3V3: no symbol '3V3' in library 'power'")`; the
      quoted texts are the part after the `power:<name>: ` prefix.
- [x] Quote-back (haiku): asked what to write for guide names AGND / DGND and what `sheet.power("AGND", at)` and
      `sheet.power("3V3", at)` do, it answered `GNDA` / `GNDD`, `LookupError`, `+3V3`, quoting both new sentences
      verbatim.
- [x] Gaps reported and decided:
  - Whether the quoted error text is the exact message (haiku) - declined: it is the measured message after its
    `power:<name>: ` prefix, recorded above.
  - Whether `GNDPWR` is refused like `AGND` (haiku) - declined, covered: rule 26 names it among "the library's
    symbols".

Tiers: haiku, quote-back 1 cell.

Decisions: d-20261204-29255983
