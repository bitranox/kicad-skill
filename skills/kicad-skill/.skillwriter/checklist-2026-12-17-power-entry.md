# Skill review, 2026-12-17: the power entry chain widens with no option

Type: reference skill (a workflow step and its lookups). Change: step 11 of `references/pcb-placement.md` says the
power entry chain (rule 16) widens with no option, defines the chain and the edge connector it ends at, names what
ends it, where `data.entry_nets` and `data.notes` report it, and gives the run-once advice its measured reason.
`SKILL.md` is unchanged (it names the command only).

## Commands executed

- [x] `kicad-skill board finish-tracks BOARD --json` with no `--net` on a copy of the SMD pwm board: rc 0, answer
      `yes`, `data.entry_nets` `["VIN_FUSED", "VIN_RAW"]`, note "VIN_RAW, VIN_FUSED: power entry chain from J1 through
      F1, D1 to VIN", VIN_FUSED 3/3 and VIN_RAW 1/1 widened, pours 99.3% and 99.2%, DRC 0/0.
- [x] The same on the THT fixture through `tests/test_board_finish_kicad.py`: `entry_nets` and the note asserted,
      VIN_FUSED kept, VIN_RAW left with "no track of it can grow".
- [x] Three runs in a row on copies of both boards: THT run 2 widens nothing, run 3 writes nothing; SMD widens again
      on runs 2 and 3 (VIN_FUSED 0.6 to 3.0 mm), GNDD keeps 97.8% of the routed board, DRC 0/0 throughout. This is
      the "on one board ... on another ..." sentence.
- [x] Every claim checked against the code: series parts `(?:F|D|L|FB)\d+` on exactly two nets, neither ground
      (`domain/pcb/entry_chain.py`, `_SERIES`, `_graph`); edge connector = `J`/`P` reference whose footprint is no
      pin header, pin socket, IDC box header or test point (`roles.py:79-81`, `is_edge_connector`); pins guessed
      from supply-like names on an IC with no typed pin, with a note (`roles.py:366-368`); `entry_nets` is always a
      list (`board_finish.FinishData`).
- [x] No added line is past 120 columns; the page stays ASCII.

## Probe (text only, `claude -p`, haiku and opus, 6 cells)

- [x] RED (2 cells, four questions: chain with no option, pull-up to a terminal, why run once, where the chain is
      reported): both said `--net 'VIN_*'` is needed, gave the old reason for running once, and answered NONE for
      where the chain is reported.
- [x] GREEN (2 cells): all four answered by quote ("The power entry chain (rule 16) widens too, with no option",
      "A resistor never passes the chain on", "Run it once: where room is left, ...", "`data.entry_nets` names the
      chain's nets ..."). Gaps closed: pin type names (`power_in`, `power_out`), `data.nets` one entry per net tried,
      order of `--net` nets, what an edge connector is, other parts end the chain (MOSFET, three nets) with `--net`
      for the nets beyond, name-guessed supply pins, `entry_nets` empty when there is none.
- [x] Final (2 cells, the four questions plus a MOSFET in the chain, a pin header as the inlet, a supply straight from
      the connector): all seven answered by quote on both tiers; nothing the RED run answered correctly was lost
      (the pull-up stays a signal in every cell).
- [x] Gaps declined:
      - how the tool recognises an edge connector beyond the page's definition: the rule is the role reader's
        (`roles.py:23-27`), and a misjudged connector shows in `data.entry_nets`;
      - a supply straight from the connector: answered correctly by inference from "(empty when there is none)"
        and pinned by `test_a_supply_net_that_comes_straight_from_the_connector_has_no_chain`;
      - nets beyond a MOSFET seen from the connector side: "name the nets beyond it with `--net`" covers it, both
        tiers named both nets;
      - whether `--max-width` and the caps apply to chain nets: the ceiling sentence applies to "the nets it
        matches", any net, and both tiers read it so;
      - rule 16 lists more parts than the chain passes (TVS, bulk capacitor): consistent, a part with a ground pad
        never joins two chain nets;
      - no guard against a second run: user decision 2026-12-17 accepted repeat runs as bounded by the ceiling;
      - how the result is delivered: SKILL.md, "Read every answer the same way"; MCP parameter names: the
        `board_finish_tracks` tool text.

Decisions: d-20261217-376403f0, d-20261217-cdfa4ea9
