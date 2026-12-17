# Centre and widen tracks: design

A file-level pass after routing, beside `board round-bends`. The user's words: "if there is enough space between pins,
distribute tha space evenly and make the tracks thicker", weighed against the ground pour: "I dont want to loose too
much ground pouring, but supply lines are also important".

## What widens

- **Supply nets** (as the role reader finds them from the pins' power types) widen into free room up to the smaller of
  2 x their routed width and 3.0 mm. `--max-width 'PATTERN=MM'` (repeatable, fnmatch on the net name) replaces the
  3.0 mm for the nets it matches.
- **Signal nets** keep their routed width: they carry milliamps, and width would only take ground pour.
- **Ground nets** keep their width: the pour carries them.
- No track gets narrower than it was.

## The pour budget

The board is written only when every ground pour keeps its piece count (a pour of one piece stays one piece, as
`board pour-check` asks) and keeps at least 95% of its filled area (`--keep-pour PERCENT`). Supply nets are widened one
at a time, the widest-routed first (a stand-in for current: the board holds no current figures), each on top of the
ones kept; a net whose widening would break the budget, or add a DRC error or an unconnected item, is left as routed
and named with the reason. The result reports each ground pour's pieces and area before and after.

`--net PATTERN` (repeatable, fnmatch) widens more nets beside the supply nets. The role reader types a net as supply
only from a power pin on it, so the nets of a power entry chain (connector, fuse, reverse-polarity diode) before the
regulator are found by a walk instead (`domain/pcb/entry_chain.py`): from each supply net through parts referenced
`F`, `D`, `L` or `FB` whose pads sit on two nets, neither ground, to an edge connector. A resistor is never stepped
through, so a pull-up to a terminal pin stays a signal. Measured on both pwm boards: exactly `VIN_FUSED` and `VIN_RAW`
(J1, F1, D1), and the same widening `--net 'VIN_*'` gave before.

## Centring

A straight piece is moved to the middle of its gap only where the ground pour cannot reach the gap on either side
anyway: the free room on each side is below the pour's reach on that layer, its clearance plus its minimum width
(0.55 mm on the pwm boards), and below 1.0 mm on a layer with no pour. Beside copper of another net a pour needs one
clearance more; the rule leaves those gaps alone, on the safe side. A centred piece keeps its direction, and so do its
neighbours: each joint slides along the neighbour's own line. So the router's 45 and 90 degree geometry stays, and
`board round-bends` can run afterwards.

A piece stays where it is when an end lies on a pad or via of its own net, on a third track or on an arc, when a
neighbour meets it at less than 15 degrees, when a joint would slide past a neighbour's far end or leave it shorter
than its width, or when a neighbour would come nearer to foreign copper than its clearance (or nearer than it already
was). A shift under 0.01 mm is not made. One pass moves each piece once and leaves a piece near a moved one alone;
finish-tracks runs three passes.

Centring runs before widening and is judged by KiCad as a whole, by the same rule as a widening; refused, the board
keeps the routed positions and the widening goes on from there (`data.centring_reason`).

## The free room

For each side, how far the whole piece can move square to itself before its copper comes within the clearance of
something foreign (`keep_clear.KeepClear.foreign`), found in steps of 0.02 mm and then halved to 0.0005 mm. The free
room is that shift plus the clearance kept. Own-net copper does not limit it.

Curves are flattened for these distances, and a flattened curve's corners lie on the curve, so its flat sides lie
inside the true copper: a 16-gon circle pad by r(1 - cos(pi/16)), a rounded pad by up to 0.01 mm, an arc track by up to
0.05 mm. Each shape carries that amount as slack and every distance subtracts it; without it KiCad refused widenings
for 0.249 mm to a round pad where 0.25 mm was due.

## Judge

Pure text in and out, as round-bends: the caller refills the zones and runs KiCad's DRC; the board is written only
when DRC shows no new error and no new unconnected item and the pour budget holds, through the write guard. The result
names every piece it moved or widened, and every one it left with the reason.

## Command

`board finish-tracks BOARD [--max-width PATTERN=MM]... [--net PATTERN]... [--keep-pour PERCENT] [--force]`, MCP
`board_finish_tracks`. Run before `board round-bends`.

## Measured before building (2026-12-17, rough ray-march probe, 2 mm horizon)

| Board | straight pieces | foreign copper on both sides | off-centre by more than 0.1 mm |
|-------|-----------------|------------------------------|--------------------------------|
| THT   | 283             | 186                          | 147                            |
| SMD   | 119             | 45                           | 32                             |

Of those, the pieces in gaps the pour cannot reach (built rule, three passes): THT 3, SMD 0. Widening on the built
code: THT +5V 40 of 51 pieces and VIN 10 of 10 wider, ground pours at 97.6% and 99.1% of their area; SMD +5V 52 of 54
and VIN 16 of 17, pours at 99.1%; DRC 0 errors, 0 unconnected before and after on both.
