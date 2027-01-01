"""The tracks of chosen nets that run from a part's pads: what a turned part's re-route deletes first."""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part, track, via

from kicad_skill.domain.pcb.attached_tracks import attached_tracks, without_attached_tracks
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.geometry import read_board

#: J5 at (20, 20) with its GND pad 1 at (19, 20) and its SIG pad 2 at (21, 20); R1's GND pad at (30, 20).
J5 = part("J5", 20, 20, pad("1", -1, 0, "GND"), pad("2", 1, 0, "SIG"))
R1 = part("R1", 30, 20, pad("1", 0, 0, "GND"), pad("2", 2, 0, "SIG"))
#: From J5.1 down to a via, and on from the via to R1.1.
TO_VIA = (track("GND", (19, 20), (19, 25)), track("GND", (19, 25), (24, 25)))
VIA = via(24, 25, "GND")
PAST_VIA = track("GND", (24, 25), (30, 20))


def _kept(*items: str, nets: tuple[str, ...] = ("GND",)) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    text = without_attached_tracks(board(*items), ["J5"], nets).text
    return [((t.start.x, t.start.y), (t.end.x, t.end.y)) for t in read_board(text).tracks]


def test_the_chain_from_the_pad_goes_up_to_a_via_and_the_via_stays() -> None:
    assert _kept(J5, R1, *TO_VIA, VIA, PAST_VIA) == [((24, 25), (30, 20))]
    assert (
        len(read_board(without_attached_tracks(board(J5, R1, *TO_VIA, VIA, PAST_VIA), ["J5"], ("GND",)).text).vias) == 1
    )


def test_a_chain_stops_at_another_parts_pad() -> None:
    direct = (track("GND", (19, 20), (25, 20)), track("GND", (25, 20), (30, 20)), track("GND", (30, 20), (35, 20)))
    assert _kept(J5, R1, *direct) == [((30, 20), (35, 20))]


def test_tracks_of_nets_not_named_stay() -> None:
    signal = track("SIG", (21, 20), (32, 20))
    assert _kept(J5, R1, signal) == [((21, 20), (32, 20))]


def test_tracks_on_the_other_layer_than_an_smd_pad_stay() -> None:
    back = track("GND", (19, 20), (19, 25), layer="B.Cu")
    assert _kept(J5, back) == [((19, 20), (19, 25))]


def test_the_indices_name_the_tracks_in_board_order() -> None:
    text = board(J5, R1, PAST_VIA, *TO_VIA, VIA)
    assert attached_tracks(read_board(text), "J5", ("GND",)) == frozenset({1, 2})


def test_a_track_on_the_other_layer_that_meets_the_chain_without_a_via_stays() -> None:
    down = track("GND", (19, 20), (19, 25))
    back = track("GND", (19, 25), (24, 25), layer="B.Cu")
    assert _kept(J5, down, back) == [((19, 25), (24, 25))]


def _named(item: str, uuid: str) -> str:
    return item.replace("(net", f'(uuid "{uuid}") (net', 1)


#: A locked track, one a block group holds, one a group of the user's holds, and one that is neither: which stay.
_HELD = {
    "locked": (("(width 0.25)", "(width 0.25) (locked yes)"), "", True),
    "in a block group": (("", ""), "block:left", True),
    "in a group of the user's": (("", ""), "mine", False),
    "loose": (("", ""), "", False),
}


@pytest.mark.parametrize(("lock", "group", "stays"), _HELD.values(), ids=_HELD.keys())
def test_a_ground_track_at_the_pad_stays_when_it_is_locked_or_a_blocks(
    lock: tuple[str, str], group: str, stays: bool
) -> None:
    held = _named(TO_VIA[0], "t1").replace(*lock) if lock[0] else _named(TO_VIA[0], "t1")
    groups = [render_group(BoardGroup(group, "g1", ("t1",)))] if group else []
    assert (((19, 20), (19, 25)) in _kept(J5, held, *groups)) is stays


def test_a_via_ahead_of_the_tracks_does_not_shift_which_of_them_stays() -> None:
    locked = TO_VIA[0].replace("(width 0.25)", "(width 0.25) (locked yes)")
    assert ((19, 20), (19, 25)) in _kept(J5, VIA, locked, PAST_VIA)


@pytest.mark.parametrize("held", ["locked", "in a block group"])
def test_a_chain_ends_at_a_track_that_stays_as_it_does_at_a_via(held: str) -> None:
    """From J5.1 a loose track, then the one that stays; past it, and beside it, copper that hangs on it."""
    lock, group, _ = _HELD[held]
    first = track("GND", (19, 20), (19, 23))
    kept = _named(track("GND", (19, 23), (19, 27)), "t1")
    kept = kept.replace(*lock) if lock[0] else kept
    beside, past = track("GND", (19, 23), (24, 23)), track("GND", (19, 27), (24, 27))
    groups = [render_group(BoardGroup(group, "g1", ("t1",)))] if group else []
    assert _kept(J5, first, kept, beside, past, *groups) == [
        ((19, 23), (19, 27)),
        ((19, 23), (24, 23)),
        ((19, 27), (24, 27)),
    ]
