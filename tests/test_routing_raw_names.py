"""Net names on the router's command line: KiCad shows ``PB0/MOSI`` where the board file, and the router, hold
``PB0{slash}MOSI``."""

from __future__ import annotations

from fnmatch import fnmatchcase

import pytest

from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.stitch import stitch_items
from kicad_skill.domain.pcb.zones import ZoneShape, zone_item
from kicad_skill.domain.routing.raw_names import with_raw_names, with_raw_nets

pytestmark = pytest.mark.os_agnostic


def _board(*names: str) -> str:
    return "(kicad_pcb " + " ".join(f'(segment (width 0.2) (net "{name}"))' for name in names) + ")"


def _picked(pattern: str, *names: str) -> list[str]:
    """Those of ``names`` the router routes for ``--nets pattern``: a pattern without a ``/`` is held against the last
    part of a name's sheet path too."""
    return [
        name
        for name in names
        if fnmatchcase(name, pattern) or ("/" not in pattern and fnmatchcase(name.rsplit("/", 1)[-1], pattern))
    ]


@pytest.mark.parametrize("flag", ["--nets", "--power-nets", "--rip-existing-nets"])
def test_a_shown_name_is_handed_over_as_the_board_file_holds_it(flag: str) -> None:
    args = (flag, "A", "/PB0/MOSI", "--undo")
    assert with_raw_names(args, _board("A", "/PB0{slash}MOSI")) == (flag, "A", "/PB0{slash}MOSI", "--undo")


def test_a_name_with_a_real_slash_stays_as_it_is_and_picks_no_escaped_namesake() -> None:
    args = ("--nets", "/PB0/MOSI", "MOSI")
    assert with_raw_names(args, _board("/PB0/MOSI", "/S{slash}MOSI", "MOSI")) == args


def test_two_nets_shown_alike_are_both_handed_over() -> None:
    given = with_raw_names(("--nets", "/a/b"), _board("/a/b", "/a{slash}b"))
    assert given == ("--nets", "/a/b", "/a{slash}b")


def test_a_global_name_does_not_pick_the_same_name_on_a_sheet() -> None:
    names = ("PB0{slash}MOSI", "/S/PB0{slash}MOSI")
    (_, pattern) = with_raw_names(("--nets", "PB0/MOSI"), _board(*names))
    assert _picked(pattern, *names) == ["PB0{slash}MOSI"]


@pytest.mark.parametrize(
    "raw", ["/D[0]{slash}X", "/D3{slash}X*", "-5V{slash}A", "!CS[0]{slash}A", 'Net\\\\1{slash}\\"A']
)
def test_a_character_the_router_reads_as_a_pattern_stands_for_itself(raw: str) -> None:
    held = raw.replace("\\\\", "\\").replace('\\"', '"')
    shown = held.replace("{slash}", "/")
    given = f"[-]{shown[1:]}" if shown.startswith("-") else shown
    (_, pattern) = with_raw_names(("--nets", given), _board(raw, "/D0{slash}X", "/D3{slash}XY", "B"))
    assert not pattern.startswith(("-", "!"))
    assert _picked(pattern, held, "/D0{slash}X", "/D3{slash}XY", "B") == [held]


def test_a_width_goes_with_every_name_its_pattern_stands_for() -> None:
    args = ("--power-nets", "/P/*", "VIN", "--power-nets-widths", "0.8", "0.6", "--escalation", "off")
    board = _board("/P/A", "/P{slash}B", "/P{slash}C", "VIN")
    assert with_raw_names(args, board) == (
        *("--power-nets", "/P/*", "/P{slash}B", "/P{slash}C", "VIN"),
        *("--power-nets-widths", "0.8", "0.8", "0.8", "0.6", "--escalation", "off"),
    )


def test_a_pattern_that_reads_the_file_already_and_one_that_names_nothing_stay() -> None:
    args = ("--nets", "/PB*", "/PB0{slash}MOSI", "NOPE/X", "--track-width", "0.5")
    assert with_raw_names(args, _board("/PB0{slash}MOSI", "~{RESET}")) == args


def test_a_net_of_a_kicad_9_table_and_an_overbar_are_read_too() -> None:
    board = '(kicad_pcb (net 3 "~{CS}{slash}A") (segment (net 3)))'
    (_, pattern) = with_raw_names(("--nets", "~{CS}/A"), board)
    assert _picked(pattern, "~{CS}{slash}A") == ["~{CS}{slash}A"]


def test_a_new_item_gets_the_net_name_the_board_holds_and_keeps_its_own_name() -> None:
    via = '(via (at 1 1) (net "/S/PWR/GND"))'
    zone = '(zone (net "/S/PWR/GND") (net_name "/S/PWR/GND") (name "pour /S/PWR/GND"))'
    held = "/S/PWR{slash}GND"
    assert with_raw_nets([via, zone], _board("A", held)) == [
        f'(via (at 1 1) (net "{held}"))',
        f'(zone (net "{held}") (net_name "{held}") (name "pour /S/PWR/GND"))',
    ]


@pytest.mark.parametrize("names", [("/a/b", "A"), ("/a/b", "/a{slash}b"), ("/x{slash}y",)])
def test_a_new_item_on_a_net_the_board_holds_as_shown_or_not_at_all_stays_as_it_is(names: tuple[str, ...]) -> None:
    items = ['\t(via (net "/a/b"))\n', '\t(zone (layers "F.Cu") (keepout (tracks not_allowed)))\n']
    assert with_raw_nets(items, _board(*names)) == items


def test_a_quote_in_a_net_name_is_written_as_kicad_writes_it() -> None:
    raw = r"Net\\1{slash}\"A"
    shown = 'Net\\1/"A'
    (stitch,) = with_raw_nets(stitch_items([Point(1, 1)], shown), _board(raw))
    (pour,) = with_raw_nets([zone_item(shown, "F.Cu", ZoneShape(Box(0, 0, 9, 9).polygon()), name="pour")], _board(raw))
    assert f'(net "{raw}")' in stitch
    assert f'(net "{raw}") (net_name "{raw}")' in pour


def test_a_keep_away_rule_names_its_nets_as_the_board_file_holds_them() -> None:
    board = _board("/PB0{slash}MOSI", "A", "B", "/CS{slash}A 1", "-5V{slash}X")
    rules = ("/PB0/MOSI,A:B:0.5", "/CS/A?1:[-]5V/X:1.0")
    args = ("--nets", "B", "--keep-away", *rules, "--max-ripup", "0")
    given = with_raw_names(args, board)
    assert given == (
        *("--nets", "B", "--keep-away", "/PB0{slash}MOSI,A:B:0.5", "/CS{slash}A?1:[-]5V{slash}[X/]:1.0"),
        *("--max-ripup", "0"),
    )
