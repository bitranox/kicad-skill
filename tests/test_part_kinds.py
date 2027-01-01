"""What a part is when parts are put into rows: kinds, polarity and who stands, on boards of a few parts."""

from __future__ import annotations

import re
from itertools import permutations
from typing import TYPE_CHECKING

import pytest
from cooled_board_fixtures import Q1, R1, cooled_board, cooled_tht_board, tht_board
from role_fixtures import board, pad, part, pts

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import heat_parts
from kicad_skill.domain.pcb.part_kinds import (
    PIN_HEADERS,
    PartKind,
    Polarity,
    Quarter,
    StandReason,
    last_pad,
    part_kind,
    polarity,
    quarter_towards,
    standing,
)
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.geometry import FootprintView

_TWO = (pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))
_FREE = part("R9", 40, 35, *_TWO)
_HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
_DSUB = "Connector_Dsub:DSUB-9_Pins_Vertical_P2.77x2.84mm_MountingHoles"


def _view(ref: str, fp_id: str = "Lib:X", *pads: str) -> FootprintView:
    return read_board(board(part(ref, 10, 10, *(pads or _TWO), fp_id=fp_id))).footprints[0]


def test_of_several_pads_of_one_number_the_last_is_taken() -> None:
    tabbed = _view("Q1", "Lib:X", pad("1", -1, 0, "A"), pad("2", 1, 0, "B"), pad("2", 1.5, 0.5, "B"))
    assert last_pad(tabbed, "2").centre == Point(11.5, 10.5)


# --- kinds ---------------------------------------------------------------------------------------


def test_a_kind_is_the_letters_the_footprints_name_and_bulk() -> None:
    small, bulk = _view("C1", "Capacitor_SMD:C_0805"), _view("C22", "Own:C_0805")
    assert part_kind(small, bulk={"C22"}) == PartKind("C", "C_0805", bulk=False)
    assert part_kind(bulk, bulk={"C22"}) == PartKind("C", "C_0805", bulk=True)
    assert part_kind(_view("R1", "Lib:C_0805"), bulk=()) == PartKind("R", "C_0805", bulk=False)


@pytest.mark.parametrize(
    ("ref", "fp_id"),
    [("J5", _HEADER), ("JP1", _HEADER.replace("1x02", "2x03")), ("JP2", "Lib:Custom"), ("X1", "Lib:Jumper_Harwin")],
)
def test_all_pin_headers_and_jumpers_are_one_kind(ref: str, fp_id: str) -> None:
    assert part_kind(_view(ref, fp_id), bulk=()) == PIN_HEADERS


@pytest.mark.parametrize(
    ("ref", "fp_id", "kind"),
    [
        ("JP1", "Jumper:SolderJumper-2_P1.3mm_Open", PartKind("JP", "SolderJumper-2_P1.3mm_Open", bulk=False)),
        ("U1", _HEADER, PartKind("U", "PinHeader_1x02_P2.54mm_Vertical", bulk=False)),
        ("J1", "Lib:JST_XH_1x02", PartKind("J", "JST_XH_1x02", bulk=False)),
    ],
    ids=["solder jumper", "module on a header", "JST"],
)
def test_other_connectors_and_modules_keep_their_own_kind(ref: str, fp_id: str, kind: PartKind) -> None:
    assert part_kind(_view(ref, fp_id), bulk=()) == kind


@pytest.mark.parametrize("ref", ["", "1", "H1"])
def test_a_hole_and_a_part_without_letters_are_of_no_kind(ref: str) -> None:
    assert part_kind(_view(ref), bulk=()) is None


# --- polarity ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("at", "quarter"),
    [((1, 0), Quarter.RIGHT), ((0, -1), Quarter.UP), ((-1, 0), Quarter.LEFT), ((0, 1), Quarter.DOWN)],
)
def test_a_polar_part_looks_where_its_pad_1_lies(at: tuple[float, float], quarter: Quarter) -> None:
    x, y = at
    led = _view("LED3", "Lib:LED", pad("2", -x, -y, "B"), pad("1", x, y, "A"))
    assert polarity(led) == Polarity("LED", quarter)


def test_pads_of_one_number_count_as_one_by_their_middle() -> None:
    pads = [pad("1", -1, -3, "A"), pad("1", -1, 3, "A"), pad("2", 1, 0, "B")]
    assert {polarity(_view("D1", "Lib:D", *order)) for order in permutations(pads)} == {Polarity("D", Quarter.LEFT)}


def test_polarity_comes_from_the_footprint_and_not_from_the_letter_alone() -> None:
    assert polarity(_view("C1", "Lib:CP_Radial_D6.3mm")) == Polarity("C", Quarter.LEFT)
    assert polarity(_view("C1", "Lib:C_0805")) is None


