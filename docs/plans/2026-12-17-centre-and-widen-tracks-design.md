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

The board is written only when every ground pour is still one piece (`board pour-check`) and keeps at least 95% of its
filled area. Supply nets are widened one at a time, the widest-routed first (a stand-in for current: the board holds no
current figures); a net whose widening would break the budget is left as routed and named. The result reports each
ground pour's area before and after.

## Centring

A straight piece is moved to the middle of its gap only where the ground pour cannot reach the gap on either side
anyway: the room on each side, before and after the move, is below the pour's minimum width plus two clearances. A
centred piece keeps its direction, and so do its neighbours: each joint slides along the neighbour's own line. So the
router's 45 and 90 degree geometry stays, and `board round-bends` can run afterwards.

A piece stays where it is when an end lies on a pad, a via or a third track, when a neighbour is an arc, or when a
neighbour would get shorter than its own width or come too near foreign copper.

## The free room

Measured along the piece at points a fixed step apart, away from its ends: for each side, how far the track's edge can
move before it comes within the clearance of something foreign (`keep_clear.KeepClear.foreign`). The room of a side is
the least over the points. Own-net copper does not limit it.

## Judge

Pure text in and out, as round-bends: the caller refills the zones and runs KiCad's DRC; the board is written only
when DRC shows no new error and no new unconnected item and the pour budget holds, through the write guard. The result
names every piece it moved or widened, and every one it left with the reason.

## Command

`board finish-tracks BOARD [--max-width PATTERN=MM]... [--force]`, MCP `board_finish_tracks`. Run before
`board round-bends`.

## Measured before building (2026-12-17, rough ray-march probe, 2 mm horizon)

| Board | straight pieces | foreign copper on both sides | off-centre by more than 0.1 mm |
|-------|-----------------|------------------------------|--------------------------------|
| THT   | 283             | 186                          | 147                            |
| SMD   | 119             | 45                           | 32                             |

How many of the off-centre pieces lie in gaps the pour cannot reach is not measured yet.
