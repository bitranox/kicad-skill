# Skill review, 2026-12-19: untangle turns a part with its capacitors

Type: reference skill (a workflow step). Change: step 6 of `references/pcb-placement.md` says a part turns together
with its decoupling and bulk capacitors about its own centre, that the crossings are counted with them moved, where
the result names them (`caps_along`), and what happens when one cannot come along (`no_room`, no push-aside).
`SKILL.md` is unchanged (it does not name untangle).

## Commands executed

- [x] `tests/test_pcb_untangle.py` (21 tests): U1 turned with C1 (100n) and C2 (47u), each keeping its supply pad's
      distance to pin 8 (C1 2.5 mm before and after); the written board's crossings and length equal the plan's;
      no courtyard finding; `no_room` for a cap landing on another part, off the board, locked, or fixed; a part on
      the other side does not block.
- [x] Mutation battery (`mutation_arm.py --battery`, 7 arms): no caps along, no fit check, no movable check, courtyards
      not turned, side ignored, off-board ignored, placer turning each cap about its own centre: all KILLED by an
      assertion.
- [x] Every claim checked against the code: group = `decoupling_of(roles)` for the part (`domain/pcb/roles.py`),
      turned about the part's courtyard centre (`untangle._State.turned`, `Placer.untangle` replays `steps`); fit =
      `on_board` and no courtyard overlap on the same side (`untangle._caps_fit`); locked/fixed/edge/hole caps refuse
      (`untangle._movable`).
- [x] No added line is past 120 columns; the page stays ASCII.

## Probe (text only, haiku and opus, 4 cells)

- [x] RED (2 cells, three questions: where the caps go, caps landing on a part, a locked cap): both answered NOT
      STATED for the first two; haiku said a locked cap does not stop the turn.
- [x] GREEN (2 cells, the three plus "is room made by moving neighbours" and "are crossings counted before or after"):
      all five answered by quote on both tiers.
- [x] Gaps closed after GREEN: "`caps_along` lists them" could bind to the crossings, and `no_room` was not said to be
      part of the result (opus); now "the result's `caps_along` names those capacitors" and "the result's `no_room`
      names it".
- [x] Gaps declined: the caps' exact coordinates (the sentence "keeps its place at the pin it serves" is the rule a
      reader needs; the coordinates are the docstring's).

Decisions: d-20261219-fcae5c47