@pytest.mark.parametrize(
    "pads",
    [
        (*_TWO, pad("3", 0, 1, "C")),
        (pad("A", -1, 0, "A"), pad("K", 1, 0, "B")),
        (pad("1", 0, 0, "A"), pad("2", 0, 0, "B")),
    ],
    ids=["three pins", "no pad 1", "one on the other"],
)
def test_a_part_whose_pad_1_looks_nowhere_has_no_polarity(pads: tuple[str, ...]) -> None:
    assert polarity(_view("D1", "Lib:D", *pads)) is None


def test_a_quarter_is_the_nearer_axis() -> None:
    here = Point(5, 5)
    assert quarter_towards(here, Point(8, 3)) == Quarter.RIGHT
    assert quarter_towards(here, Point(6, 1)) == Quarter.UP
    assert quarter_towards(here, here) is None


# --- who stands ----------------------------------------------------------------------------------


def _stands(
    *parts: str, given: GivenRoles | None = None, hot: tuple[str, ...] = (), fixed: tuple[str, ...] = ()
) -> dict[str, StandReason]:
    geo = read_board(board(*parts, _FREE))
    return standing(geo, derive_roles(geo, given=given), hot, fixed)


def _locked(text: str) -> str:
    return text.replace('(layer "F.Cu") (at', '(layer "F.Cu") (locked yes) (at', 1)


def _turned(text: str, angle: float) -> str:
    return re.sub(r"\(at 20 20\)", f"(at 20 20 {angle})", text, count=1)


def _with_area(text: str, box: tuple[float, float, float, float], *, bars: str = "footprints") -> str:
    """The part with a keep-out of its own over ``box`` on the board."""
    rules = " ".join(
        f"({what} {'not_allowed' if what == bars else 'allowed'})"
        for what in ("tracks", "vias", "pads", "copperpour", "footprints")
    )
    return f'{text[:-1]} (zone (net 0) (net_name "") (layer "F.Cu") (keepout {rules}) (polygon {pts(box)})))'


_R1 = part("R1", 20, 20, *_TWO)
_FOUR = (*_TWO, pad("3", 0, 0.5, "C"), pad("4", 0, -0.5, "D"))


def test_a_part_with_no_reason_does_not_stand() -> None:
    assert _stands(_R1) == {}


@pytest.mark.parametrize(
    ("ref", "text", "reason"),
    [
        ("R1", _locked(_R1), StandReason.LOCKED),
        ("H1", part("H1", 20, 20), StandReason.HOLE),
        ("J1", part("J1", 20, 20, *_TWO, fp_id="TerminalBlock:TB_1x02"), StandReason.EDGE_CONNECTOR),
        ("J1", part("J1", 20, 20, *_TWO, fp_id=_DSUB), StandReason.EDGE_CONNECTOR),
        ("U1", part("U1", 20, 20, *_FOUR), StandReason.IC),
        ("NT1", part("NT1", 20, 20, *_TWO, fp_id="NetTie:NetTie-2_SMD_Pad0.5mm"), StandReason.NET_TIE),
        ("R1", _R1.replace('"F.', '"B.'), StandReason.BACK_SIDE),
        ("R1", _turned(_R1, 45), StandReason.ODD_ANGLE),
        ("R1", _turned(_R1, 89.5), StandReason.ODD_ANGLE),
        ("R1", _with_area(_R1, (17, 19, 21, 21)), StandReason.OWN_KEEPOUT),
        ("R1", _with_area(_R1, (17, 19, 21, 21), bars="pads"), StandReason.OWN_KEEPOUT),
    ],
    ids=[
        "locked", "hole", "terminal", "D-SUB with holes", "IC", "tie", "back", "45", "89.5", "area", "area for pads",
    ],
)  # fmt: skip
def test_a_part_stands_for_its_reason(ref: str, text: str, reason: StandReason) -> None:
    assert _stands(text) == {ref: reason}


def test_what_the_caller_and_the_roles_say_stands() -> None:
    assert _stands(_R1, fixed=("R1",)) == {"R1": StandReason.FIXED}
    assert _stands(_R1, hot=("R1",)) == {"R1": StandReason.HOT}
    assert _stands(_R1, given=GivenRoles(overhang=frozenset({"R1"}))) == {"R1": StandReason.OVER_EDGE}
    terminal = part("J1", 20, 20, *_TWO, fp_id="TerminalBlock:TB_1x02")
    assert _stands(terminal, given=GivenRoles(inboard_connectors=frozenset({"J1"}))) == {}


@pytest.mark.parametrize(
    "text",
    [
        part("U1", 20, 20, *_TWO, pad("3", 0, 0.5, "C"), pad("3", 0, -0.5, "C")),
        _turned(_R1, -90),
        _turned(_R1, 180),
        _with_area(_R1, (18, 19, 22, 21)),
        _with_area(_R1, (17, 19, 21, 21), bars="tracks"),
    ],
    ids=["three pins on four pads", "-90", "180", "area inside the courtyard", "area for tracks"],
)
def test_a_part_that_only_looks_like_it_moves(text: str) -> None:
    assert _stands(text) == {}


_CUTOUT = '\t(gr_rect (start 20 10) (end 30 30) (layer "Edge.Cuts"))'


