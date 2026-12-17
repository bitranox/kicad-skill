# Skill review, 2026-12-17: finish the tracks before the round bends

Type: reference skill (a workflow step and its lookups). Change: `references/pcb-placement.md` gets step 11 (finish the
tracks: centring, then widening the supply nets) and the round bends become step 12; `SKILL.md` gets
`board finish-tracks` / `board_finish_tracks` in the command list and in the line before the final checks, and drops
`board_review_placement`'s argument shape, which step 8 of the page states word for word (the file must stay under
20000 characters).

## Commands executed

- [x] `kicad-skill board finish-tracks BOARD --net 'VIN_*' --keep-pour 90 --max-width '+5V=2.5' --json` on a copy of the
      THT fixture: rc 0, answer `yes`, 3 pieces in `data.centred` with `data.centring_kept` true, `+5V` at cap 2.5,
      `VIN_FUSED` widened through `--net`, `VIN_RAW` named with its `reason`, `data.grounds` with pieces and area.
- [x] The same command again on the finished copy: 10 of 51 `+5V` pieces grew again, which is what "Run it once"
      states.
- [x] Every claim checked against the code: supply is `power_in`/`power_out` on a non-ground net
      (`domain/pcb/roles.py:14`), ground is a name holding `GND` or starting with `VSS` (`roles.py:239`), a ceiling
      replaces only the 3.0 mm (`widen_tracks.WidthCaps.of`, width = least of twice the width, the cap and the room),
      `--net` widens any net it names (`board_finish.finish_board_tracks`, `named`), the centring is judged as a whole
      before the widening (`board_finish._centre_all`).
- [x] "adds no width step that round-bends would have to skip": after finishing, the supply nets of both pwm boards
      have no width step at a joint without a pad or via that the routes did not already have (THT 15 as routed, all
      kept apart by design; SMD 0); a second round-bends pass rounds nothing more on either board.
- [x] No line added is past 120 columns; the pages stay ASCII; SKILL.md is 19980 characters.

## Probe (text only, `claude -p`, haiku and opus, 8 cells)

- [x] RED (2 cells, five questions): both answered NONE to all five (command and place, width limits, the power entry
      chain, where a refusal is named and the pour rule, which tracks never widen).
- [x] GREEN 1 (2 cells): both quoted the step, its limits, `--net 'VIN_*'`, `data.nets` and the pour rule. Gaps closed:
      what `--max-width` replaces, pattern syntax and repetition, the `--keep-pour` direction, a ground net with a power
      pin, whether widening blocks round-bends (it did per piece: the build changed to one width per run, user decision
      2026-12-17), re-running after a re-route, the answer for a partial result, the centring kept as a whole.
- [x] GREEN 2 (2 cells, nine questions by direct quote): all nine quoted on both tiers. Gaps closed: a second run
      widened the widened tracks again (measured, the text now says run once and go back to the committed board),
      `--net` on a ground or signal net, what one change is, each net on top of those kept.
- [x] GREEN 3 (2 cells, five questions): all five quoted on both tiers. Gaps closed: how to go back and what that
      drops, centring runs first, how ground is told from supply.
- [x] GREEN 4 (2 cells, the three points touched last): all three quoted on both tiers; no new undecided gap.
- [x] Nothing the RED answers had right is missing from GREEN.
- [x] Declined: the MCP argument shapes (the tools carry their own schema; the decline of the round-bends review
      holds), the list of `reason` texts (read from `data.nets`), how to find the commit and that the board must be
      committed again after `git checkout` (SKILL.md, "Change part of a board": "Commit between steps"), ground names
      such as `0V` or `COM` and the case of the name test (the roles reader decides ground for every board command,
      `roles.py:239`; not part of this step), tie order between nets of one width (by name; it changes no limit), the
      syntax of routing one net (SKILL.md, "Change part of a board").

Decisions: d-20261217-9e1342a5, d-20261217-e64eb198, d-20261217-83563363
