# Changelog

All notable changes to this project will be documented in this file following
the [Keep a Changelog](https://keepachangelog.com/) format.


## [Unreleased]

## [0.14.0] - 2027-01-01

### Added

- `board align-parts` (MCP: `board_align_parts`) puts the parts of a placed board into straight rows and columns, turned
  alike and evenly apart, near where they stood, and routes the board anew. It is a tidying step for a placement that is
  good already; `board place-auto` places a board that has none. `figure` in `data.before` and `data.after` counts what
  the eye meets: lines, parts turned otherwise, uneven steps. Lower is calmer.
    - It is written only when it is worth it: the figure is at least 10% lower, or plugs get room the board lacked at a
      figure no higher (`data.worth`). Otherwise the answer is `no`, "already as calm", and nothing is routed.
    - A placement counts only when it is calmer and loses nothing the board had: no new finding of the placement lint, no
      capacitor too far from its pin, no longer airwires, no less copper for cooling, and no plug that lacks
      more room in all than it did, though another part may stand near it now. The best is
      routed, drawn anew, given its ground vias and names and checked by KiCad's DRC and `board pour-check`; when one
      leaves a connection open or a new error, the next is tried (`--finish-at-most`, default 4). Print is asked before
      the routing: one with a new silk finding that the project rates as an error ends there.
    - A net keeps the width its tracks had where that width has a way; `skipped` names one that came out narrower, with
      both widths. An error of a part, the print or the outline that the board had before ends no placement while it is
      between the same two items; one with a track, a via or a pour always does.
    - A screw ring on a net not known as a ground by its name (`MASSE`) could not be laid again, so the run ends before
      its search and says so. `skipped` names a net like that when it had ten vias or more and lost over half of them.
    - The supply pins `--netlist` names go onto the board's pads as pin types, as `board place-auto` writes them.
    - The board is written once, at the end, and only when it, its project and its rules file are as they were read.
      An interrupt leaves the folder as it was.
    - Parts that are locked, named by `--fixed`, on or over the edge, on the back, hot, an IC or a mounting hole stay:
      `data.standing` says which and why. `--row R1,R2,R3` asks for a row.
    - Every loose track goes. Routed blocks, locked tracks and tracks in a group of your own are refused before anything
      runs, and so are a board of more than two copper layers and an outline that is no rectangle.
    - A connector or switch keeps the room its type needs, at its long sides and at its short ends: a ribbon cable
      header with latches needs much at its ends, a JST VH at its sides, a screw terminal little anywhere. The table, with
      what is sourced in it and what is an estimate, is in the skill's `design-rules.md`. Beside a low chip part less is
      enough where the plug passes over it. A round or slanted neighbour counts by its outline, a mounting hole as round.
      `--plug-room N` asks for one figure everywhere instead. Each pair that lacks
      room is named with the type it was judged by, the room wanted and what is missing.
    - `--place-only` writes the best placement without its tracks and routes nothing.
    - It takes long: 5 to 20 minutes for the search on boards of about 45 to 65 parts on a busy computer, and 2.5 to 10
      minutes for each placement that is finished (measured with `--jobs` 2 and 4).
    - `data.edge_gap` names a gap in the row of ground vias along the edge that grew, and `data.texts_note` tells of
      printed texts that stayed where they were.
    - When nothing is written, `data.not_written` says whether no calmer placement was found, what the best ones missed,
      or at which step and why each one ended that was routed.
- The skill has a page of standing design rules, `references/design-rules.md`: schematic, parts and connectors,
  placement, tracks, vias, ground and heat, silk print, gate and pin swaps, showing a result, which rule wins when two
  collide, and a checklist. SKILL.md sends the reader there before anything is drawn, placed or routed. The other pages
  agree with it: one common ground instead of a split one, all connectors on one side, rows in line before a slightly
  shorter route, DIP switches instead of jumpers, round bends, and the function printed at
  every connector pin, switch, pot and LED.
- `board route-blocks` (MCP: `board_route_blocks`) routes each schematic block of a placed board alone, on a cut-out of
  its own area, and copies its tracks and vias back locked, in one KiCad group with its parts (`block:NAME`). Each block
  is judged on its cut-out and on the board, and once more on a throwaway copy finished as `route all` does. A block
  with a fault is reported and left off; `--keep-partial` writes it all the same. Ground nets stay with the pours.
    - `held_back` lists what belongs to no block of the run and keeps the board from being written without
      `--keep-partial`: a ground fault on a part of no routed block, a DRC error the ground repair causes, a net of a
      block routed before that connects only without the new copper, and a connection that only the trial opens beside
      several new blocks. When a block came off for a fault of its own, this
      is judged on the board without it.
    - A ground fault the board had before is held against nobody only when a second trial, without the new copper,
      leaves it too; `skipped` names the pad.
    - A connection the board had that a block's copper opens, such as a supply pour its track cuts or a pad it walls
      in, is a fault of the block when the trial does not join it again and does not lose it without the new copper
      too. Connections are compared, not how many are open.
    - A ground pad a block cuts off a pour on an inner layer is its fault too; every copper layer is read. A ground net
      that stays open while its zones hold no copper is named in `skipped`: its pads cannot be judged.
    - Open connections are judged although the board's project sets `unconnected_items` to ignore; the project file
      is not changed.
    - A closed outline a part draws on `Edge.Cuts` (a slot) is a hole of the cut-out, and tracks keep clear of it. An
      open line there is refused, the part named.
    - `left_for_route_all` and `nets_left_for_route_all` list what stays open on the written board until `route all`
      runs: the ground pads; and the heat parts' tab nets and the nets whose pour a block cut.
    - `--remove NAME` takes a block's group and copper away, so it can be routed again. Copper that the group of a
      block you did not name lists too is not deleted: it stays that block's, and `skipped` names it.
    - Old ground vias give way to a block. An unlocked one outside every block group is no obstacle, and those that
      touch a written block's copper or lie closer to it than the board's rules allow are deleted; `deleted_ground`
      counts them per net. Every other ground item stays: tracks, arcs and locked vias are obstacles. A block left off
      deletes nothing, and `--remove` does not bring a deleted via back.
    - `--clear-loose` deletes every track, arc and via outside the block groups, locked ones too, ground copper left
      out, and names what it deleted per net. A group of your own that held some of it keeps its name and its other
      members.
    - A board that was opened in KiCad or edited since the command read it is not written, `--force` or not; `refused`
      holds the reason beside what the run found.
    - A `block:` group that holds another group is refused, both named.
    - A roles file that names the block of some parts only, given without a netlist, does not make a whole routed block
      look broken: whether its group holds exactly its parts is then not checked, and `skipped` says so.
    - `board round-bends` and `board finish-tracks` keep routed blocks whole. They refuse a board with a broken block
      group, and do not write a result on which a block lost copper, a lock or a part (`not_written` names it). No arc
      joins tracks of two KiCad groups, or of a group and none: that corner stays angular, named in `left`. `skipped`
      says when the parts of the block groups were not checked.
    - `route`, `route undo`, `--reroute`, `board steer-routes` and `board draw-routes` keep routed blocks whole. They
      refuse a board with a broken block group before the router is built, lock all of a block's copper before the
      router starts, and do not write a result on which a block lost something, `--keep-partial` or `--keep always`
      or not.
    - `route undo` leaves a net a block holds copper of as it is and names it in `skipped`, with the block and the way
      out; an undo of such nets alone is refused. `--reroute` deletes nothing of such a net either, but routes it with
      the others, so a part moved outside the blocks is joined again; outside the blocks the router may trim loose ends.
      `skipped` names the net, and any old track or via of it outside the blocks that still ends on nothing, as KiCad's
      DRC says. `board steer-routes` refuses a pass that would reroute such a net, `board draw-routes` a `replace` on
      it. New tracks beside a block's join no block group.
    - `board apply-moves`, `board judge-moves` and `board apply-review` move a routed block with its copper. A move that
      takes every part of the block, named by the block or by its parts, takes its tracks and vias along, turned and
      shifted with it; only the nets that leave the block are routed again. A list whose moved copper would lie on other
      copper, or off the board, is refused before any routing, and `copper_misfits` says on what. So is one that puts
      moved copper on a thermal via of a heat part that stays, or a pad of a part moved without its block on a locked
      ground via, or nearer to it than the clearance of the two nets: the message names the heat part.
      `apply-review` shows its keys all the same, `after` measured with the moves applied and the moved parts' nets left
      unrouted. A text, drawing or zone in the block's group stays behind, and `skipped` says so.
    - A move that takes only some parts of a routed block, a capacitor carried along included, has the whole block
      routed again on its cut-out, then the nets that leave it. `blocks` reports each such block as `route-blocks` does.
      One that could not be routed again keeps the board from being written; one that comes out with a fault does too,
      except with `apply-moves --keep always`. A text, drawing or zone in its group is in no group afterwards, and
      `skipped` says so. `apply-review` does this once, after the last call of an edited list.
    - `deleted_ground` counts the unlocked ground vias outside every block that gave way to the copper of a moved block
      or to a pad or hole of any moved part, per net, in all three commands. A hole asks for the distances to holes the
      board's rules set, whatever its net. With an edited review list only those in the way where its last call left the
      block or the part go. They are not laid again, and neither is the ring round a screw hole that moved, which
      `skipped` names: `board ground-vias` lays the lattice and the rings. A thermal via of a heat part that stays never
      gives way, locked or not, also not to a block that is routed again.
    - The three commands refuse a board with a broken block group and never write a result on which a block lost
      something, a review proposal judged earlier included (step `block-not-whole`).
    - `board move` (MCP: `footprint_move`) of a part of a routed block does what `board apply-moves` does for a list
      with that one move: the block is routed again, then the nets that leave it, and the board is written only when
      it came out better. `not_written` gives the scores otherwise, and `--keep always` (MCP: `move.keep`) writes the
      place all the same, but not one where the part does not fit, nor a block that could not be routed again.
      `--roles` and `--netlist` are read for the judgement as there. `data` then holds `moves`, `kept` and
      `not_written` beside the placement. Only the named part moves; its capacitors stay. That took one to two and a
      half minutes on a board of 46 parts. A part in no routed block moves as before, at once and without the router;
      `skipped` says so when one of the three options was given for it.
    - `board move` of a part in no routed block names in `skipped` what it leaves: the ring of a screw hole at its old
      place, and the ground vias the part lies on now or too near, by the clearances and by the distances between holes.
      `board ground-vias` mends both. A hole turned about itself, or put back into its ring, leaves none.
    - `board review-placement` refuses a broken block group before its paid run, and tells the agent how a routed block
      moves.
    - `board place-auto` refuses a board with a block group before it does anything.
    - `drc --refill-zones --save-board` refuses a broken block group before KiCad saves the board, which drops a group
      member that names nothing without a word, and does not write a board on which a block lost something.
    - A command to run that names several blocks repeats `--remove` for each, and a name with a blank or a quote is
      quoted. A name with a line break or another character that does not print is written with the escapes of bash and
      zsh (`--remove $'a\x0ab'`), and every message shows it on one line.
- `board redraw-tracks BOARD` (MCP `board_redraw_tracks`) takes the tracks of a routed board of two copper layers away
  and draws them anew, all nets together: at 0 and 90 degrees with short 45 degree pieces and round bends, few signal
  vias, room between the tracks, one width per net, the supply nets as wide as there is room for. It takes the place of
  `board finish-tracks` and `board round-bends`, which stay for a board that is not redrawn. On a board with routed
  blocks run `board round-bends` after it: the redraw leaves their tracks, and so their angular corners, as they are.
    - A track bends at least its own width away from its pads where that costs little, so that it leaves them straight.
      In a tight place the bend stays near the pad, and the track leaves it in a bow.
    - Between copper of two nets it keeps the larger of the clearances their own net classes ask for, never less than the
      board's minimum; copper of no net counts as `Default`.
    - It takes minutes: up to five drawings of a few minutes each.
    - Every loose track goes, and the vias with them, ground tracks too, since the pours join the ground pads. Locked
      and grouped copper, routed blocks and the grounds that are not poured on both sides stay; `kept` names them.
    - Fewer vias, calmer bends and wider gaps have a price: the tracks can get longer (`length`), those on the back too
      (`length_back`), and a pour smaller (`pour_areas`). So compare `before` and `after`.
    - All ground pours together keep 95 % of their area. A single one that keeps less, as a small one beside a large one
      can, does not stop the write: `shrunk_pours` names it with both areas and the share it keeps, and the command ends
      with a warning line about it.
    - The loose ground vias are laid again in the lattice the board had (`ground_lattice`, its step). A lattice fills an
      area; a row of vias along an edge or a track and a ring are none. A board without one gets only the vias that
      join its pours, and rings round screw holes are not laid: `board ground-vias` is the step for both. `skipped`
      names a ground that had ten loose vias or more and got less than half as many back.
    - A result with a net without a way, more errors of any one type, open connections, holes too near each other or
      pieces of a ground pour, or on which a routed block lost something, is not written. A second run on its own result draws the same
      tracks and vias, but not where `ground_ways` names a ground poured on one side: there it draws others, or is
      refused.
    - No track is drawn narrower than the board's least track width; a net without a way at it is in `without_way`.
      `roomy_pads` names the pads the other nets were kept further off, those a ground poured on one side did not
      reach among them.
    - `--net` draws only the nets named, `--width NET=MM` gives a net a width, `--via-price` says how long a way round
      saves a via.
    - It moves no part, matches no lengths and knows no differential pairs. Detours, small steps and slanted branches
      can be left; `narrow_gaps`, `slanted_pads` and `slanted_branches` name places to look at.
- `board ground-vias BOARD` (MCP `board_ground_vias`) lays a routed board's ground vias anew: a row along the edge, an
  even lattice inside, and a ring of 12 with bare copper round each screw hole. Run it after
  `board redraw-tracks` or `board round-bends` and before `board place-texts`.
    - The old ground vias go first, except those that are locked, in a routed block or another KiCad group, in a cooling
      zone, in a pad of their own net or at the end of a ground track. One kept for its pad alone goes when it lies in
      a hole or nearer to it than the board allows, as when a screw hole was moved onto it; any other stays there too,
      and `standing` counts it. `board redraw-tracks` does the same.
    - Every new via lies in the pours of its own net on both sides; one the filled pour does not hold goes again and is
      named in `dropped`. A piece of a pour that nothing joins gets a via into the rest of it.
    - A point of a signal track further than 3 mm from every ground via gets one more via where there is room;
      `way_after` names the worst point left.
    - Unplated holes of 2.5 mm or more get a ring, any other with `--hole REF`, which later runs need not be told
      again: a hole with a ring keeps it until `--no-rings` or `--remove`, and `--no-rings` lays none. Ground tracks
      under a ring go when the pour joins their ends. A plated hole whose own pad fills the place gets no ring;
      `rings_left_out` names that pad as the cause.
    - A result with more errors of any one type, open connections, holes too near each other or pieces of a ground pour
      is not written, nor one on which a routed block lost copper, a lock or a part. A board with a broken block group is refused.
      A second run changes nothing.
    - `--spacing` sets the step, `--via` the size, `--net` the ground nets: the vias and the rings of every other ground
      stay as they are, and `rings_left_out` names a hole of theirs as `other-ground`. `--remove` takes the free vias
      and the rings off, so ground can be routed again.
- `board place-texts BOARD --texts FILE` (MCP `board_place_texts`) prints pin names beside their pads, texts beside
  parts and a table on the silkscreen, front or back. You give the words and the side, it finds places, angles and one
  size, the smallest the board's rules allow. No text is shortened: one without room is named in `not_placed` with the
  reason and whether the other side has room, the answer is `no` and the others are printed.
    - The names of one part stand in line where they fit. Texts keep clear of pads, open vias, other silkscreen and
      other parts, and each stands nearer to its own pin or part than to any other part on that side, parts without
      texts included.
    - No text, no name of a connector's own pin and no table stands under a part: not on its courtyard, nor on its body
      where the fabrication layer shows it reaching past the courtyard. When only such places are free, the name goes to
      the other side (`any`) or `not_placed` says so and names the part. A place between a connector and the board's
      edge, where a plug hides it, is taken only when no other is free; `at_plug` marks the text.
    - No text ends up on a reference label or runs together with one: 0.6 of the letter height stays between them. A
      label in the way moves to another spot at its part (`moved_labels`); when it has none the text takes another
      place. When neither has one, the name of a pin wins: the label is hidden and named with the pin in
      `labels_hidden_for_names` and `skipped`, and the answer stays `yes`. As few labels go as possible, those of
      connectors, jumpers, switches and other parts with a named pin last, that of the named part never. The text of a
      part or the table stays off that side instead, and `skipped` names it with the label. A second run changes
      nothing. The hidden label stays hidden until you show it in KiCad; once its name is not printed any more, every
      run names it in `labels_left_hidden` and `skipped` (the part has a hidden field `kicad_skill:label_hidden_for`
      for that). Nothing crosses in either order with `board place-labels`; the labels may stand elsewhere.
    - Places are tried every 0.1 mm, and the one with the fewest drilled holes under the letters wins, for the table as
      a whole too (then the free area nearest the middle of the board). Each text says how many are left (`holes`). A
      hole in the middle of a minus, a dot, a plus or a slash is taken only when no other place is free; `cut_signs`
      names those texts.
    - Everything printed is one KiCad group, `kicad_skill:texts`. The next run replaces it as a whole and leaves what
      else you put in it on the board, ungrouped and named in `left_group`. Texts outside the group are never touched.
      `removed` lists each text of the last run that the file does not name any more, and `skipped` counts them.
    - `hide` in the file hides reference labels.
    - `pins` in the answer gives the net of every pin named. `board move`, `board apply-moves`, `board apply-review`,
      `board place-auto` and `board rename-net` say in the new `texts_note` when the board they wrote holds printed
      texts, since a moved part or a renamed net can make one false. All but `board rename-net` also say there how many
      silkscreen texts of its own the board has, and quote the first three: one that names a part's function stays
      where it is and may stand at the wrong part. No text is moved. `board move` shows the note
      with `--json` only.
- `guarded_write` takes `expected`, the bytes the caller read: a file that no longer holds them is refused with the
  new verdict `refuse_changed`. Of two writers that both pass it one writes and the other is refused; a write that does
  not get its turn within 30 s is refused with the new verdict `refuse_busy`.

- `board place-labels` (MCP `board_place_labels`) says which of the names it left where they were read as another
  part's: `nearer_other` lists each with the part it stands nearer to, `{"name": "C1", "nearer_to": "C2"}`, by the
  measure of the lint rule `reference-nearer-other`. The list is empty when there is none; the answer does not change.

- `board pour-check` (MCP `board_pour_check`) names in `unfilled_holes` each hole in the outline of a pour that no other
  zone fills and no keep-out for pours explains, such as one left behind when the zone it was cut for was deleted:
  `{"net": "GND", "layer": "F.Cu", "box": [26.0, 28.0, 36.0, 34.0], "area": 60.0}`. Pours of every net are looked at;
  the 0.5 mm that stay open between two pours are no hole, and one under 1 mm2 is not told. The list is empty when there
  is none. A cut-out can be meant, so the answer does not change.

### Changed

- A board file with a coordinate that is no finite number (`nan`, `inf`, `1e999`) is refused where it is read, naming
  the list that holds it. KiCad writes none and cannot load one.
- A net called `0V` (the last part of its name: `/psu/0V` too, not `10V` or `+0V9`) is a ground for every command that
  asks: the routing order, the pours, `board ground-vias`, `board pour-check`, the placement and the schematic lint.
  Before, it could count as a supply. `--help` no longer says that a roles file can name grounds: a ground is told by
  its net's name alone.
- `board round-bends` and `board finish-tracks` count DRC errors by their type: a result with more errors of any one
  type than the board had is refused, though it has fewer of another. They, `board redraw-tracks` and
  `board ground-vias` name in `new_errors` each error between items that had none before, with both items: a board that
  had errors can still be written when it has as many of a type or fewer.
- One rule says what a connector is, for `board place-auto`, `board problems`, `board place-labels`,
  `board finish-tracks`, `board align-parts`, the placement review and the MCP tools: `J` and `CN` are
  connectors whatever the footprint; `P`, `S`, `CON` and `X` with a connector's footprint; any other reference (`TB1`)
  with a terminal block or a cable connector, unless it names another kind of part (`U1`, `R1`, `JP1`, `SW1`). Before,
  only `J` or `P` and a number counted.
    - A terminal block `CN1`, `X1` or `TB1` now belongs at the edge: `board place-auto` puts it there, `connector-edge`
      reports it inside the board, `pad-edge-distance` lets its pads come near the edge, `board place-labels` tries its
      label towards the middle of the board first, and `board finish-tracks` widens the way from it to a supply.
    - `P1` with a footprint of your own that no connector's name or library tells is no connector any more, and `CON1`
      and `S1` with such a footprint are none either. Name it under `edge_connectors` in a roles file, or call it `J1`.
    - A pin header of KiCad's old libraries (`Pin_Header_Straight_...`) stands inside the board like the new ones.
    - A crystal `X1`, a pin header, a test point and a solder jumper are told as before.
- After the update the router is built once more, by `route setup` or by the first command that needs it, since it got
  two new parts: one for `board redraw-tracks`, and one for `board align-parts`.
  As for the first build, git, uv and cargo have to be there, and it takes a minute or more. On a fork that one of the
  two does not fit, or does not compile with, the router is built without that one only; `route setup` says why.
- The skill gives the way from the netlist to the order in one table, at the head of "Placement workflow" in
  `references/pcb-placement.md`, with routed blocks, how to take them off again and what to do about a broken block
  group. The MCP tools and their fields have a page of their own, `references/mcp-tools.md`. `references/gotchas.md`
  says what KiCad does to groups, locked vias and ground vias when it saves a board.
- `route all` puts more thermal vias at a heat part: beside the tab pad, and clear of every pad on its net, a second
  raster stands between the places of the first. In the pad the raster stays 1.2 mm, because an open hole there draws
  the solder away. No thermal via's hole comes nearer than the board's `min_hole_to_hole` to a hole of a pad, of another
  thermal via or of a via that stands on the board already; a larger rule gives fewer vias. A heat part that moved gets
  its thermal vias by the same rule. Before, a via that stood where no earlier `route all` had laid cooling copper was
  not looked at.
- `board place-labels`, `board place-auto`, `board apply-moves` and the placement review keep labels clear of what the
  board itself draws on the silkscreen (texts, a hidden one included, text boxes, lines, shapes, tables, dimensions,
  zones) and of every opening of the solder mask. An outline blocks along its line, a filled shape over its area.
    - A via blocks a label only on a side where the mask leaves it open. Over a covered via a label goes when no other
      spot is as near its part, so a board with many ground vias gets more labels placed.
    - From a text `board place-texts` printed a label keeps 0.6 of the letter height, and it never stands in its table.
    - The answer has two new lists: `across` names the labels without a spot that lie across another text, line or
      label, `not_read` the silkscreen that cannot be read, such as a barcode.
- `board place-labels`, `board place-auto`, `board apply-moves`, `board review-placement` and `board apply-review` place
  labels by the board's own silkscreen rules: `min_text_height`, `min_text_thickness` and `min_silk_clearance` of the
  `.kicad_pro` beside the board, each where it is larger than the fab's minimum (1.0, 0.15 and 0.15 mm). A silk
  clearance above 0.3 mm holds at the board edge too. A label is shrunk no further than that; one already smaller or
  thinner is not enlarged, so KiCad still reports it. `0`, which KiCad writes for a silk clearance nobody set, and a
  missing key mean the fab's minimum. A project file that is no JSON, or a rule in it that is no number of 0 or more, is
  refused before anything is placed or routed; the message names the file and the key.
- `board place-labels`, `board place-auto`, `board apply-moves` and the placement review keep labels off a part's body
  where it reaches past its courtyard on the fabrication layer. Before, only the courtyard counted.
- `board problems`: `reference-over-courtyard` is a warning instead of an info and also looks at the body past the
  courtyard. The new warning `text-under-part` names a silkscreen text of the board that a part hides; print inside a
  footprint, such as a pin 1 mark, is not looked at.
- `place_references`: relaxed limits give only their `own_margin` and `offsets`. The smallest height and stroke are those
  of `limits` under every one of them; before, each relaxed limit brought its own.
- `board apply-moves`, `board judge-moves` and `board apply-review` judge moves on a routed board beside the same board
  without the moves, routed again the same way: the same parts and blocks, in the same order, on a copy. The moves must
  beat that board and the board as it was; a tie with either is not written. Before, a move got credit for what the new
  routing alone gains: on a board with open nets nearly every move counted as better, and on a finished one a move that
  made it worse could. `unmoved` holds the score of that board, and `not_written` names all three when they decide. When
  that board cannot be routed or checked, the moves are not judged and not written, and `not_written` says why. The run
  takes about as long as routing the moved board, so a judged move takes about twice the time. Moves no better than the
  board as it was, moves refused for something else, and `--keep always` cost no such run.
- Every command that writes a board refuses to when the board on disk changed while it ran: `route`, `route undo`,
  `--reroute`, `drc --refill-zones --save-board`, `board move`, `rename-net`, `apply-moves`, `judge-moves`,
  `draw-routes`, `steer-routes`, `redraw-tracks`, `finish-tracks`, `round-bends`, `ground-vias`, `place-texts`,
  `place-labels`, `place-auto` and `apply-review`, and their MCP tools. The change stays, the answer is `no` (exit 1),
  `data.write.verdict` is `refuse_changed`, and `--force` does not override it: run the command again. Before, the
  result was written over the change with `--force`, on a board git does not track, and when the change was committed
  during the run; otherwise the refusal was `refuse_dirty`. Two commands that write one board at the same moment take
  turns through a lock file in the user's cache folder; one that gets no turn within 30 s, or cannot make the file, is
  refused with `refuse_busy`. `jobset run` is the exception: there kicad-cli itself saves the board.
- A write refused after the run (the board was opened in KiCad, edited or committed over meanwhile) no longer costs the
  report. `route` and its variants, `board draw-routes`, `steer-routes`, `redraw-tracks`, `finish-tracks`,
  `round-bends`, `ground-vias`, `apply-moves`, `judge-moves` and `place-auto` answer `no` with everything the run
  found: the router's runs and logs, the DRC, the changed nets, the scores, the placed seeds and the LLM repair.
  `not_written` holds the reason and `data.write` is the refused write as before. `kept` is false in the commands that
  report it: `draw-routes`, `steer-routes`, `apply-moves` and `judge-moves`, and in `finish-tracks` for each net and for
  the centring (`centring_kept`); in `redraw-tracks` it lists the copper that stayed. `route`, `round-bends`
  and `ground-vias` have no such field. In `place-auto`, `chosen` is null then; the `kept` of a ground repair and of
  `data.llm` only says that its result was the one to go on with, not that the board was written. Before, `data` held
  that write alone. `board place-auto` whose LLM repair failed too answers `no` with the failure in `data.llm.failed`.
  A refusal before
  the run still has `data.write` only, and so has every refusal of `rename-net`, `place-texts`, `place-labels`,
  `apply-review`, `drc --refill-zones --save-board` and `board move` of a part in no routed block.
- Every command that writes a board names in `skipped` each KiCad group of your own that lost tracks, vias or other
  members to it, with how many, and whether the group is empty or gone. New copper is not put into the group, except by
  `board round-bends`, whose new tracks take the place of the old. A member that names nothing on the board is taken out
  of your groups in the same write. `route-blocks --clear-loose` names the groups in `groups` instead, and
  `jobset run`, where kicad-cli saves the board, names none. `board ground-vias` and `board place-texts` do not name
  the groups of rings and texts they draw anew themselves. Before, a group lost its tracks without a word
  or kept listing deleted ones.
- `route undo`, `--reroute`, a rerouting pass of `board steer-routes` and the commands that route a moved part again
  (`board apply-moves`, `judge-moves`, `apply-review` and `review-placement`) name in `skipped` each net they would undo
  that has a locked track or via. The router undoes no part of such a net; before, only its log said so, for the first
  eight nets.
- `board steer-routes`, `board draw-routes`, `board apply-moves`, `board judge-moves` and `board apply-review` say in
  `not_written` why a result was not written; `board apply-moves` names `--keep always` there when that writes it.
- `board place-auto` on a board with tracks or vias, which the placer refuses, names in `not_placed` the commands that
  delete them. A net name with a line break or another character that does not print is written there on one line, with
  the escapes of bash and zsh.
- `board apply-moves` and the other commands that route a moved part again keep ground tracks and vias that are locked
  or in a block group, and name in `skipped` each net of which a locked one stays. Before, a ground track that touched
  the moved part at its new place was deleted, locked or not.
- One arc replaces two corners only up to a radius of 6 track widths. Before, two corners far apart became one wide
  bow; now the straight between them stays and each gets its own arc.
- A failed router build step (`route setup`, and every command that builds the router first) names the tool's last
  output line on the error's first line: `cargo build failed (exit 101): <last line>`. Before, that line ended at
  `failed (exit 101):`, so a view showing only the first line (a log line, pytest's short summary) gave no reason.
  A last line over 200 characters keeps its end, where cargo puts the signal that killed a compile; a step with no
  output says so. The output's last 40 lines still follow.

### Fixed

- `board pour-check` tells a ground in pieces also where the board's project ignores open links
  (`unconnected_items`). Before, it answered `yes` there, whatever the pours looked like. The project itself is not
  changed.
- `board place-auto` no longer ends in a bare `StopIteration` when mounting holes share the reference `REF**` with each
  other or with a part, on a board with a net tie. Holes, logos and fiducials may share a reference: each stays
  where it is. Before, only the first of them was held; the others were moved with the parts, or the run ended without a
  placement. A part to place that shares its reference with another footprint is refused before anything is built or
  placed; the message names the reference, its footprints and what to do.
- `board place-labels` no longer spoils a board on which several parts have one reference (two `C10`, `REF**`), or
  none. It wrote every such part's label into the last of them, one text over the other, and KiCad could not load the
  file; `board apply-moves`, `board apply-review`, `board place-auto` and `Placer.place_references` place labels the
  same way. Now each part gets its own label placed, beside itself and not beside its twin. The answer names such a
  part with its place, as `C1 at (25, 20)`, and one without a reference as `part without a name at (25, 20)`;
  `board place-labels --ref` takes that name for the one part, and the reference for all that have it. After a move the
  label of each part the moved one covers is found, whichever of the parts of its reference it belongs to.
- A connector or module whose footprint name speaks of its mounting holes (`DSUB-9_..._MountingHolesOffset11.32mm`,
  `Adafruit_Feather_WithMountingHoles`) is no longer taken for a mounting hole. The placement lint, whose findings
  `board problems`, `board area`, `board judge-moves`, `board review-placement`, `board apply-review` and
  `board place-auto` show or count, asked for a washer's room at each of its pins and left out its own distance to
  real holes and to the edge; `board place-auto` kept every
  part 4.5 mm off its pins; `plan_blocks`, `Placer.untangle` and the placer's packing took it for a hole too. A
  mounting hole is a part `H1` or `MH1`, a footprint whose name begins with `MountingHole`, or one with the word
  elsewhere in its library id whose pads carry one number or none.
- `board round-bends` starts an arc outside the pad the track comes from or runs through, so the track leaves the pad
  straight. Before, the arc often began inside the pad and the track left it aslant. A corner too near the pad for that
  gets the smallest arc, which slants least there. A via may still hold the start of an arc.
- `board round-bends` does not lead a diagonal into a pad when it takes out a jog, nor take the last short piece into a
  pad for one: a wide track could enter its pad at 45 degrees. Stairs between two pads become one diagonal midway.
- `board round-bends` keeps a short straight that goes on from an arc. It was taken for a jog, so a second run could turn
  the track away from the arc.
- `board round-bends` leaves a straight track straight when it takes out a jog shorter than half the track width.
  Before, it joined the two ends of the jog in the middle, and a whole track beside it came out slightly tilted (10 mm
  of a supply track by 2.7 degrees, short pieces by up to 16). Now the tracks on both sides run on to where they meet,
  or one of them moves over by the jog. A jog that neither side can close, because pads, vias, branches or other copper
  hold both, stays; its corners get small arcs where there is room and are named in `left` where there is not. Two nets
  no longer both move into the same gap. A short end piece on a track that gets no arc is named in `left` too; before,
  it stayed on the board without a word, so a finished board with nothing but such pieces left now gets the answer `no`
  where it got `yes`.
- A reference label that reaches above or below its capitals (`(J2)`, `gjy`, `0/4`, `A,B`, `J_2`, an overbar) is placed
  with its whole ink clear of copper, silkscreen, courtyards and the board edge, and labels keep clear of such texts of
  other parts. Before, the room for it was measured one capital high, up to 0.38 mm short on a 1 mm text, and KiCad
  reported `silk_overlap` or `silk_over_copper`. The lint judges as before, and the room for a label of
  capitals and digits is what it was.
- Labels keep 0.5 micrometres more than the clearance from other silkscreen: at exactly the clearance KiCad reported
  about half of them.
- A router run that fails after the moves is no longer passed over. `board apply-moves`, `board judge-moves` and
  `board apply-review` do not write or store such a result, and `not_written` names the run and its last line; with
  `apply-moves --keep always` it is written and `skipped` names the run. Before, the board was scored and compared
  as if it had been routed whole, and nothing told of the failed run.
- `board apply-moves`, `board judge-moves` and `board apply-review` delete a moved part's ground tracks at the place it
  left, and the ones a decoupling capacitor carried along leaves. Before, only those that touched the part at its new
  place went, and the old ones stayed on the board. Locked ones stay, and so do those at a place an edited review list
  only moves the part past. This holds without routed blocks too.
- The cooling copper `route all` gave a heat part (its zones, keep-out and thermal vias) follows the part when one of
  these three or `board move` of a part in a routed block moves it on a routed board, also when no `--roles` name it
  as a heat part: its zones on the board do, as for `route component REF --reroute`. Before, it stayed at the old
  place and the part had none at the new one.
- A net a move routes again comes out no narrower than its tracks were: `board apply-moves`, `judge-moves` and
  `apply-review`, and `board move` of a part in a routed block. Before, its width came from the roles, the net class
  and the supply width alone, so a supply net came out as narrow as a signal when no `--roles` named the power entry,
  and any net drawn wider than the command's own supply width lost that. A net's width is the one at least half the
  length of its tracks has or exceeds; short necks at pads do not count. A net that stays open at that width is routed
  narrower, and `skipped` names it with both widths.
- A move keeps the thermal vias of every heat part that stays: `board apply-moves`, `judge-moves` and `apply-review`,
  and `board move` of a part in a routed block. Before, when another part on the net of its tab moved and that net is
  no ground, they went with the net's tracks when no `--roles` named the part. A via you deleted stays deleted, and
  one without room beside a track the router drew is left out and named in `skipped`. A move that would put a pad or a
  block's copper on one, or too near it, is refused.
- Every command that compares two boards counts their open links, also where the project ignores `unconnected_items`:
  `board apply-moves`, `judge-moves`, `move`, `apply-review`, `draw-routes`, `steer-routes`, `round-bends`,
  `finish-tracks`, `redraw-tracks`, `ground-vias` and `place-auto`, its `--repair-llm` included. Before, KiCad left
  them out there, both boards counted 0, and a result that opened links could be written as better. Your project file
  stays as it is; `route` and `drc` still report by the project's own severities.
- `route all` keeps every thermal via it lays for a heat part. Before, the router deleted those outside the tab pad
  when the board had no zone on the tab's net yet, and KiCad put those lying on the old fill of a ground pour on that
  ground when the tab is on another net; `data.order.cooling` reported them all the same. Its `vias` counts the ones on
  the finished board, and `skipped` names a heat part that has fewer than were laid out for it, with both numbers.
- `route all`, `route component REF --reroute` and a move with `board apply-moves` take the thermal vias of a heat part
  off where its cooling copper lay before, also when `board move` moved the part in between. Before, 15 to 21 of 21
  stayed at the old place and ended on nothing. Its cooling zones, or its keep-out alone, tell the old place; on a board
  you deleted both from, the vias stay. A locked via there stays, and `skipped` names its net.
- A move written with `--keep always` although a router run failed keeps the cooling copper of the heat part it moved,
  laid and filled where the part stands now. Before, the zones, the keep-out and every thermal via were gone without a
  word, and `route component REF --reroute` did not bring them back.
- Cooling copper is not laid on copper that stays. Where a track, arc or via of another net lies in the box of a heat
  part (the part was moved there, or the net is not routed again), `route all`, `route component REF --reroute` and the
  commands that route a moved part again leave out the thermal vias that would come too close to it, by the clearances
  of the two nets' classes, and leave the keep-out off the layer a track lies in it on. `skipped` gives the number of
  vias and the layer. Before, they were laid on it: a short and `items_not_allowed` in KiCad's DRC. The rules of a
  `.kicad_dru` file are not read for this.
- A `--reroute`, and a pass of `board steer-routes` with `reroute`, that undoes the net of a heat part's tab keeps the
  thermal vias `route all` laid for the part; before, they went with the net. `route component REF --reroute` lays the
  cooling copper of the heat part REF anew where the part stands now, when `board move` moved it or some of its thermal
  vias are missing; before, it stayed at the old place. KiCad fills the zones of the written board then.
- `board move` (MCP: `footprint_move`) refuses a position or an angle that is not a finite number (`--x nan`,
  `--rotate inf`) before it reads the board, and `board nearest-fit` such a target. Before, `board move` wrote
  `(at nan 9)`, and both answered `yes`.
- `board round-bends` puts its new tracks and arcs into the KiCad group of the tracks they replace and locks them when
  one of those was locked, in a group of your own and outside every group too. Before, they were unlocked and in no
  group, so rounding emptied a group and unlocked tracks you had locked.
- `board round-bends` writes its new tracks on the net name the board file holds (`/PB0{slash}MOSI`), not on the one
  KiCad shows. KiCad read that as a second net wherever the tracks touched no pad.
- `board review-placement` and `board place-auto --repair-llm` give the agent commands that work on a board whose file
  name holds a blank or a quote.
- `board place-auto` draws its ground outlines on the net name the board file holds, for a ground such as `PWR/GND`.
- `route` over MCP with `reroute` and scope `all` failed at once: the router was given an undo without a scope. It gets
  every net now.
- `board draw-routes` writes its tracks on the net name the board file holds (`/PB0{slash}MOSI`) and its `replace` finds
  the old ones; `board pour-check` and the keep-away rules of `board steer-routes` find such a net too. Before,
  `replace` left the old tracks in place and a keep-away rule on such a net did nothing.
- `route all` on a board an earlier `route all` gave a heat part's cooling copper failed with `zones_intersect`: the
  part's own earlier cooling zones and keep-out are now replaced, and no thermal via is drilled where one stands.
- `route` and `route all` route a net whose label holds a slash or another character KiCad escapes in the board file
  (`/PB0{slash}MOSI`, shown as `/PB0/MOSI`). The router got the shown name, found no such net and stopped.
- The zones of such a net are found: `route all` stitches the ground `PWR/GND`, `board problems` and
  `board finish-tracks` see its pour, and the vias, pours and cooling copper written for it are on the net the board
  file holds, not on a second one KiCad shows by the same name.
- A net whose name holds brackets (`D[0]`) is read whole from KiCad's DRC descriptions, by the ground repair too.
- In the output lines a failed router build step prints, a tool's standard output no longer runs into the first line
  of its error output when it did not end with a newline.

## [0.13.1] - 2026-12-22

### Changed

- Skill, "High-quality 3D renders are not bit-reproducible": the render compare gives the noise per view (about
  0.02 % top and bottom, about 0.8 % iso after `-fuzz 5%`), calls a result under half of a view's figure noise and
  sends anything from about half upward to the diff image, which tells edge noise from a change in one place. It
  also names the compare's exit codes and says when to restore or commit the new renders.

## [0.13.0] - 2026-12-19

### Changed

- `Placer.untangle` turns a part together with its decoupling and bulk capacitors, as one group about the part's
  courtyard centre, so each capacitor stays at the pin it serves; the crossings are counted with the capacitors
  moved. Before, an IC turned alone and left its capacitors behind, up to the far side of the IC. A part whose
  capacitors cannot come along (locked, fixed, or landing on another part or off the board) is not turned.
  `UntangleResult` gains `caps_along` (the capacitors turned with their part), `no_room` (the parts left unturned
  for that) and `steps` (the kept turns in order, `UntangleTurn`).
- `decoupling_of` moved from `kicad_skill.domain.pcb.moves` to `kicad_skill.domain.pcb.roles`.

## [0.12.0] - 2026-12-18

### Changed

- Written sheets name their writer in the header: `(generator "kicad_skill") (generator_version "1")`, in place
  of `kicad_schematic_builder` `0.1`. The next generator run changes these two lines in every sheet once; the
  version is the writer's layout number and does not follow releases. KiCad reads neither field, and the UUIDs
  that link board and schematic stay as they were.

## [0.11.1] - 2026-12-18

### Fixed

- The skill's decision ledger quotes the current wording of two schematic rules (a chain's ground symbol under the
  bus's last column, everything on a wire of its own), so `skill_decisions.py check` reports no stale anchor. No
  skill text changed.
- The test that bounds a change list's memory per entry no longer depends on the tests run before it: on Python
  3.11 the interpreter's free lists, which `tracemalloc` counts, made the same code measure 571 to 981 bytes per
  entry, and one run went over the 1024-byte limit.

## [0.11.0] - 2026-12-18

### Changed

- `board finish-tracks` (MCP `board_finish_tracks`) also widens the power entry chain with no `--net`: the nets
  between a supply net and an edge connector through fuses, diodes, inductors and ferrite beads (two pads, neither on
  ground; never a resistor, so a pull-up to a terminal pin stays a signal). `data.entry_nets` names them and
  `data.notes` each path from the connector inward.

## [0.10.0] - 2026-12-17

### Added

- `board finish-tracks` (MCP `board_finish_tracks`) finishes a routed board's tracks before `board round-bends`. It
  moves a straight track to the middle of its gap where foreign copper is close on both sides and no ground pour could
  fill either side, its neighbours keeping their directions; then it widens the supply nets into the room around them,
  each piece to at most twice its routed width and 3.0 mm (`--max-width PATTERN=MM` sets another ceiling,
  `--net PATTERN` adds nets). Signal and ground tracks keep their width. KiCad refills and checks each change; one that
  adds an error or an unconnected item, splits a ground pour, or leaves a pour less than 95% of its area
  (`--keep-pour PERCENT`) is left out and named with the reason.

### Fixed

- The clearance check `board round-bends` runs before KiCad's DRC counts the copper a flattened curve leaves out
  (round pads, rounded pads, arc tracks), so it no longer passes an arc that KiCad then finds a few hundredths of a
  millimetre nearer than its clearance.

## [0.9.1] - 2026-12-17

### Fixed

- The board reader joins drawn lines as KiCad does: courtyard line ends up to 0.020 mm apart and board outline ends up
  to 0.010 mm apart (it joined only at 0.0001 mm), each end to the nearest one in reach, and it ignores a zero-length
  courtyard line. A courtyard KiCad accepts with such a gap or line is now read as drawn, not as its convex hull, which
  every courtyard check then saw larger than drawn (28 stock footprints).

## [0.9.0] - 2026-12-17

### Added

- `board place-labels` (MCP `board_place_labels`) places the reference labels of a whole board beside their own parts,
  as `board place-auto` does, or with `--ref` only those of the named parts. It moves silkscreen text only, writes the
  labels that found a spot and names each one that found none in `data.unchanged`.
- `board problems` names a part whose courtyard draws two outlines with crossing lines on one courtyard layer
  (`courtyard-drawing`): KiCad's DRC passes it, joins the lines in drawing order and can lose part of the courtyard.

### Changed

- Requires `lib_layered_config>=9.2.1` (was 9.2.0).

### Fixed

- The traced ground pours `board place-auto` and `board apply-moves` write now lie above the other ground's pour
  (priority 1). At equal priority KiCad split the copper where they meet by zone id, so the fill changed with every
  regenerated set of ids.

## [0.8.0] - 2026-12-17

### Added

- `board round-bends` (MCP `board_round_bends`) makes every 45 and 90 degree bend of a routed board's tracks an arc, one
  arc for a whole straight-diagonal-straight bend where it fits. Nothing is written when KiCad's DRC gets worse, and
  `data.left` names each corner no arc fits, with the reason.
- `board problems` names a reference label that stands nearer another part than its own (`reference-nearer-other`).

### Changed

- `data.labels` of `board place-auto`, `board apply-moves` and the placement review no longer holds `returncode` and
  `log`: the labels are placed by kicad-skill itself, not by a tool run.
- Runtime floor raised: `filelock>=4.4.2` on Python 3.11 and later.

### Fixed

- A JSON file a command reads (a moves file, a review's change list, `sheet-changes.json`) is refused when it nests
  deeper than 64 levels. The refusal relied on Python's own limit, which from Python 3.14 on is the size of the
  stack: with an unlimited stack such a file was parsed and then refused with a message about its fields.
- `board place-auto` and `board apply-moves` place each reference label where it reads as its own part's: nearer that
  part than any other, under no body. KRT's label tool, used until now, has no such rule, so on a packed 73 x 33 mm
  board the labels of R1 and C9 stood at each other's part. A label without a free spot now pushes the labels in its way
  to other spots of theirs; one that has none stays where it was and is named in `data.labels.unchanged`.
- A router run that fails while writing the board no longer ends `board place-auto` or `route all` with `the board file
  does not parse whole`: KRT writes the board in place, so it left half a file, which was then read. The copy now goes back to what it was before the failed run, the result names that run and its exit
  code, and `board place-auto` logs the router's last line for the seed and goes on with the next one.
- `board place-auto` keeps every part it moves at least rule 23's 4.5 mm from each mounting hole's screw: the placer
  was never told about the holes, so on a 73 x 33 mm board it put F1's courtyard 3.72 mm from a corner hole. Each
  hole now goes to KRT as a circular keep-out only the hole itself may stand in.
- `board place-auto` ranks a seed whose traced ground pour cuts another ground's pour in two (`pour_split`) after every
  seed that does not, before the parts left off their pour and the cost or placement key, routed and `--place-only`
  alike: on a 29 mm two-ground board the placement key wrote a seed whose analog pour cut the digital pour in two
  while seeds with both pours whole and no part off them stood beside it.
- `board place-auto` ranks seeds by the errors KRT's own floorplan grade found in each (`krt_floorplan_errors`,
  `krt_floorplan_rules` in every seed's record), after the two pour counts (`pour_split`, `outside_pour`) and before
  the cost or placement key; a seed KRT could not grade ranks after every graded one as well poured. The ranking never
  read that grade, so a seed that broke six of KRT's proximity claims was written over one that broke one.
- `board place-auto` holds each power entry part (roles `power_entry`) within 6 mm of the part before it, pad to
  pad on the net they share; a bulk capacitor in the chain keeps its own claim to its pin. KRT got the chain only as a
  group, which keeps no order, so a TVS could stand 28 mm from the input connector.
- `board place-auto` seats every pad of a part it moves at least 1.5 mm from the board edge (rule 22), a larger copper-to-edge minimum
  in the board's `.kicad_pro` staying; tracks keep the fab minimum. KRT seated parts at the board's copper-to-edge
  minimum, the fab floor, so a regulator's tab pad could stand 0.55 mm from the edge.
- The router no longer grants itself rip authority: KRT's reconciliation ripped the nets boxing in a net it could not
  route, and its cleanup passes then reshaped their copper, so `route component R8 --reroute` changed a third net
  (PWM_MISO) that the request never named. Only `--rip-existing` lets it rip now (`KICAD_RECONCILE_RIP_ESCALATION=0`
  in every KRT run).

## [0.7.1] - 2026-12-14

### Fixed

- `board apply-moves` (and the placement review's judge, which compares through it) counts the parts left off their
  ground's pour in both scores, ranked after DRC errors and before narrowed grounds and copper cost
  (`data.before.outside_pour`, `data.after.outside_pour`): a move that pushed a part off its pour and saved some track
  was kept as better. `board problems` and the scores share one count (`parts_outside_pour`). `draw-routes` and
  `steer-routes` move no part, so they leave it out on both sides.
- `board place-auto --repair-search first-clean` (the default) stops at a clean turn only when it leaves no more parts
  off their pour than the first routing did; a clean turn that pushed parts off it no longer ends the search, and the
  ranking weighs it against the other repairs.

## [0.7.0] - 2026-12-14

### Added

- Schematic readability rule 34: a block's frame keeps a clear margin (about 7 mm on A4) to the page border and the
  title block; close a block's inner gaps before letting `position_on_page()` squeeze it. `lint()` checks it as
  `frame-margin` (warning) when the frames stand less than 6.35 mm (`FRAME_MARGIN`) below the border or above the
  title block, on a sheet whose paper is known; `SheetGeometry` carries the frames and the drawing space for it.

### Fixed

- `board place-auto` no longer asks KRT's placer to keep two blocks both `near` and `apart`: a neighbour in the
  signal order that sits on the other ground (an analog front end next to the MCU) is now only `apart`. On a densely
  packed board this changes nothing measurable, since every block touches its neighbours there anyway.
- `board place-auto` ranks seeds and ground repairs by the parts left outside their traced ground's pour too, after
  unconnected items and DRC errors and before track length (`seed_key` takes `outside_pour=`). A repair that placed
  a seed again connected every pad but left an ADC front end of five parts off the analog pour, reached by tracks
  only, and was still kept as the clean result.
- `board place-auto --place-only` ranks seeds the same way: the parts left outside their ground's pour count right
  after refused misfits and lint errors, before lint warnings, crossings and airwire length (`seed_rank`). The
  placement key alone chose a seed with nine analog parts off the analog pour over seeds that kept them on it.
- `board place-auto` logs its progress to stderr: a line per seed routed (unconnected items, DRC errors, seconds)
  and a line per ground repair tried (the turn or the room, and its outcome). A run whose ground repair searched
  for 20 minutes per seed printed nothing until it finished.

## [0.6.0] - 2026-12-14

### Added

- `schematic review ROOT [--netlist FILE] [--llm-model M] [--llm-max-usd USD] GENERATOR...` (MCP `schematic_review`
  with `root` and `review: {netlist, llm_model, llm_max_usd}`): Claude Code, run headless, reviews how readable a
  generated schematic is and proposes a change list for it; the sheets themselves are never written. `GENERATOR...`
  is the command that draws ROOT with kicad_skill, as typed in the folder the review starts from (`--` before it
  when one of its arguments starts with `-`; at most 64 words, each 1 to 4096 characters with no control character,
  the rule `schematic-generator.json` keeps too); `--netlist` defaults to `<root>.net` beside ROOT. The MCP tool takes
  no generator: it runs only the one the file `schematic-generator.json` beside the root names, `{"argv": [...],
  "workdir": "."}` (at most 64 KiB; `argv` at most 64 words, the program and its arguments run without a shell,
  each 1 to 4096 characters with no control character; `workdir` read against the file's folder); with no such file it
  is refused (`GeneratorFileMissingError: no .../schematic-generator.json: the MCP tool runs only the generator that
  file names; commit one beside the root sheet, such as {"argv": ["python", "attiny/schematic.py", "smd"],
  "workdir": "../.."} ...`). The root, the netlist, the generator's program, `claude` and `kicad-cli` are checked
  before anything runs (`GeneratorMissingError: the generator nosuchgen is not on PATH; name it with its path`).
  A bare program name (`python`) is looked up on `PATH` with kicad-skill's own environment taken off (the `bin`, on
  Windows `Scripts`, folder of the venv or uvx archive it runs from), and the generator runs with that `PATH`, so the
  name means what it means in your shell, whether the CLI or the MCP server runs it; a name found only there is
  refused (`GeneratorMissingError: the generator python is on PATH only in kicad-skill's own environment .../.venv/bin, which a generator's name is not looked up in (there python is kicad-skill's, not the one your shell runs); name it with its path`).
  The generator runs first with the list approved so far (`sheet-changes.json` beside ROOT) into a temporary folder,
  and that drawing's key is the one to beat. When that drawing joins other pins than the netlist, the review is
  refused before the agent starts (`NetlistDiffersError: the approved drawing of .../top.kicad_sch joins other pins
  than the netlist .../top.net: update the board's netlist from the schematic, or name the right one with
  --netlist`). The agent works on read-only copies of that drawing and its PDF, with the schematic rules page,
  fenced to `schematic judge-changes`, `schematic check` and `--help`, writing only under `proposals/`. The list its
  judge kept last is judged again by the review, and when it makes the drawing better and joins the netlist's pins
  a folder `<root>.review-<YYYYmmdd-HHMMSS>/` is written beside ROOT and the answer is `yes` with its path
  (`data.proposal`): `changes.json` (the whole list), `report.json` (the key before and after, the sha256 of every
  input: the sheets and project beside ROOT, the approved list, the netlist and each file the generator's command
  names; the generator's setup; the agent's run), the judged sheets under `judged/`, `before.pdf` and `after.pdf`.
  Otherwise the answer is `no` and nothing is written. As for the placement review, the run spends at most
  `--llm-max-usd` (default `[llm] max_usd`), stops at its timeout (3600 s) and proposes what it reached, and an
  agent that ended with an error before any judged list, or a review whose every judged list ended in an error, is
  an error (exit 2).
- `schematic judge-changes --changes FILE` (CLI only), the review's judge, run in its workspace: the generator, ROOT,
  the board's netlist and the approved list come from `schematic-setup.json` there, the key to beat from
  `judge-best.json` (judged from the approved list when missing). The list is judged merged with the approved list,
  as `apply-review` merges it: an approved entry stays unless the list holds an entry for the same thing, which
  replaces it (`data.restored` names the approved entries kept, `data.changes` the list judged, which a review
  proposes), and a list with two entries for one thing is refused (`InputError`), so a list an agent wrote without an
  approved entry applies as judged rather than being judged again and answered `not-better`. It runs the generator
  with the list into a
  temporary folder (each run stopped at 300 s, its process tree killed), and counts the key, lowest best: entries
  refused or stale (plus one when kicad-cli's netlist of the result joins other pins than the board's), ERC errors,
  lint errors, lint warnings, crossings. A strictly better list whose sheets join the netlist's pins is kept as
  `proposals/best-changes.json` with its sheets under `proposals/best/` (answer `yes`). Calls may overlap: each reads
  the best key again once its list is judged, and stores a kept list, under a lock beside `judge-best.json`, so a
  worse list judged last never replaces a better one kept meanwhile (`JudgeBusyError` when another call holds the
  lock past 120 s). A workspace at or under the
  `proposals/` folder beside a `schematic-setup.json` is refused (`ProposalsWorkspaceError: .../proposals is at or
  under .../proposals, where a review's agent writes: a judge runs only in the workspace beside it, ...`), so the
  agent cannot judge with a setup of its own. `data.refused` and `data.stale` name each entry that could not be
  applied, with its reason (`"reason": "wire-overlap", "detail": "wires (54.61, 50.8)-(97.79, 50.8) and (88.9,
  50.8)-(105.41, 50.8) lie on one stretch"`). A generator that wrote no `drag-receipt.json` into the temporary
  folder is refused (`ReceiptMissingError: the generator wrote no drag-receipt.json into ...: its kicad_skill does
  not apply a change list (update the kicad_skill the generator imports), or the generator writes with Sheet.write,
  which applies none (a review needs a design written with Schematic.write)`), as is a run during which a file beside
  the real root changed (`RealFolderWrittenError: top.kicad_sch beside ... changed while the generator ran: either
  its kicad_skill ignores KICAD_SKILL_DESIGN_OUT and wrote the real sheets (update the kicad_skill the generator
  imports), or the generator writes with Sheet.write, which an older kicad_skill lets write the real sheet (a review
  needs a design written with Schematic.write), or another process wrote them meanwhile (run again once nothing else
  writes the design)`), one that timed
  out or failed (the end of its output in the error), and one whose receipt has another protocol or does not read;
  a receipt written by another kicad_skill names both versions (`ReceiptProtocolError: the generator's
  drag-receipt.json speaks protocol 2, this kicad_skill reads 1 (written by kicad_skill 0.0.1-other, this judge runs
  kicad_skill 0.5.0): use the same kicad_skill for the generator and the review`).
- `schematic apply-review PROPOSAL [--accept] [--force] [--] GENERATOR...` (MCP `schematic_apply_review` with
  `proposal`, `accept` and `force`): writes what a schematic review proposed, through the write guard. It runs only
  the generator its caller names, never the command the proposal's `report.json` stores: the CLI takes it as trailing
  words, as `schematic review` does, the MCP tool reads `schematic-generator.json` beside the root and refuses
  without it; the command named, its program made absolute as the review makes it, must equal the stored one and
  run in the same folder, else `GeneratorDiffersError` names both and nothing runs. It merges `changes.json` into the
  `sheet-changes.json` beside the root by what each entry changes (a move or a turn of one unit, a label by its net
  and place, a block by its name or its parts in any order): the approved entries `changes.json` does not name come
  first, then `changes.json` in its own order, each entry replacing the approved one of its key, so a turn listed
  after a move of its unit stays after it; a list holding two entries for one thing is refused (`changes.json holds two
  entries for the move of R2 unit 1 on top.kicad_sch (entries 0 and 1); apply-review replaces entries by what they
  move, so keep one of them`). With the entries as the review wrote them and a merge that changes none of them, the
  judged sheets, their project, the merged list and the receipt are written as they are (`step: written`), once
  the generator, run again with that list, writes the same files byte for byte (`data.reproduced`); when it does
  not, or when the only refusals the stored key counts are stale entries, the list is judged again as below.
  Otherwise the first call runs the generator with the merged list and judges it again, drops the entries it finds
  stale (`data.stale`) and judges the rest once more: when nothing is refused and the result is better than the
  drawing as approved, it is stored in the folder (`rejudged/`) and the answer is `no` (`step: rejudged`), and
  `--accept` then writes it (refused if `changes.json` changed again); otherwise `step` is `refused` or
  `not-better` and nothing is stored. When the generator, run twice with the same list (the check that it
  reproduces, then the judge after it), writes different files, nothing is written or stored (`step:
  not-reproducible`, `data.unreproduced` names the files): a generator must draw the same files for the same inputs,
  or none of its proposals can ever be written. Refused when a sheet, the root's project, the list beside the root, the
  approved list, the netlist or a file the generator's command names changed since the review, or a sheet, project
  or list was added beside the root (`step: inputs-changed`, `data.changed` names them). KiCad's autosave copy of a
  sheet (`_autosave-top.kicad_sch`, written beside a sheet KiCad has open) is no sheet: neither the review, the
  judge's check of the real folder nor apply-review counts it.
- `Schematic.write` applies the change list `sheet-changes.json` beside the root to a copy of the design before it
  writes, so moves on top of a generator's drawing survive every generator run. `Sheet.write` reads none, and while
  `KICAD_SKILL_DESIGN_OUT` or `KICAD_SKILL_SHEET_CHANGES` is set it writes nothing and raises
  (`SheetWriteInReviewError: Sheet.write refuses .../top.kicad_sch: KICAD_SKILL_DESIGN_OUT is set, ...; a schematic review needs a design written with Schematic.write: ...`), so a review's judge never has a generator of one sheet write the real file. An entry
  moves a symbol (`move`), moves a label, hierarchical label or power symbol (`label`, one on a wire's middle only
  along that wire), turns a symbol (`turn`, 90, 180 or 270 degrees, its wires deleted and routed again, refused for
  a part with more than 6 wired pins or when the drawing gets less readable; a turn drawing 1.5 times the wire it
  deleted or more is kept only when the lint gets strictly lower: errors, then warnings, then crossings; all turns
  of one list share a route search budget of 10,000,000 steps), or moves or turns a block (`block`, a
  netlist block by its name or a list of parts, about the centre of the members' bodies, its own wires and frame
  along). It names its sheet by file name and where the generator draws the part, label or block. An entry whose
  part is not there any more is stale: skipped with a warning (`entry 0 (move of R2 unit 1 on top.kicad_sch) is
  stale and skipped: R2 unit 1 sits at (76.2, 50.8), not at (78.74, 50.8)`). An entry that would change a
  connection or damage the drawing is refused, by reason (`connections-changed`, `body-overlap`, `wire-overlap`,
  `wire-on-wire`, `diagonal`, `left-frame`, `off-wire-label`, `no-clean-corners`, `turn-too-many-pins`,
  `no-route`, `turn-new-lint-error`, `turn-new-crossing`, `turn-too-long`, `turn-parallel-run`,
  `route-budget-spent`), and stops the
  write with `ChangeListError`, writing no sheet (`design/sheet-changes.json: 1 entry refused, no sheet written:
  entry 0 (move of R2 unit 1 on top.kicad_sch) wire-overlap: ... Remove it from design/sheet-changes.json and write
  again; design/drag-receipt.json lists every entry`). Every write that read a list writes `drag-receipt.json`
  beside the root: the entries applied, stale and refused with their reasons, the lint before and after, and the
  files written. For a review's judge, `KICAD_SKILL_SHEET_CHANGES` names another list and `KICAD_SKILL_DESIGN_OUT`
  an existing folder that takes every file instead (there a refused entry is listed and the rest written); either
  set but empty is refused. The list is read within caps (2 MiB, 256 entries, 64 parts a block, every number on the
  1.27 mm grid) and a malformed one refused as `InputError` naming every problem. `kicad_skill.schematic` exports
  `SymbolMove`, `LabelMove`, `SymbolTurn`, `BlockChange`, `ChangeListError`, `DragReceipt`, `read_receipt`,
  `read_sheet_changes`, `encode_sheet_changes`, `SHEET_CHANGES`, `RECEIPT`, `SHEET_CHANGES_VARIABLE` and
  `DESIGN_OUT_VARIABLE`. The format, the refusals and the review workflow are in the schematic rules page
  (`skills/kicad-skill/references/schematic-readability.md`), which the wheel ships as
  `kicad_skill/rules/schematic-readability.md`.
- Block moves on boards: an entry of a moves file (`board apply-moves`, `board judge-moves`, MCP
  `board_apply_moves`) may name a block, `{"block": "mcu", "rotate": 90, "shift": [0, 5]}`, as `board area` names
  each part's block (from the netlist's sheets, the roles file's `[blocks]` or the board's sheet names), or list
  two or more parts, `{"parts": ["U1", "R3"], ...}`. The group (each member's caps along unless `caps_along` is
  false) turns as one piece about the centre of the box around all its courtyards, then shifts, and is fitted and
  routed as part moves are; a part named twice moves once, and a list names at most 256 parts. A block the board
  does not have is refused as input (`the board has no block 'middle'; its blocks are left, right`), as is an entry
  naming both a block and parts, or neither. The placement review's agent may propose block moves, and its
  `changes.json` and `board apply-review` keep a block by its name.
- Two more kinds of `sheet-changes.json` entry, judged, refused, keyed and merged like the others. A text move
  `{"kind": "field", "sheet": "out.kicad_sch", "ref": "U3", "unit": 1, "field": "value", "from": [152.4, 83.82],
  "dx": -2.54, "dy": 0}` shifts a part's `reference` or `value` text (`from` is the symbol's origin; the shift goes
  along when the symbol moves or turns later, and the text keeps the corner of the body it stood at, so a pin line a
  later entry moves there never sends it to the other corner; a later entry of any kind that would leave a moved text
  over something, over a pin's line or away from its part is refused for it, with the reasons below); it is refused as `field-overlap` when the text then lies over other
  text, a body (its own part's included), a power symbol, a label or a wire, and as `field-far` when it stands more
  than 5.08 mm from its own body or nearer another part's body than its own. A flag move `{"kind": "flag", "sheet":
  "mcu.kicad_sch", "from": [113.03, 105.41], "dx": -2.54, "dy": 0}` slides the point where the `PWR_FLAG` standing at
  `from` leaves its line along that line and draws its wire again from there; a flag drawn on its line itself gets
  a wire of its own even with `dx` and `dy` 0. It is refused as `off-line-flag` when the new point is on no wire
  through the old one, as `flag-near-body` when the flag's graphic then stands closer than 2.54 mm to a part's
  body, as `flags-share-point` when two or more flags stand at `from`, and as `left-frame` when the flag and its wire
  leave a frame they sat in or the drawing area. `schematic review` may propose both. A text move is also refused as `field-over-pin` when the text then lies
  over a pin's line, its own part's or another's; a flag move also by the move checks. From Python the two kinds
  are `FieldMove`, naming its text by `FieldName` (an unknown name raises `ValueError`), and `FlagMove`, which
  `kicad_skill.schematic` exports beside the other kinds.
- Lint rules `field-distance` (warning: a reference or value more than 5.08 mm from its own body, or nearer another
  part's body than its own) and `power-near-body` (warning: a power symbol's or `PWR_FLAG`'s graphic closer than
  2.54 mm to a part's body; one on a pin of that part is `label-needs-wire`'s finding alone); `label-needs-wire` now
  covers a `PWR_FLAG` on a pin, a bend or a tee. The new warnings change the lint counts a change list's long turn or
  reroute is judged by (it is kept only when the lint falls), so an entry approved before can be kept or refused
  differently at its next write.

### Changed

- `Sheet.power_flag(at, rotation=0, stub=FLAG_STUB)` draws the flag on a wire of its own, 2.54 mm from `at` toward
  its graphic, and returns where the flag stands; the sheet draws the junction dot where that wire meets the line,
  so a flag never sits on a bend, a pin or a junction. A generator calling it unchanged draws the wire from this
  version on; `stub=0` puts the flag on `at` itself as before. A wire that would run into a part's body, over a pin
  or along the line at `at` raises `ValueError` naming the rotation that clears it, and so does a wire off a point
  holding a label, hierarchical label or power symbol, which would then sit where two or more wires meet (flag the
  line beside it). A change list's move, turn or
  block entry takes the flag and its wire along with the pin or label the wire leaves, as it took a flag standing on
  the pin; `problems()` names a flag whose wire meets nothing. `Layout.chain(..., flags=True)` puts each flag one
  `gap` off the line the same way; `Line.flags` still lists where each flag's wire leaves the line. A chain whose
  ground bus is one drop (a single part's ground pin) now raises `OverlapError` with `flags=True` and `gap=5.08`
  (`no room for a PWR_FLAG under the GND bus; place it with Sheet.power_flag`), where it drew the flag on the ground
  symbol's junction before; a larger `gap` does not help. Draw that chain with `flags=False` and put each flag with
  `Sheet.power_flag`, the ground one off the drop sideways (`rotation=90` or `270`).
- `place(..., fields="corner")` puts the reference above and the value below the corners of the part's body (its
  graphics, pins left out), the right corners first, then the left ones where a pin line of any placed part runs
  through the text, and past the pins' ends only where pins block both: a part with pins on all four sides printed
  its text up to 8.8 mm off its body. `fields="above"` and `"below"` stack both lines off the body's top or bottom
  edge the same way, centred, else from its right or left edge where a pin leaves that side, both lines at one
  spot: measured past the pins' ends, the outer line stood up to 6.28 mm off the body of an ATtiny85, NE555P, L7805,
  C_Polarized or USB_B_Micro, and the lint's `field-distance` flagged the drawer's own text.
- `kicad_skill.schematic` offers `FLAG_STUB` (the length of a flag's wire, `power_flag`'s default) and the text
  placement a sheet draws with: `place_fields(field_room(symbol, unit, at, orient), side, reference=...,
  value=...)` gives where a unit's reference and value go (`FieldSpots`), beside the unit's `FieldRoom`: its box,
  its body and its pin lines (`PinLine`).
- `text-overlap` counts a part's own body as an obstacle for its reference and value.
- The write guard protects a file named `sheet-changes.json` as it protects a design file: a tracked one with
  uncommitted changes is refused unless forced, and one git cannot restore gets a `.bak`. It was written as
  generated output before.
- A moves file's refusal names the entry's kind in each problem's place: `moves.0.part.rotate: Input should be less
  than or equal to 360` (`moves.0.rotate` before); a block entry's sit under `moves.0.block` (`moves.0.block: Value
  error, name a block or list the parts, one of the two`).
- `board review-placement` reads its judge's journal as a stream and holds only the calls it keeps, so its memory
  no longer grows with the number of judge calls: 40 calls of 20,000 numbers each peaked at 32 MB read as a list,
  and peak at 2.1 MB.
- The plugin's MCP server runs `kicad-skill==0.6.0`.

### Removed

- `kicad_skill.schematic` no longer offers `field_spots`, whose `"corner"` spot stands past the pins' ends, where a
  sheet no longer puts text; import `place_fields` instead (`kicad_skill.domain.schematic.sheet.field_spots` is
  still there for the spots on a box).

### Fixed

- `board apply-review` reads the review folder's `report.json` and `changes.json` with memory in proportion to the
  file, not to its read cap: a 62-byte file read under `report.json`'s cap peaked at 7.4 MB, and peaks at 0.13 MB.

## [0.5.2] - 2026-12-13

### Fixed

- A `--set` value holding a byte that is not valid UTF-8 (on POSIX it reaches Python as a lone
  surrogate) is again kept as the text given. The previous release handed such text to
  pydantic-core, which raised `TypeError`, and the command failed. The text is encoded before
  parsing, so the byte is refused like any other value that is not JSON.
- Runtime floor raised: `lib_layered_config>=9.1.1`, which keeps an environment value holding such
  a byte as text too.
- The plugin's MCP server runs kicad-skill 0.5.2.

## [0.5.1] - 2026-12-13

### Changed

- `--set` values are parsed with pydantic-core (`pydantic_core.from_json`, through the existing
  `pydantic` dependency) on every interpreter, free-threaded 3.14t and 3.15t included. orjson is
  no longer a dependency and the `orjson` extra is gone: orjson ships no free-threaded build and
  carries four unpatched advisories (PYSEC-2026-4403 to 4406). `NaN`, `Infinity` and a number
  that overflows a float are still refused, so such a value stays the string typed; so do a lone
  surrogate escape and nesting deeper than 200 levels. A large integer keeps its exact value.
- `stdlib_json_loads` and `select_json_loads` are replaced by `json_loads`.
- Runtime floors raised: `lib_layered_config>=9.1.0` and `lib_log_rich>=8.3.1` (the releases
  that dropped orjson too), `filelock>=4.3.3` on Python 3.11 and later.
- The plugin's MCP server runs `kicad-skill==0.5.1`.

## [0.5.0] - 2026-12-10

### Added

- `board review-placement BOARD [--roles FILE] [--netlist FILE] [--llm-model M] [--llm-max-usd USD]` (MCP
  `board_review_placement` with `board` and `review: {roles, netlist, llm_model, llm_max_usd}`): Claude Code, run
  headless, reviews a board's placement on a copy in a folder of its own, with the roles file, the netlist (staged as
  `board.net`, passed with `--netlist` to the agent's `board problems`, `board area` and `board judge-moves`, so
  blocks come from the schematic's sheet paths; `board nearest-fit` takes none) and the placement rules page, and proposes part moves; the board itself is never written. Bash is fenced to `board problems`, `board area`, `board nearest-fit`,
  `board judge-moves` and `--help`, and writing to the folder's `proposals/`. What the agent says decides nothing:
  the change list is read from the command journal (each `board judge-moves` call on the copy that its judge kept,
  in order, with the moves it judged) and judged again, call by call, on a fresh copy of the board, up to the first
  call that is no longer better. When that makes the placement better, a folder `<name>.review-<YYYYmmdd-HHMMSS>/`
  is written beside the board and the answer is `yes` with its path (`data.proposal`): `changes.json` (one list of
  moves per judged call; delete a call to reject it), the judged board under the board's own file name (on an
  unrouted board the moved parts' reference labels placed again), `before.png` and `after.png` (the whole board as
  given and as judged, both in one window holding the outline and every part, one past the edge included), and
  `report.json` (the sha256 of the board, its project files, the roles file and the netlist, and their names (`roles`, `netlist`); the key before, after and after each call; the agent's run, the
  model and the time; the sha256 of the judged board and of `changes.json`). The run is bounded so `report.json`
  stays under the 6.9 MiB it is read with, a cap sized from those bounds (at most 500 calls and 500 denials kept, the
  rest counted in `calls_cut` and `denials_cut`, each target cut to 1000 characters), and a report over that size is
  refused before anything is written. `report.json`, `changes.json` and a moves file are read as untrusted input
  whose memory does not grow with the file: one holding more than 65536 JSON values is refused before it is parsed,
  JSON nested deeper than Python parses and an integer of more than 4300 digits are refused as input, and a refusal
  names the first 10 problems and counts the rest. Otherwise the answer is `no` and nothing is written. On an
  unrouted board `data.stale_outlines` names each ground whose traced pour outline the proposal carries unchanged
  (`route all` pours a ground as its outline is drawn). The board, its file name (a report holds none with `:`, `\`
  or a control character), the roles file, the netlist, `claude`, `kicad-skill`, `kicad-cli`, the router build and
  the folder's name are checked before the agent starts. The run spends at most `--llm-max-usd` US dollars
  (default: `[llm] max_usd` in the configuration) and stops at its timeout (an hour, 3600 s); what its journal holds
  by then is judged, and `data.run` says what stopped it: `timed_out`, `stopped_at_cap` with the cap (`max_usd`),
  and the stream's result `subtype` and `is_error` as Claude Code reported them (`stopped_at_cap` is read from the
  documented subtype `error_max_budget_usd`). An agent that did not end normally (an error result, a non-zero exit,
  its timeout or its cap) and judged no call on its copy is an error, `AgentRunError` (exit 2), naming its exit code,
  its answer and its stderr: a `claude` that is not logged in reviewed nothing, so it never answers `no`. So is a
  review whose every `board judge-moves` call ended in an error, naming how many and the first error; one with a
  call that ran answers as ever, and either way `data.errored` counts the calls that ended in an error and
  `data.first_error` gives the first one's (`<type>: <message>`). On a routed board the re-judge routes each kept
  call's moved parts again: up to 32 calls, each router run up to 1800 s.
- `board apply-review PROPOSAL [--accept] [--force]` (MCP `board_apply_review` with `proposal`, `accept` and
  `force`): writes the board a placement review proposed, through the write guard. Refused when the board, its
  project files, the roles file or the netlist changed since the review, or a project file (`.kicad_pro`,
  `.kicad_dru`) was added, which a judge would now read (`data.changed` names them). With the calls
  in `changes.json` as the review wrote them (the file saved again with other line ends or spacing is not trimmed:
  `data.trimmed` compares the calls), the judged board stored in the folder is written as it is (a routed board is
  not routed again). With calls removed, reordered or edited it takes two calls. The first applies every call
  left, in order, on a fresh copy of the board with no gate per call, and judges the list as a whole: when the end
  result is better than the board as it is, it is stored in the folder (`rejudged/`) and the answer is `no` with its
  keys (step `rejudged`); when it ends no better (an equal key included), the keys are shown and nothing is stored
  (step `not-better`). An unrouted copy is judged after each call and counts a part a call leaves where it does not
  fit in its key. A routed copy takes every call's moves first and is then routed once, every part the list moved
  routed again, and that end result is judged (one key in `data.cumulative`). On either, a part the list leaves
  where it does not fit (a part meant to overhang the edge may stand past it, but not wholly off the board) is named
  in `data.misfits` and the result is not stored, its keys shown all the same (step `not-better`). The second call,
  with `--accept` (MCP `accept: true`), writes exactly that stored board, refused when `changes.json` changed again
  since. A call that writes nothing answers `no`, and `data.step` says what it did: `rejudged`, `inputs-changed`,
  `stored-changed`, `empty`, `not-better`, `nothing-to-accept` or `changed-again` (`written` when it wrote
  the board).
- `board judge-moves COPY --moves FILE [--roles FILE] [--netlist FILE]` (CLI only: the placement review's judging command): judges a
  list of part moves on a review's copy of a board and writes the copy only when it got better. An unrouted copy (no
  track, no via) is judged without KiCad by its placement key (`domain.pcb.placement_key`): parts refused (off the
  board, on another part), then lint errors, lint warnings without the `reference-*` rules, airwire crossings and
  airwire length, the ground nets left out; a routed copy as `board apply-moves` judges it, the moved parts routed
  again (`data.moves`). A move leaving a part that no longer fits is refused. The copy's git state is never checked;
  a KiCad lock still refuses the write.
- `board place-auto --place-only` (MCP `place.place_only`): KRT places the seeds and none is routed. Each seed, its
  electrolytics moved out of a hot part's way and its ground outlines traced, is judged by its placement key
  (`data.seeds[].key`, the key `board judge-moves` reports for it given the same `--roles` and `--netlist`), the seeds are listed best first by that key, and the best legal seed is written with its
  reference labels placed, for a placement review before routing. The answer is `yes` when the written seed's key
  has no refused part and no lint error. A place-only seed's routing fields (`unconnected`, `drc_errors`,
  `track_mm`, `signal_vias`, `cost`) are null. The routed judge across all seeds is what matters: on the pwm SMD
  board the seeds' routed scores ranged from 549 to 1130, so a placement-only pick can choose a seed that routes
  worse. Refused with `--repair-search`, `--repair-llm`, `--llm-model` or `--llm-max-usd` set away from its default.
- `KICAD_SKILL_JOURNAL`: when it names a file, every command appends the `--json` envelope of its result there,
  one line per run, whatever it printed, so a caller that runs commands through someone else reads each verdict
  from the journal.
- `board place-auto --repair-llm` (MCP `place.repair_llm`, with `llm_model` and `llm_max_usd`): when `board problems`
  lists an error on the board place-auto chose, Claude Code run headless repairs it with the step 10 tools, fenced to
  the six board commands and to writing its JSON files under `proposals/` of a folder holding a copy of the board,
  the roles file, the netlist (`board.net`, passed with `--netlist` to `board problems`, `board area` and
  `board apply-moves`) and the rules page (`--help` allowed and not counted). Its board is taken only when it scores better
  (unconnected, DRC errors, narrowed grounds, copper) with every pad on the same net; `data.llm` reports each
  writing call with the verdict the command itself journaled (`writes`), before and after, kept or why not
  (`refused`), and under `run` how the agent's run went (`calls`, each with its `tool`, `target` and whether it
  `failed`; `denials`, `cost_usd`, `turns`, `timed_out`, `subtype`, `is_error`, `stopped_at_cap`, `max_usd`). An agent
  that did not end normally and made no writing call is a failed repair: `data.llm.failed` says why, its board is not
  taken, and place-auto ends with `AgentRunError` (exit 2) after it has written the chosen seed without the repair. Measured on the pwm SMD board's seed 8: three runs
  each joined the open
  connection, at 0.33 to 0.61 USD and 73 to 142 s (`docs/research/2026-12-07-llm-repair-step-design.md`). Needs the
  `claude` command, logged in. The run is stopped at the cap or after an hour, and what its commands kept by then is
  judged all the same; a missing `claude` is refused before anything is placed. The model defaults to `opus`; the
  cost cap comes from the new `[llm]` configuration section (`max_usd`, default 10; environment
  `KICAD_SKILL___LLM__MAX_USD`), and `--llm-max-usd` (MCP `place.llm_max_usd`) overrides it for one run.
- The wheel carries the placement rules page as package data (`kicad_skill/rules/pcb-placement.md`, copied at build
  time from `skills/kicad-skill/references/pcb-placement.md`, which the sdist carries for that), so an installed
  package can hand it to an agent (`kicad_skill.adapters.claude_code.rules.placement_rules`).
- `kicad_skill.adapters.claude_code.headless.run_agent`: runs Claude Code headless (`claude -p`) as a fenced agent
  in one folder, for the LLM steps (place-auto's repair, the placement review): none of the user's plugins, hooks
  or MCP servers (`--setting-sources project --strict-mcp-config`), only the permission rules given
  (`--permission-mode dontAsk`),
  no stdin, its whole process tree stopped on timeout; the event stream is read back into every call with its
  outcome, the denials, turns and cost. Each fence was measured on Claude Code 2.1.337
  (`docs/research/2026-12-07-llm-repair-step-design.md`).
- The placer keeps room for every part's reference label while it packs and fills
  (`kicad_skill.domain.pcb.label_room`): a part takes, besides its courtyard, the box its reference will need at its
  own size, upright, 0.25 mm out on the first free side in the order `place_references` tries them (a connector's
  board side first), then turned. A label box keeps the first offset plus the label's own margin (0.75 mm) from
  every other courtyard and a text height from every other label, and stays on the board. `PlacementSpec.label_room`
  turns it off. `domain.pcb.silk` exports the label geometry it shares with `place_references`.
- `kicad_skill.domain.pcb.zones`: copper pours and keep-out areas written into the board text. A pour is one net's
  zone per copper layer over a given outline, or over the rest of the board (the board outline with every given
  outline, grown by the split gap, cut out as a hole, clipped to a convex board); pads join it by relief spokes or
  solidly. A fence is a keep-out with no tracks and, unless allowed, no vias. Every item is named
  `kicad_skill:<kind> <what>` and gets a UUID from its content, so `remove_named` takes away exactly what a pass
  wrote and `filled_areas` reads back the fill KiCad put in; `joined_fill_areas` measures a net's fill joined to a
  point, across the zones of the net that abut. Checked by refilling with kicad-cli.
- `kicad_skill.domain.pcb.cooling`: cooling copper for each heat part, laid out where it stands now: a box from its
  tab pad grown towards the tab side and to both sides (never back over the pins) until it holds half of rule 17's
  largest tabled area or reaches another net's pad or the edge; one solid zone of the tab's net per copper layer over
  it, above the ground pours; thermal vias in and around the tab pad unless the footprint brings its own; the tab
  pad joined solidly; and a keep-out over the box that keeps tracks out. `thermal_resistance` estimates C/W from the
  copper area with rule 17's TO-252 table.
- `kicad_skill.domain.routing.order`: the nets by routing pass (supply: the power entry chain's nets and every bulk
  capacitor's net; ground; signal) and the router runs of each pass.
- `board place-auto` (MCP `board_place_auto`) places a board with KiCadRoutingTools' placer: the schematic blocks
  become its groups (analog and digital blocks kept apart), every seed is routed by the ordered `route all` and
  judged by unconnected items, DRC errors, then track length plus 10 mm per signal via, and the best is written.
  A seed in which the placer left parts illegal (on another part, off the board) is listed with those parts and
  not routed, its routing fields (`unconnected`, `drc_errors`, `track_mm`, `signal_vias`, `cost`, `outside_pour`,
  `pour_strips`, `pour_split`) null; the other seeds stand. Each ground but the one that pours the rest gets a pour
  outline traced from its parts, and a part whose inclusion would cut the other ground's pour in two is left
  outside it, reached by a routed track.
- The placer holds each supply pin's 100n within 5 mm (rule 11), each bulk capacitor within 12 mm of the pin
  it serves (rule 13) and each net tie within 2 mm of the IC ground pin where the two grounds meet (rule 8). The
  supply pins' types from the netlist are written onto the board's pads, as KiCad's update from the schematic
  writes them, because the placer only holds caps to pins it knows by type.
- The written board's reference labels are placed beside their parts, clear of pads, holes and the edge (copper
  untouched); the run reports labels it could not place.
- `board pour-check BOARD [--net NET]...` (MCP `board_pour_check`, read-only) answers rule 6 for each ground net
  with a pour: is its copper one piece without its tracks? KiCad judges on a saved copy: the ground tracks come
  off, KiCad refills and runs its DRC, the vias that then dangle come off and the DRC runs again; every
  unconnected link left is pour pieces only tracks joined, and the answer is no. A pad outside every pour of its
  net (a part reached by a track on purpose) is taken off the net for the check and listed as `outside_pour`.
  `domain.routing.copper.without_copper` takes nets' tracks, vias by UUID and pads' nets off a board's text.
- Electrolytic capacitors get a thermal window (rules 13 and 18): `board place-auto` moves each one outside it
  before a seed is routed, to the free spot nearest where it stood that keeps its courtyard 10 mm from every heat
  part and, for a bulk capacitor, its supply pad within 25 mm of the pin it serves; one with no such spot stays and
  is listed per seed as `outside_window`, a moved one as `moved_to_window`. KRT holds a capacitor near its pin
  but refuses a minimum distance by design, so it had left C1 and C3 1 to 2 mm from the pwm boards' regulator.
  `Placer.keep_cool` (with a `Tether` to the pin) and `domain.pcb.thermal_window.keep_electrolytics_cool` do it.
- `board place-auto` makes room for that window: KRT packs a seed so tightly (on the pwm SMD board the courtyards
  cover three quarters of it) that no free spot is left, so the window pass ignores the movable parts, and KRT
  places the seed again with its heat parts, every electrolytic and the fixed parts locked
  (`place_auto.locked_around`); when that placement fails or leaves parts illegal, the seed keeps KRT's first
  placement and the capacitors are listed `outside_window`. The window pass places the capacitors one by one and
  tries once more with any left without a spot first. `Placer(text, spec=...)` takes its placement settings,
  `Placer.keep_cool(..., ignoring=...)` and `keep_electrolytics_cool(..., window=Window(least, most), ignoring=...)`
  are new.
- `route all` stitches its ground pours: after the fill, a filled piece of a ground net that nothing joins to the
  rest and that lies over copper of its net on the other layer gets one via there, at the spot deepest inside both
  pieces clear of pads, vias and via keep-outs, and the zones are filled again before the ground pass; a piece
  joins through one joined before it, and pieces that reach only each other get none. `data.order.stitch_vias`
  counts them per net. A ground pad cut off by a ring of signal track now needs no ground track when the other
  layer's pour lies under it. `domain.pcb.stitch` (`stitch_points`, `stitch_items`, `StitchRules`);
  `zones.net_fills` and `zones.pieces_abut` are public.
- `board place-auto` pours a traced ground in one piece: `ground_outline(..., join=Joining(most, width))`
  joins the outline's pieces with strips of ground copper 2 mm wide (`CORRIDOR`), from the piece holding an
  edge connector's ground pad (else the largest) to the nearest other piece along the shortest way that keeps
  clear of other nets' pads, each strip kept only when the other grounds' pour stays whole. A
  piece no strip joins is not poured (rule 6: no pour piece joined only by a track); its parts are reached by
  tracks and listed in `GroundOutline.apart` and the seed's `outside_pour`. `PlaceSeedData.pour_strips` counts
  the strips; `place_auto.with_ground_outlines` is public. Joining is off unless asked for.
- `route all` can narrow a ground track where the supply width cannot pass: with `OrderRequest.ground_neck`, a
  ground net its ground pass left open is routed once more with KiCadRoutingTools' `--escalation board` (the
  track narrows only where it must, down to the board's own minimums; the supply and signal passes stay exact).
  The pass is listed as `ground <net> neck` and `data.order.ground_necked` names the nets. Off by default, so
  every size stays exact unless asked; `ground_run(..., neck=True)` gives the pass's arguments.
- `PlacerOptions.reserved`: rectangles (`ReservedArea`) no part may stand in but the ones each allows, written
  into KRT's intent as `keepouts` (`reserve_areas`).
- `route_order.reroute_part(board, PartReroute(reference, order))` routes the connections of one part again on a
  board `route all` routed, after the part was turned or moved: its supply and signal nets are undone and routed
  again, its ground track chains deleted (`attached_tracks.without_attached_tracks`: up to a via or another part's
  pad; ground vias stay), the rest pour drawn anew around the ground outlines the board holds, and the grounds
  repaired as `route all` does (refill, stitch vias, ground passes, the neck if asked, solid pads).
- `net_islands.cut_off_pads(text, net)`: the pads of a net that its copper (fill pieces, tracks, vias, pads)
  does not join to the net's main copper. KiCad's DRC reports such a zone-to-zone link at (0, 0) and so cannot
  name them.
- `ground_reach.reach_areas(board, pads)`: the room beyond a part's courtyard beside each of those pads, on the
  sides the pad sits near (a corner pin two, an end pin one).
- `lint_support.part_fits(board, reference)`: a courtyard wholly on the board and clear of every other part on its
  side; `on_board` and `courtyards_overlap` moved there from the lint so the placer judges turns by the same rule.
- `board place-auto` repairs a seed whose routing leaves a ground pad cut off: the pad's part is turned by 180,
  then 90, then 270 degrees where it still fits (`place_auto.TURNS`), its connections and the pours made again,
  and the first clean result stands; otherwise the seed is placed again with that part held and room kept beside
  the pad, and routed with the ground neck allowed. The best result stands, a full-width ground before a narrowed
  one with the same connections. Each seed reports `ground_turned` (`J5 180`), `ground_reserved` (`J5.6`) and
  `ground_necked`.
- A part turned to free a cut-off ground pad takes its decoupling and bulk caps along: the group turns as one piece about the part's centre, every part of it must still fit, and all their connections are routed again (`domain.placement.turn_group`, `PartReroute.along`). A cap held where it is blocks the turn, recorded as a try that did not fit; the record names the group (`U1+C1+C2 180`).
- `board draw-routes BOARD --routes FILE [--roles FILE] [--keep better|always]` (MCP `board_draw_routes`): tracks
  drawn by hand, for where the router found no good way. Each route is one net, a width and legs (a polyline on
  one copper layer; each leg starts where the one before ends, on another layer, with a via there). Every corner
  becomes an arc tangent to both straights (`domain.pcb.drawn`): radius 3 x the width unless given, shrunk to half
  of each straight so the track leaves a pad straight, and a corner too tight for half the width is refused, never
  drawn angular. `"replace": true` takes the net's tracks off first (its vias stay). KiCad refills and checks the
  result, judged on the `board apply-moves` key; only a strictly better board is written, refilled. The moves
  file reader and the score are shared with `board apply-moves` (`json_file`, `validated`, `board_score`).
- `board steer-routes BOARD --steer FILE [--roles FILE] [--keep better|always]` (MCP `board_steer_routes`): the
  router steered rather than the track drawn. A JSON object of `passes` (router runs in order, each its nets, the
  copper layers it may use, its width, and whether its nets' copper is undone first), `keepouts` (rectangles no
  routed copper of the passes may reach) and `keep_away` (two net groups the router keeps a gap apart where it
  can, KRT's `--keep-away`). KRT keeps only a track's centre line out of a keep-out, so each rectangle is drawn
  grown by half the widest track plus the widest clearance, on a User layer nothing on the board uses, and taken
  off before KiCad refills and checks the result (`domain.routing.steer`). Copper found inside a keep-out anyway
  is reported (`data.entered`) and such a result is kept only with `--keep always`; otherwise it is judged and
  kept like `board draw-routes`. A ground net cannot be undone by a pass (that would take its pour connections, stitch and
  cooling vias with it): its pass must say `"reroute": false`. The MCP server's instructions now name the repair
  tools.
- `board area BOARD --x X --y Y [--radius R] [--roles FILE] [--netlist FILE]` (MCP `board_area` with
  `files: {roles, netlist}`, read-only; the netlist's sheet paths name each part's block): what surrounds one
  place, for whoever proposes a move there (`domain.pcb.area.board_area`). In the square of side 2R it lists each
  part whose courtyard reaches in (courtyard centre and box, angle, locked, block, roles such as heat source,
  power entry or decoupling for U1.8), each net with its pads there and how many track segments, vias and zones of
  it reach in, the board area and the part of it no courtyard covers (0.25 mm cells), and the placement lint's
  findings placed there. The answer is no when the window lies off the board; the radius is at most 50 mm.
  `--render FILE.png` (MCP `board_area_render`) also draws the window as a PNG an LLM can look at: kicad-cli plots
  the board page as SVG in KiCad's built-in colours (never the user's editor theme), the page is cropped to the
  window in board millimetres with a cross at the place (`domain.pcb.render.crop_svg`, which refuses a page in
  any other frame), and resvg draws it, 800 px wide. New dependency: `resvg-py` (MIT; wheels for CPython 3.10 and
  later, free-threaded builds included).
- `board nearest-fit BOARD REF --x X --y Y` (MCP `board_nearest_fit`, read-only): the move that puts a part's
  courtyard centre on the free spot nearest a point, at its own angle or a quarter turn, whichever lands nearer;
  free by `board apply-moves`' rule, the courtyard clear of every other (no packing gap, no label room)
  (`domain.pcb.moves.nearest_fit`, `Placer.nearest_free`). The answer's `data.move` has the shape a moves file
  takes, so it goes to `board apply-moves` as it is; only the part is fitted, its caps are judged when the move is
  applied. The answer is no when no spot on the board is free for it.
- `board problems BOARD [--roles FILE] [--netlist FILE]` (MCP `board_problems` with `files: {roles, netlist}`,
  read-only; the netlist's sheet paths name each part's block for the lint): every open problem of a routed board,
  errors first. KiCad refills and checks a copy; the list joins its DRC (violations and unconnected items), the
  placement lint, the ground pads the fill leaves cut off and the parts outside their ground's traced pour
  (`domain.pcb.problems.board_problems`). Each problem names its place and the parts and pads there, found by
  position (a pad's centre, else the courtyards holding it), never by KiCad's localised description. An unconnected
  item at a cut-off ground pad is that pad's problem, and a violation KiCad reports twice is one problem, so the
  list can be counted. The answer is yes when no error is open.
- `board apply-moves BOARD --moves FILE [--roles FILE] [--netlist FILE] [--keep better|always]` (MCP
  `board_apply_moves`, `moves.netlist`): applies a
  proposed list of part moves to a routed board and judges it. Each move turns a part about its courtyard centre and
  then shifts it, its decoupling and bulk caps along unless `caps_along` is false (`domain.pcb.moves.apply_moves`,
  `domain.placement.shift_group`); the fit of every moved part is judged after all moves, and a misfit is refused
  before any routing. The moved parts are routed again on a copy with the ground outlines traced anew, and the result
  is written only when it beats the board as it was on unconnected items, DRC errors, narrowed ground nets and
  copper cost (`--keep always` writes it regardless). On the board it writes, the reference labels of the moved
  parts and of each part whose silkscreen label a moved courtyard now covers are placed again (`data.labels`;
  `domain.pcb.moves.labels_to_place`, KRT `beautify_labels` scoped by `place_labels(refs=...)`); every other label
  stays where it is. It is the instrument for repairs an LLM or a person proposes where place-auto's fixed repairs
  leave a problem open.
- `board place-auto --repair-search first-clean|all|none` (MCP: `repair_search`): `first-clean` (the default) stops at
  the first clean repair; `all` tries every turn and the placement with room and keeps the best, to compare the
  methods. Either way each seed lists every repair it tried in `ground_repairs` (`RepairTry`: method `turn`, `room`
  or `neck`, target, whether it fit, unconnected items, DRC errors, narrowed nets, cost, seconds, and which one is
  kept), so which method wins where can be read across boards. `none` tries no repair: the seed stays as the
  router left it, the starting board for an LLM's repair with the repair tools.

### Changed

- A heat part's cooling copper stops short of an electrolytic capacitor's body, its pads on the tab's net
  included (rule 18): it had grown under one, and heat reaches an electrolytic through the copper (Nichicon).
- The bulk capacitor distance warning (`decoupling-distance`) and the hold `board place-auto` gives KRT for a bulk
  capacitor are 25 mm, the sourced figure ("no more than one inch away from the power pin", Porley), not 12 mm.

- `route all` routes in order (plan 5d): the supply nets first and wide (`--supply-width`, default 0.6 mm, where no
  `--power-net` names them), then the signals; ground is not routed with them. The one ground net with no zone on
  the board pours over the rest of it on both layers, each heat part (`--roles roles.toml`) gets its cooling copper,
  KiCad fills them, and only the ground pads the fill left unconnected are routed, each ground net in its own pass
  with the other grounds' zones fenced off; then a last refill and the DRC that decides the write. `data.order`
  reports the passes, the pours, the ground items open after the fill, the ground tracks and, for each heat part,
  its cooling zones' area, all the copper of its tab's net joined to the tab (a pour abutting the cooling zones is
  part of the heatsink) and rule 17's estimate from that joined copper. `--one-pass` keeps the single run.
- `kicad-skill --help` starts faster: it lists `mcp`, `route` and `board` without importing them (the MCP SDK and the
  routing code), so the listing no longer loads every command. The help text is unchanged.

### Fixed

- Two processes that find no KiCadRoutingTools build for the same commit (two sessions routing for the first time,
  or the workers of one test run) no longer both clone and compile it: a file lock beside the build lets one build
  and the others wait and reuse that build. Before, the second publish set the first build aside and deleted it
  while the first process could still be routing from it. `filelock` is now a runtime dependency.

## [0.4.0] - 2026-12-05

### Added

- The skill's `references/pcb-placement.md`: 30 numbered placement rules for boards placed from code
  (partitioning and signal flow, grounding, decoupling, power entry, thermal, analog front end, edges and holes,
  assembly, silkscreen), each naming who checks it, the facts to settle before placing, and a placement workflow;
  its sources and where they disagree are in `docs/research/2026-12-05-pcb-placement-rules.md`. SKILL.md and
  `references/design-review.md` point to it.
- `kicad_skill.domain.pcb.geometry.read_board(text)`: a board read as geometry from its text alone (KiCad's Python
  board module not needed): the outline and cut-outs chained from every `Edge.Cuts` drawing, each footprint
  (reference, value, side, origin, angle, locked, attributes, sheet data), its pads (board centre, absolute angle,
  size, drill, net in KiCad 10 and KiCad 9 form, pin function and type, copper outline with `roundrect` and `oval`
  corners rounded), its courtyard (each closed piece of the drawing as its own polygon, the hull when the drawing does
  not close, or without one the box of its drawings and its pads' whole copper) and reference text box (the ink KiCad
  draws, matched to `kicad-cli pcb export svg` on every side for capitals and digits), the zones and keep-outs of the
  board and its footprints, the vias, and the tracks (straight and arc, an arc also as a flattened polyline). Checked
  against `kicad-cli pcb export pos`, `export ipcd356` and, for tracks, `export ipc2581`, bottom-side parts as KiCad
  flips them included. `domain.pcb.polygon` holds the plane geometry it needs (point in polygon, crossings, distances,
  hull, flattened arcs). The footprint move reads footprints through the same `domain.pcb.frame` helpers; its output
  is unchanged.
- `kicad_skill.domain.pcb.lint.lint_board(board, *, overhang=(), limits=None)`: the placement page's drawer
  rules a script can measure, one finding each: `courtyard-outside-board` and `courtyard-overlap` (errors;
  each closed courtyard piece on its own, touching is not overlapping), `pad-edge-distance` (1.5 mm),
  `hole-keepout` (4.5 mm from a mounting hole's centre), `reference-over-pad` and `reference-outside-board`
  (warnings), `connector-edge` (3 mm), `smd-both-sides`, `polarity-orientation` and `reference-over-courtyard`
  (info). Parts named in `overhang` may stick out past the edge. Checked against KiCad's DRC where it has
  the same check: `courtyards_overlap`, `copper_edge_clearance` under a 1.5 mm project rule, and
  `silk_over_copper`. `Finding` and `Severity` now live in `domain.finding`, shared with the schematic
  lint (still importable from there); a finding also lists the parts and pads it names in `items`.
- `kicad_skill.domain.pcb.roles.derive_roles(board, *, netlist=None, given=None)`: what each part is for. Blocks
  from the netlist's sheet paths (SKiDL's group counter dropped where the group has one instance), else the board's
  sheet name, a caller's map winning; supply pins from the pads' pin types, else the netlist's, else guessed from
  net names and said so in `notes`; decoupling capacitors (bulk from 10 uF) and the supply pin each serves, its
  own block's first; edge connectors by footprint (terminal blocks and cable connectors, not pin headers or
  sockets). Heat sources, precision analog parts, overhanging parts and the power entry chain come from
  `GivenRoles`, or a `roles.toml` through `given_roles_from_toml`.
- `lint_board(..., roles=...)` runs the role rules after the geometry rules: `decoupling-distance` (warning past
  5 mm, error past 8 mm, bulk past 12 mm), `decoupling-missing` (error, no small capacitor within 10 mm),
  `decoupling-orientation` (info), `decoupling-order`, `thermal-distance` (an estimate, 10 mm), `thermal-vias`
  (info), `group-intrusion`, `group-spread` and `power-entry-order` (warnings). `connector-edge` now asks the
  roles, or without them the footprint, whether a connector belongs at an edge, so a pin header (an ISP header)
  inboard is no longer a finding. `group-intrusion` leaves every connector out of a block's area, and lets a part
  that shares a signal net with the other block, or the decoupling capacitor of such a part, sit at that block's
  border.
- `parse_netlist` reads each pin's electrical type (`Part.pin_types`) and the tool that wrote the netlist
  (`Netlist.tool`).
- `kicad_skill.domain.pcb.placer.Placer(text)`: places parts in a board text, never writing a file and never
  flipping a part. `place` moves a part to a courtyard centre and absolute angle (one footprint move each, so a
  locked part is refused and its keep-outs move with it); `pack` fills a region in reading order around what
  already sits there, keeping 1 mm between courtyards, 1.5 mm from the edge and 4.5 mm from a mounting hole's
  centre, and raises `RegionFullError` naming every part that found no spot; `fill` puts each part nearest the
  placed parts on its signal nets, refills biggest first when a part finds no spot, and may spill into an
  overflow area; `mate` puts a pad at an offset from another part's pad; `decouple` puts a capacitor's pad on
  the pin's net facing the pin about 2 mm from it, widening up to 5 mm before it gives up the facing; `apply`
  places a frozen `PlacementSpec` (fixed spots, regions, mates, decoupling, a power entry chain kept in order,
  parts kept from hot parts where room allows). A part turns a quarter only when it fits no other way. The power
  entry chain is laid as a path: the regulator first, as far from the input connector as the parts between need,
  then each part beside the one before it on the way to the regulator. An IC goes only where its decoupling
  capacitors also find their facing spot. `place_references` puts every reference designator beside its part.
- `kicad_skill.domain.pcb.silk.place_references(text, *, limits=None)` (rule 30): each shown silkscreen reference
  moved to the first free spot beside its part's courtyard, upright or turned a quarter only: off pad copper and
  vias, off every courtyard, clear of other silkscreen and of the board edge. A spot must also read as this part's
  label: at most 1 mm from its courtyard, its centre within the span of the part's pad centres, at least 0.5 mm
  nearer this part than any other, and a text height clear of every other reference where the two would read as
  one word; a connector tries the board side first. Kept at its size; shrunk in 0.1 mm steps to the fab minimum
  (1.0 mm) only when nothing fits, and a `reference-no-spot` finding names a reference that found no spot even
  then (it keeps its place and never travels further out). Checked with KiCad's DRC (`silk_over_copper`,
  `silk_overlap`, `silk_edge_clearance`) on placed copies of a real board.
- `kicad_skill.domain.pcb.ratsnest`: per net the minimum spanning tree over its pad centres (the airwires KiCad
  draws), the pairs of airwires of different nets that properly cross, and the total airwire length. Lint gains
  `airwire-crossings` (info, the count, ground nets left out).
- `Placer.untangle(refs=None, *, fixed=(), exclude_nets=None, include_ground=False, roles=None)` (plan 5b):
  turns parts half a turn about their courtyard centre where that lowers the airwire crossings, or keeps them
  and shortens the airwires; a tie in both is never kept, and passes repeat until one keeps nothing, in a fixed
  order. Locked parts, edge connectors, mounting holes and the caller's fixed parts never turn; ground nets are
  left out of the count unless asked for; a turn that would stop a small decoupling capacitor's supply pad
  facing its pin is undone (rule 12). The result lists the crossings before and after, every turned part, and
  the turned ICs and polarised parts for review (rules 7 and 28).
- `kicad_skill.domain.pcb.floorplan.plan_blocks(board, roles, *, fixed=(), order=None, regions=None)`: a
  `PlacementSpec` that keeps each schematic block together: one strip per block, side by side along the edge
  its fixed edge connectors line, in the order those connectors sit (a block without one goes where its signal
  nets pull it), each strip's free area in proportion to its parts' courtyards grown by the part gap, and no
  strip narrower than its widest part as it lies (the room taken from the other strips; only when the board
  cannot give every strip that much is one sized for its part turned a quarter). Inside a block the power entry
  chain comes first (its regulator leading), then the ICs, each small decoupling capacitor and net tie at its pin
  and each bulk capacitor near its pin. The caller may give the order or the regions.

### Changed

- `kicad-skill` needs `tomli` on Python 3.10, where `tomllib` is not in the standard library.

## [0.3.0] - 2026-12-05

### Added

- `board rename-net BOARD OLD NEW` (MCP `net_rename`): renames one net on every pad, track, via and zone of a
  board, and in a KiCad 9 net table, through the write guard; nothing moves. Names as KiCad shows them (`A/B`,
  `~{RESET}`). A new name the board already carries is refused, since the rename would join two nets.
  `kicad_skill.domain.sexpr.quoted` writes a quoted atom the way KiCad does.
- lint rule `text-overlap` now also reports a wire running through a label's text, other than the label's
  own line: a part's ground drop through a column of header labels read as a letter of each name, and no
  rule saw it.
- `Sheet.write` and `Schematic.write` set KiCad's label offset ratio to 0.5 (`LABEL_OFFSET_RATIO`) in the
  `.kicad_pro` named like the sheet or root beside it, keeping every other setting, and create a minimal one
  when there is none. At KiCad's default 0.15 a hierarchical label's name stood 0.19 mm behind its flag and
  read as part of it ("DAIN_SEL"); now the gap is 0.64 mm. A project file that is not KiCad's JSON is refused
  (`ValueError`) before anything is written.
- lint rule `label-spacing` (warning): a local label with a level wire or label less than 5.08 mm
  (`LABEL_LINE_SPACING`) above its own line, over its text. At the 0.5 ratio such a name sits nearer the line
  above and reads as its name (stacked header pins 2.54 mm apart).
- lint rule `label-on-stub` (warning): a local label at the free end of a stub whose other end joins
  a line; the name of a line belongs on the line itself. `Layout.line_label(net, at)` draws a local
  label on the middle of a horizontal wire and claims its room.
- `Sheet.annotate(value, at)` and `Layout.annotate(value, at)` write free text that names and never
  connects, for a net's name inside a block where a wire already carries the connection;
  `Sheet.annotations()` lists them. `Layout.chain(..., fit=Fit(names="annotation"))` writes the name of a net
  with pins outside the chain as such text just above the line, instead of a label on a stub.
- `Layout.part(ref, ByPin(pin, point))` places a part so that the named pin (a number or a unique
  pin name) ends at `point`, instead of its symbol origin. `ByPin` is exported from
  `kicad_skill.schematic`.
- `Layout.wire(*points)` draws a wire that `frame()` encloses, for hand-drawn branches and bends
  between placed parts.
- `Layout.power_pin(..., around="left" | "right")` routes a pin that faces away from its power
  symbol out past the part's body, pins and text to a symbol the right way up beside the part.
  Without `around` such a pin is still refused.
- lint rule `decoupling-order` (warning): a capacitor drawn nearer the supply pin or power output
  it serves than a smaller capacitor serving the same pin.
- `Layout.decouple(..., ground_level=y)` sets the height of each capacitor's ground symbol; the
  capacitors stay at the supply pin.
- `Layout.chain(..., fit=Fit(end_x=x))` stands the chain's last series part in a given column
  (a connector at the block's edge, over the last part of the row below); the line stretches to it.
- `Layout.power_pin(..., level=y)` and `Layout.chain(..., fit=Fit(ground_y=y))` set the height of the
  power symbol (a chain's: the one under its ground bus, the bus one gap above it), so the symbols of
  neighbouring groups can stand level. A height nearer the part than its own stub or bus would end
  is refused with `ValueError`. `Line.ground_symbol` says where a chain's ground symbol sits.
- lint rules `pin-needs-wire` (warning: a pin on another part's pin, or a pin two or more wires
  leave) and `label-needs-wire` (warning: a label or power symbol on a pin or where two or more
  wires meet, instead of at the free end of a wire of its own).
- A `Layout` refuses (`ValueError`) a wire that ends on a label or power symbol it placed: join the
  line beside it.

### Changed

- Lint measures label text at the 0.5 label offset ratio (checked against KiCad's rendering), and the `Layout`
  helpers claim the height a local label's text rises to, so a part or text placed onto it is refused.
- `Layout.chain()` puts the label of a net leaving the chain on the line itself instead of on a stub
  up from it, and lint `label-anchor` no longer reports a local label on the middle of a horizontal
  wire (a hierarchical label there, and a local label on a vertical wire's middle, still are).
- `run_tool` takes an `EnvChange` (variables to set, names or prefixes to drop) instead of a whole
  environment: every child starts from this process's environment, so it keeps what Windows needs
  to start a program, and `SYSTEMROOT` cannot be dropped. `git_environment` and `krt_environment`
  return an `EnvChange`; `child_environment(change)` builds the mapping.
- Skill text (schematic readability): a clamp pair stands in one column, both parts from one
  junction on the line, a step past the incoming net's label; parts that
  belong to an MCU pin on the same sheet are wired to it rather than joined by labels; new
  alignment rules 29-33 (ground and supply symbols of neighbouring groups at one height, signal
  labels and input pin ends in one column per side, stacked groups and alternative inputs sharing
  columns, wires into one part from above and below in one column, even spacing), each applied
  only where it adds no crossing.
- `Layout.chain` hangs the ground symbol on a stub of its own straight under the ground bus's last
  column, so the corner is a junction on wires; a label for a net that leaves the block stands on a
  stub up from the line instead of on the line. `Layout.decouple` puts an upward supply pin's symbol
  on a stub above the corner its capacitors' wire leaves from.
- lint rule `four-way-junction` is now `crowded-junction` and fires on five or more connections at
  one point: a cross with its dot is allowed (rule 13). Power symbols count as connections.
- `Sheet` draws a junction dot wherever wire ends and pins, a power symbol's included, make three
  or more connections, not only where three wire ends meet; a label does not count.
- `Layout.chain` draws the single capacitors hung after a part smallest nearest that part when its
  pin on the net is a power pin (a regulator's OUT), else nearest the next part when its pin is (a
  regulator's IN). Other columns keep their places; `hang(..., keep_order=True)` keeps the order
  given.

### Fixed

- A gate unit's reference and value are placed beside that unit's own graphics, not beside the
  whole package's outline, so they stay inside the block's frame.


## [0.2.0] - 2026-12-04

### Added

- Hierarchical designs: `kicad_skill.schematic.Schematic` holds a root sheet, and `new_sheet()`
  makes its child sheets. `Sheet.hierarchical_label(name, at, *, shape, rotation)` marks where a
  net leaves a child sheet; `add_sheet(child, *, name, file, at, layout=None)` draws the child's
  sheet symbol on the root with one sheet pin per hierarchical label (`input` and `passive` pins
  on the left edge, the others on the right; `SheetLayout` sets the size and sides) and returns a
  `SheetSymbol` whose `symbol["VIN"]` is the point to wire. `Schematic.problems()` checks every
  sheet, matches sheet pins and hierarchical labels in both directions, reports a part placed on
  two sheets or on none, and compares the connections of all sheets together (sheet pins
  followed, power symbols global) with the netlist. `Schematic.write(path)` writes the root file
  and one file per sheet through the write guard; a lock on the root refuses a change to any
  sheet. Two levels are drawn: the root and the sheets on it.
- `Sheet.lint()` and `Schematic.lint()` report what makes a sheet hard to read, as
  `Finding(rule, severity, message, at)` records with stable rule ids (`RULES`):
  `four-way-junction`, `wire-through-body`, `text-overlap`, `power-orientation`,
  `text-not-level`, `label-anchor`, `decoupling-distance`, `crossings`, `flow-direction`,
  `net-name-case` and `hierarchical-label-once`. Findings never block `write()`.
  `decoupling-distance` passes a capacitor wired to a pin it serves (an IC `power_in` pin or any
  `power_out` pin on its net, such as a regulator's output) whatever the wire's length, and warns
  about one reached only through a label or a power symbol that sits farther than
  `lint(decoupling_distance=...)` (12.7 mm by default) from the nearest such pin: "wire it to the
  pin or keep it within ...". `wire-through-body` covers sheet symbol boxes as well as part
  bodies, and passes a wire that leaves a pin straight outward past graphics beside the pin (an
  LED's light arrows).
  `Sheet.geometry()` returns the `SheetGeometry` the rules read; text sizes follow KiCad's stroke
  font.
- `Layout(sheet)` places parts by rule, so a drawing script names parts and anchors instead of
  coordinates: `chain()` with `hang()` columns (series parts left to right, columns down to one
  ground bus), `rail()`, `shunt()`, `decouple()` (smallest capacitance nearest the supply pin),
  `pull()` (pull-up above, pull-down below), `part()`, `pins()`, `edge_label()`, `power_pin()`
  and `frame()`. The netlist decides which pin of a part faces where; a pin faces the way its line
  points, from the body to its tip, and each unit of a multi-unit part is measured on its own.
  Every helper refuses an off-grid point (`ValueError`) and a part, text or symbol that would
  cover something placed before (`OverlapError`).
  `chain(..., flags=True)` puts a `PWR_FLAG` on each net of the line, the ground bus included,
  that holds a power input and no power output, and `Line.flags` lists where they went.
  `edge_label()` takes the hierarchical label's shape from the pin's electrical type (`passive`
  for a point that is no pin), so an output's sheet pin lands on the right edge, and draws the
  label level (rotation 0) at the end of a stub running up or down. `power_pin()` steps one gap
  out from a pin facing left or right before turning to the power symbol, and refuses
  (`ValueError`) a pin facing away from its symbol. `part()` without `facing` keeps the library
  orientation. A part with pins on all four sides gets its reference and value at its right
  corners.
- `problems()` reports a local label whose net reaches no pin on its sheet and a hierarchical
  label that connects to nothing, as KiCad's ERC reports `label_dangling`.
- Netlist fields on drawn sheets: `read_netlist` keeps each part's fields (`Part.fields`), and a
  drawn sheet writes every field other than Reference, Value, Footprint and Datasheet as a hidden
  property, and the Datasheet field from the netlist when it has one, so a BOM KiCad takes from
  the sheet keeps `LCSC`, MPN and the like.
- `Part.sheetpath`: the sheet path the netlist puts a part on (`(sheetpath (names "/power1/"))`,
  where SKiDL writes each `Group` and KiCad each sheet; `""` when the netlist gives none), so a
  drawing script can pick one block's parts from the netlist.
- `Sheet.place(..., fields="corner")` puts the reference above the part's top-right corner and
  the value below its bottom-right one.

### Changed

- `guarded_write`, and through it `Sheet.write`, `Schematic.write`, `write_footprint` and
  `write_fp_lib_table`, create a missing parent folder once the write guard allows the write.

- When `position_on_page()` refuses a drawing too large for the paper, its message says to split
  the drawing over more sheets of the same size, or to draw it smaller, in line with the rule of
  one paper size per design.
- The skill's schematic reference tags each readability rule with what checks it (a refusing
  call, `problems()`, a `lint()` rule id, a `Layout` helper, KiCad's ERC, or the drawer) and
  describes the drawing workflow from `Schematic` to a rendered PDF.

### Fixed

- A new file written through the write guard gets the mode any new file in its folder gets (the
  umask and the folder's default ACL decide), not the owner-only 0600 of a temporary file.


## [0.1.2] - 2026-12-04

### Added

- `Sheet.no_connect(at)` draws a no-connect flag on a pin the netlist leaves open, and
  `Sheet.power_flag(at, rotation=0)` draws KiCad's `power:PWR_FLAG` on a rail fed from off the
  sheet, so KiCad's ERC on a generated sheet no longer reports `pin_not_connected` for unused
  pins or `power_pin_not_driven` for connector-fed rails. `problems()` reports a no-connect flag
  on no pin or on a connected pin, and a power flag that touches nothing or sits on the middle of
  a wire.

### Changed

- Requires lib_layered_config 9.0.4 or newer.

### Fixed

- The Quickstart notebook, run outside a checkout of this repository, installed from
  `github.com/bitranox/kicad_skill`, a repository that does not exist, so its install cell
  failed. It now installs from `github.com/bitranox/kicad-skill`.


## [0.1.1] - 2026-12-04

### Changed

- README and INSTALL.md state that kicad-skill cannot be installed on free-threaded CPython
  (3.14t, 3.15t) on Windows: `mcp` requires pywin32 there, and pywin32 (312) publishes no
  free-threaded wheels. On Linux the free-threaded builds install and pass the tests.

### Fixed

- On Windows, a program the package's process runner starts with a caller-built environment
  keeps `SYSTEMROOT` from the calling process when that environment lacks it; a Python 3.10
  child exited 1 before running any code without it ("failed to get random numbers to
  initialize Python"). The CLI and the MCP server always built those environments from the
  process environment and were not affected; a caller passing its own environment to the runner
  was. `child_environment` now completes every child environment in one place.


## [0.1.0] - 2026-12-04

First release. kicad-skill designs KiCad 10 boards as code without the SWIG bindings KiCad 11
removes: KiCad's own checks through kicad-cli, manufacturing and JLCPCB files, routing and
re-routing with KiCadRoutingTools, a write guard for every KiCad design file the CLI, the MCP
tools and the Python builders write, the schematic and footprint builders as a Python API, an MCP server and a Claude Code skill.

### Added

- `kicad_skill.schematic`: draw a KiCad schematic sheet from code. Parts, values and footprints
  come from the board netlist (`read_netlist`), symbols and pins from the installed KiCad symbol
  libraries (`SymbolLibrary`, `default_symbol_dirs`); `Sheet` places units, runs wires, labels,
  power symbols, frames and notes, positions the drawing on the page, and `Sheet.write` refuses
  to write a sheet whose connections disagree with the netlist (`SheetError` lists every
  problem). It writes through the write guard (`force=True` overwrites uncommitted changes);
  an unchanged `.kicad_sch` is left untouched without asking the guard.
- `kicad_skill.footprint`: derive footprints from KiCad's stock library. `Footprint` reads a
  `.kicad_mod`, renames it, picks, replaces and adds pads, swaps outlines and merges a second
  footprint; its text is reproducible (UUIDs derived from the name and item position).
  `heatsink_pad` turns a screw hole into a plated heatsink pad with a grid of thermal vias.
  `write_footprint` and `write_fp_lib_table` write through the write guard (`force=True`
  overwrites uncommitted changes) and leave an unchanged file untouched without asking it.
- `kicad_skill.domain.sexpr`: one KiCad s-expression tokenizer following KiCad's lexer rules
  (C escapes in quoted tokens, `#` comments only at line start, atoms ending only at
  whitespace, NUL or a parenthesis) with two views: `parse` for analysis (brace escapes such as
  `{slash}` decoded, the written form kept, problems such as a truncated file or lists nested
  deeper than 200 levels reported rather than raised) and `loads` for editing (`Symbol`, numbers,
  quoted strings as written). `dumps` writes tab-indented, as KiCad 10 does.
- A `kicad` pytest marker for tests that need KiCad itself (kicad-cli, the installed
  libraries, a Python importing pcbnew); they skip, naming what is missing, without it.
- `THIRD_PARTY_NOTICES.md`, shipped in the sdist and the wheel.
- `kicad_skill.check`: KiCad's own checks through kicad-cli. `erc` and `drc` return typed reports
  (`ErcReport` per sheet; `DrcReport` with rule violations, unconnected items and schematic
  parity) with counts per severity, violations found by KiCad's untranslated type keys and items
  by UUID, so a KiCad running in any language gives the same result. `DrcReport.parity` says
  whether the board was compared with its schematic at all: kicad-cli reports an empty parity
  list, and exits 0, when there is no schematic. `netlist_equivalence` checks that a schematic
  joins exactly the pins of a netlist, net names ignored (`connectivity_diff`, `pin_groups`), and
  `courtyard_overlaps` names the parts whose courtyards collide, matched by footprint UUID read
  from the board file.
- `kicad_skill.fab`: manufacturing files through kicad-cli. `export_fab` writes Gerbers for every
  copper layer the board declares (inner layers included), Excellon drill files with Gerber drill
  maps, the zip for the board house, the BOM (`bom_rows`: one row per value and footprint, R2
  before R10, mounting holes left out), the schematic PDF, and optionally the pick-and-place file
  and 3D renders; it refuses a netlist the schematic does not match. `export_jlc_assembly` writes
  JLCPCB's BOM and CPL for the fitted parts only and names the parts without an LCSC number,
  fitted parts without a position and placed parts that are not assembled. `JLCPCB` holds the
  board house's limits and `dru_text` the KiCad custom rules written from them.
- `KICAD_CLI` names the kicad-cli to run instead of the one on `PATH`; every kicad-cli call goes
  through one runner with a timeout.
- `default_footprint_dirs` beside `default_symbol_dirs`: both read KiCad's `KICAD10_*_DIR` (and
  KiCad 9 and unversioned) variables first, then the platform's KiCad 10 install, on Windows the
  per-user install under `%LOCALAPPDATA%` before the machine-wide one.
- `kicad_skill.guard`: the write guard every KiCad design file goes through, whether the CLI,
  an MCP tool or a builder (`Sheet.write`, `write_footprint`, `write_fp_lib_table`) writes it
  (`.kicad_sch`, `.kicad_pcb`, `.kicad_pro`, `.kicad_mod`, `.kicad_sym`, `.kicad_dru`,
  `fp-lib-table`, `sym-lib-table`; generated outputs are written freely). A KiCad lock beside
  the file (`~<name>.<ext>.lck`) or, for a project's files and library tables, the project's
  `~<project>.kicad_pro.lck` refuses the write even with `force`, naming the lock's owner and how
  to clear a stale lock; a tracked file with uncommitted changes is refused unless `force` is set
  (a `.bak` then keeps the uncommitted text); a file git cannot restore (outside a repository, or
  untracked) gets a `.bak` first. `guarded_write` replaces the file atomically and reports bytes
  before and after and lines added and removed. git is run through the package's one process
  runner, with the caller's `GIT_*` variables removed.
- CLI commands over KiCad's own tools: read - `version` (kicad-cli in use), `erc`, `drc`,
  `netlist export`, `netlist same` (two of `.net`, `.kicad_sch`, `.kicad_pcb`, compared by the
  pins each net joins; a board is read from its pads' nets) and `schematic check` (ERC plus the
  schematic against `<name>.net` and `<name>.kicad_pcb` beside it, a missing one reported as
  skipped); write - `fab export`, `bom`, `jlc`, `jobset run` and `drc --refill-zones
  --save-board`. Every command takes `--json` (`{ok, command, answer, data, skipped}`, and
  `error: {type, message}` when it cannot run, usage errors included) and `--json-bare` (the data
  alone, or `{type, message}`); diagnostics go to stderr. Exit codes: 0 yes/clean, 1 no
  (violations, differences, a refused write), 2 could not run. `--fail-on error|warning` sets
  which violations make ERC/DRC answer no. A write that can hit a KiCad design file (zone refill,
  a BOM path, a jobset whose DRC job saves the board) goes through the write guard and takes
  `--force`; zone refill runs kicad-cli on a copy and replaces the board atomically.
- `kicad_skill.domain.board.board_netlist`: a board's netlist from the nets its pads carry.
- `kicad-skill mcp`: an MCP server on stdin/stdout (the official `mcp` SDK, `mcp>=2.3.0`, whose
  `FastMCP` is called `MCPServer` from 2.0). Read tools `version`, `erc`, `drc`, `netlist_same`,
  `schematic_check`; write tools `netlist_export`, `bom`, `fab_export`, `jlc`, `jobset_run`,
  `drc_refill`. Each tool runs the same operation as the CLI command and returns the same
  envelope; a failure is a tool error naming its type. Writes are on and go through the write
  guard with a `force` parameter; read tools carry the read-only hint.
  The root group loads the `mcp` command only when it runs or help lists it, so the other
  commands never import the MCP SDK.
- `.mcp.json` registers the server for work in this repository as `uv run --project
  ${CLAUDE_PROJECT_DIR:-.} kicad-skill mcp` (the checkout); the plugin pins the release.
- KiCadRoutingTools built from source (`kicad_skill.adapters.krt.provision`): the repository named
  in the new `[krt]` configuration section is fetched at one full commit sha (default: upstream at
  the commit of release v0.24.3; a fork works the same way), `git rev-parse HEAD` must equal the
  pin, the `*.patch`/`*.diff` files of the optional `krt.patches` folder are applied with
  `git apply`, uv makes the router's own environment from its `requirements.txt`, and
  `cargo build --release --locked` builds its Rust core. A `manifest.json` records the commit,
  patches, Python and package versions, toolchain and the built module's SHA-256; a build is
  reused only while that manifest still matches. Missing git, uv, cargo or rustc is reported by
  name with how to install it. KiCadRoutingTools' own `build_router.py`, which downloads
  unhashed binaries, is never run.
- Routing rips no net outside the request by default: without `rip_existing` (`--rip-existing`)
  every route run passes `--max-ripup 0`. KiCadRoutingTools otherwise rips up to 3 blocking nets
  outside the scope and does not always restore them (measured on a real two-layer THT board:
  re-routing two nets broke a third).
- Test marker `krt`: builds KiCadRoutingTools from the pinned commit into a session temp cache
  (about 31 s with warm cargo and uv caches) and routes real boards: a ring of four nets on stock
  resistors is routed, a part turned, its nets' copper deleted and routed again at 0.5 mm (only those
  nets change, 0 unconnected, 0 DRC errors), and a part of a real two-layer THT board is turned
  and re-routed.
  Skipped, with the reason, only when cargo is missing.