def _r1_at(x: float, y: float, angle: float = 0) -> str:
    return part("R1", x, y, *_TWO).replace(f"(at {x} {y})", f"(at {x} {y} {angle})", 1)


@pytest.mark.parametrize(
    "items",
    [
        (_r1_at(1.9, 20),),
        (_r1_at(-10, 20),),
        (_r1_at(20, 1.9, 90),),
        (_r1_at(20, 38.1, -90),),
        (_r1_at(18.1, 20), _CUTOUT),
        (_r1_at(25, 20), _CUTOUT),
    ],
    ids=["a tenth out", "wholly outside", "out by its turn", "out at the bottom", "over a cut-out", "in a cut-out"],
)
def test_a_part_over_the_edge_stands_though_no_role_names_it(items: tuple[str, ...]) -> None:
    assert _stands(*items) == {"R1": StandReason.OVER_EDGE}
    assert _stands(*items, given=GivenRoles(overhang=frozenset({"R1"}))) == {"R1": StandReason.OVER_EDGE}
    assert _stands(_locked(items[0]), *items[1:]) == {"R1": StandReason.LOCKED}


@pytest.mark.parametrize(
    "items",
    [
        (_r1_at(2, 20),),
        (_r1_at(48, 39),),
        (_r1_at(20, 1.9),),
        (_r1_at(18, 20), _CUTOUT),
        (_r1_at(20, 2, 90),),
        (_r1_at(20, 38, -90),),
        (_r1_at(48, 20, 180),),
        (_r1_at(18, 20, 180), _CUTOUT),
    ],
    ids=["a side", "a corner", "not turned", "a cut-out", "turned", "turned back", "upside down", "a cut-out, turned"],
)
def test_a_part_that_only_touches_the_edge_moves(items: tuple[str, ...]) -> None:
    assert _stands(*items) == {}


def test_one_of_two_courtyards_over_the_edge_is_enough() -> None:
    piece = '(fp_rect (start -12 -1) (end -9 1) (layer "F.CrtYd"))'
    over, inside = (_r1_at(x, 20).replace("(attr smd)", f"(attr smd) {piece}", 1) for x in (11, 12))
    assert _stands(over) == {"R1": StandReason.OVER_EDGE}
    assert _stands(inside) == {}


def test_without_a_closed_outline_no_part_is_over_the_edge() -> None:
    """The board is refused for that itself; every part held for it would hide the reason."""
    geo = read_board(board(_R1).replace('"Edge.Cuts"', '"Dwgs.User"'))
    assert geo.outline is None
    assert standing(geo, derive_roles(geo), (), ()) == {}


def test_of_several_reasons_the_first_in_the_enum_is_told() -> None:
    ic = part("U1", 20, 20, *_FOUR)
    assert _stands(_locked(ic), hot=("U1",), fixed=("U1",)) == {"U1": StandReason.LOCKED}
    assert _stands(ic, hot=("U1",), fixed=("U1",)) == {"U1": StandReason.FIXED}
    assert _stands(ic, hot=("U1",)) == {"U1": StandReason.HOT}


def test_the_order_in_the_file_changes_nothing() -> None:
    twins = [_locked(_R1), _turned(_R1, 45), part("H2", 5, 5), part("H1", 9, 9)]
    answers = [list(_stands(*order).items()) for order in permutations(twins)]
    want = [("H1", StandReason.HOLE), ("H2", StandReason.HOLE), ("R1", StandReason.LOCKED)]
    assert answers == [want] * len(answers)


def test_a_fixed_part_the_board_lacks_is_refused() -> None:
    with pytest.raises(ValueError, match="fixed names parts the board does not have: R7"):
        _stands(_R1, fixed=("R7", "R1"))


def _who_stands(text: str) -> dict[str, StandReason]:
    geo = read_board(text)
    roles = derive_roles(geo)
    return standing(geo, roles, heat_parts(text, geo, roles.heat_sources), ())


def test_an_smd_part_no_roles_name_is_hot_where_its_cooling_copper_lies() -> None:
    assert _who_stands(cooled_board()) == {"Q1": StandReason.HOT}
    assert _who_stands(board(Q1, R1)) == {}


def test_the_heat_part_of_the_tht_board_is_hot_without_roles() -> None:
    """The frozen board holds no cooling copper, so the test lays it, as ``route all`` does."""
    bare = _who_stands(tht_board())
    cooled = _who_stands(cooled_tht_board())
    assert "U1" not in bare
    assert cooled == dict(sorted({**bare, "U1": StandReason.HOT}.items()))
    told = {reason: sorted(ref for ref, why in bare.items() if why is reason) for reason in set(bare.values())}
    assert told == {
        StandReason.HOLE: ["H1", "H2", "H3", "H4"],
        StandReason.EDGE_CONNECTOR: ["J1", "J2", "J3", "J4"],
        StandReason.OVER_EDGE: ["RV1"],
        StandReason.IC: ["U2", "U3"],
        StandReason.NET_TIE: ["NT1"],
    }
