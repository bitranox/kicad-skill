# MCP tools

The MCP tool of each CLI command and the fields it takes. A tool does what its command does and returns the same
envelope, so read the answer as the skill's SKILL.md says ("Read every answer the same way"). A field stands for the
option of its name; `kicad-skill <command> --help` says what it means. `force` is `--force`: it gets past uncommitted
changes, never past a file open in KiCad or one that changed during the call.

| Tool                     | CLI command                       | Arguments                                                                                                                           |
|--------------------------|-----------------------------------|-------------------------------------------------------------------------------------------------------------------------------------|
| `version`                | `version`                         | none                                                                                                                                |
| `erc`                    | `erc`                             | `schematic`, `fail_on: error or warning`                                                                                            |
| `drc`                    | `drc`                             | `board`, `schematic_parity`, `fail_on`                                                                                              |
| `drc_refill`             | `drc --refill-zones --save-board` | `board`, `schematic_parity`, `fail_on`, `force`                                                                                     |
| `netlist_same`           | `netlist same`                    | `first`, `second`                                                                                                                   |
| `netlist_export`         | `netlist export`                  | `schematic`, `output`, `force`                                                                                                      |
| `schematic_check`        | `schematic check`                 | `schematic`, `netlist`, `fail_on`                                                                                                   |
| `schematic_review`       | `schematic review`                | `root`, `review: {netlist, llm_model, llm_max_usd}`                                                                                 |
| `schematic_apply_review` | `schematic apply-review`          | `proposal`, `accept`, `force`                                                                                                       |
| `bom`                    | `bom`                             | `source`, `output`, `force`                                                                                                         |
| `fab_export`             | `fab export`                      | `board`, `folder`, `netlist`, `positions`, `render: none, basic or high`                                                            |
| `jlc`                    | `jlc`                             | `board`, `schematic`, `folder`, `lcsc_field`                                                                                        |
| `jobset_run`             | `jobset run`                      | `project`, `jobset`, `output`, `stop_on_error`, `force`                                                                             |
| `route_setup`            | `route setup`                     | none                                                                                                                                |
| `route`                  | `route all`, `nets`, `component`  | `board`, `request` (below), `force`, `keep_partial`                                                                                 |
| `route_undo`             | `route undo`                      | `board`, `scope: nets or components`, `names`, `power_nets` (patterns), `force`                                                     |
| `net_rename`             | `board rename-net`                | `board`, `old`, `new`, `force`                                                                                                      |
| `footprint_move`         | `board move`                      | `board`, `move: {reference, x, y, rotate, about, roles, netlist, keep}`, `force`                                                    |
| `board_place_auto`       | `board place-auto`                | `board`, `place: {netlist, roles, fixed, seeds, jobs, repair_search, repair_llm, llm_model, llm_max_usd, place_only}`, `force`      |
| `board_align_parts`      | `board align-parts`               | `board`, `request: {netlist, roles, fixed, rows, plug_room, row_gap, keep_start, seeds, jobs, finish_at_most, place_only}`, `force` |
| `board_review_placement` | `board review-placement`          | `board`, `review: {roles, netlist, llm_model, llm_max_usd}`                                                                         |
| `board_apply_review`     | `board apply-review`              | `proposal`, `accept`, `force`                                                                                                       |
| `board_problems`         | `board problems`                  | `board`, `files: {roles, netlist}`                                                                                                  |
| `board_area`             | `board area`                      | `board`, `x`, `y`, `radius`, `files: {roles, netlist}`                                                                              |
| `board_area_render`      | `board area --render`             | `board`, `x`, `y`, `output`, `radius`                                                                                               |
| `board_nearest_fit`      | `board nearest-fit`               | `board`, `reference`, `x`, `y`                                                                                                      |
| `board_pour_check`       | `board pour-check`                | `board`, `nets`                                                                                                                     |
| `board_apply_moves`      | `board apply-moves`               | `board`, `moves: {moves, roles, netlist, keep}`, `force`                                                                            |
| `board_draw_routes`      | `board draw-routes`               | `board`, `routes: {routes, roles, keep}`, `force`                                                                                   |
| `board_steer_routes`     | `board steer-routes`              | `board`, `steer: {passes, keepouts, keep_away, roles, keep}`, `force`                                                               |
| `board_route_blocks`     | `board route-blocks`              | `board`, `request: {roles, netlist, blocks, margin, remove, clear_loose}`, `force`, `keep_partial`                                  |
| `board_redraw_tracks`    | `board redraw-tracks`             | `board`, `request: {nets, widths, via_price}`, `force`                                                                              |
| `board_finish_tracks`    | `board finish-tracks`             | `board`, `max_width`, `nets`, `keep_pour_percent`, `force`                                                                          |
| `board_round_bends`      | `board round-bends`               | `board`, `force`                                                                                                                    |
| `board_ground_vias`      | `board ground-vias`               | `board`, `request: {nets, spacing, via, rings, holes, remove}`, `force`                                                             |
| `board_place_texts`      | `board place-texts`               | `board`, `texts: {pins, parts, table, hide}`, `force`                                                                               |
| `board_place_labels`     | `board place-labels`              | `board`, `refs`, `force`                                                                                                            |

`board judge-moves`, `schematic judge-changes`, `config` and the other commands not in the table are CLI only.

The objects whose fields need more than a name:

- `route`: `request: {scope: all, nets or components, names, reroute, rules, one_pass, roles, supply_width}`, with
  `rules: {track_width, clearance, via_size, via_drill, power_nets, escalation, rip_existing}`. `names` holds the nets
  or the references; `one_pass`, `roles` and `supply_width` belong to the scope `all`.
- `footprint_move`: `x` and `y` together or neither; `about` is `centre` (default) or `origin`. `roles`, `netlist` and
  `keep` (`better`, the default, or `always`) are for a part of a routed block and have no effect on any other.
- `board_apply_moves`: each entry of `moves` is `{reference, shift, rotate, caps_along}` for a part or `{block, ...}`
  or `{parts, ...}` with the same three fields for a group. `keep` is `better` or `always`.
- `board_align_parts`: `fixed` is a list of references, `rows` a list of lists of them, one list for each row to hold;
  `plug_room` and `row_gap` are mm. `plug_room` is one figure for every connector and switch; left out, each gets the
  room of its type ("Room for a plug, by type" in [design-rules.md](design-rules.md)). `data.plug_room_asked` says which
  held, `data.plug_room` and `data.plug_room_standing` name each pair that lacks some, with `plug`, the part that wants
  it, its `family`, `wanted` and `missing`. `data.before` and `data.after` hold the same figures, `data.worth` says why the
  placement was worth writing, `data.not_written` why nothing was. The lists of what is left to you are in
  [design-rules.md](design-rules.md), "Placement"; the way before and after it is "Parts into rows" in
  [pcb-placement.md](pcb-placement.md).
- `board_redraw_tracks`: `widths` is an object, `{net: mm}`; `via_price` is the way round, in mm of track, that saves a
  via. What its answer means is in [pcb-placement.md](pcb-placement.md), step 11.
- `board_draw_routes`, `board_steer_routes`: the entries of `routes` and `passes` are in
  [pcb-placement.md](pcb-placement.md), step 10; the object of `board_place_texts` is in its step 14, with what
  `not_placed`, `at_plug`, `labels_hidden_for_names` and `labels_left_hidden` in its answer mean.
- `schematic_review` and `schematic_apply_review` run only the project's own generator
  ([schematic-readability.md](schematic-readability.md), "The schematic review").