- CLI `kicad-skill route setup|all|nets|component|undo` and `kicad-skill board move`, and MCP tools
  `route_setup`, `route`, `route_undo` and `footprint_move`: the same operations, the same envelope,
  exit codes 0/1/2, every board write through the guard with `--force`/`force`. Rules per run:
  `--track-width`, `--clearance`, `--via-size`, `--via-drill`, `--power-net PATTERN=WIDTH`,
  `--escalation off|board|fab` (default `off`), `--rip-existing PATTERN`; `nets` and `component`
  take `--reroute` (delete that copper first); `all`, `nets` and `component` take `--keep-partial`
  (MCP `route`: `keep_partial`) to write a result that leaves nets unconnected or DRC errors.
  KiCadRoutingTools leaves GND/VCC/VDD-like nets out of a component scope; in `route component`
  each `--power-net` pattern that matches one of the parts' nets adds that whole net to the run,
  and `route undo --components --power-net PATTERN` (MCP `route_undo`: `power_nets`) deletes it.
  The loop after turning a part: `board move BOARD R8 --rotate 90`, a commit (or `--force` on the next write), then
  `route component BOARD R8 --reroute`. The router build
  comes from the new `[krt]` configuration section (documented in CONFIG.md); `kicad-skill mcp`
  reads it at start, so a configuration that does not load stops it with exit 78. `route` and
  `board` load lazily.
- Footprint move at file level (`kicad_skill.domain.placement.move_footprint`, operation
  `move_board_footprint`): turn one part by an angle and/or put its origin at x/y, written through the
  write guard. It turns about the centre of the part's courtyard by default (taken in the part's own
  frame; fallback the box around its drawings and pads), or about its origin as KiCad's rotate does.
  The edit rewrites only the numbers that place the part: the footprint's `(at)`, the absolute
  angles of its pads, properties and texts, and the board coordinates of zones inside it (keep-outs);
  every other byte stays as KiCad wrote it. Locked parts, and parts holding a dimension, text box,
  image, table or barcode, are refused. A test checks pad positions and angles, the part's placement
  and its zone corners against pcbnew's own `FOOTPRINT.Rotate` within 2 nm, for stock parts, a part
  on the bottom side and parts of a real two-layer THT board. KiCad flips a text that would read
  upside down when it next saves the board; this edit leaves the text at the turned angle.
- `kicad_skill.domain.sexpr.spans`: every list and atom of a KiCad file with its place in the text,
  for edits that replace exactly the characters they change.
- Routing operations (`kicad_skill.adapters.operations.routing`): `route_board` carries out a
  `RouteRequest` - route, undo (delete the copper of) or re-route every net, named nets or the nets
  of named components, with per-run rules (track width, clearance, via size and drill, power-net
  patterns with their widths, `escalation` defaulting to `off` so sizes stay exact, nets that may
  be ripped up). The write guard is asked before the router is even built; KiCadRoutingTools runs
  on a copy of the board, its `.kicad_pro` and `.kicad_dru` (a re-route is an undo then a route on
  that copy), and KiCad's DRC checks the routed copy beside the board's own project and rules
  (zones refilled for the check only). A route or re-route replaces the board, through the guard,
  only when every run succeeded and the DRC shows no unconnected item and no error; otherwise the
  board stays as it was, the answer is no and `data.not_written` says why (`keep_partial` writes it
  anyway, still answering no). An undo is written once its run succeeded. The outcome names every
  net whose tracks or vias changed, or would have changed (compared by geometry, read with the
  package's own s-expression reader), and the DRC's unconnected items and errors by type; the
  answer is yes when every run succeeded and, for a route, nothing is unconnected and no error is
  left. `route_setup` builds or finds the
  router. Measured on a real two-layer THT board: re-routing two nets at 0.5 mm took 5.7 s,
  changed exactly those two nets (19 others unchanged), 0 unconnected, 0 errors.
- The process runner starts the router's tools too (`find_tool`, `run_tool`, `ToolMissingError`);
  it stays the package's only process start.
- The `kicad-skill` skill (`skills/kicad-skill/SKILL.md`): when to use the CLI, the MCP tools or
  the Python API, the write guard's rules, the move-then-re-route workflow, how to judge a route
  result, the checks before an order, and pointers into its reference pages. A test keeps it under
  the 20,000 characters a compaction keeps and checks that every command and option it names exists.
- Claude Code plugin: the repository is its own marketplace (`.claude-plugin/marketplace.json`)
  with one plugin, `kicad-skill`, which ships the skill and the MCP server pinned to the release
  (`uvx kicad-skill==0.1.0 mcp`). Install with `/plugin marketplace add bitranox/kicad-skill` and
  `/plugin install kicad-skill@kicad-skill`.
- README for kicad-skill.

