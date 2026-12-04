"""``kicad-skill route`` on boards KiCad's DRC checks; the router is the stand-in ``fake_krt_route.py``.

The stand-in lays one short track per routed net and joins nothing, so on the ring board every
route leaves unconnected items.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import RING_NETS, needs_cli_and_footprints, ring_board
from cli_helpers import cli_json
from krt_fixtures import fake_build

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [*needs_cli_and_footprints, pytest.mark.os_posix]


@pytest.mark.parametrize("keep", [False, True])
def test_an_incomplete_route_is_written_only_with_keep_partial(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], keep: bool
) -> None:
    cache = tmp_path / "cache"
    fake_build(cache)
    board = ring_board(tmp_path / "p" / "ring.kicad_pcb")
    before = board.read_bytes()
    args = ["--set", f"krt.cache_dir={cache}", "route", "nets", str(board), "A", "--track-width", "0.5"]
    code, envelope = cli_json(capsys, *args, *(["--keep-partial"] if keep else []))
    assert (code, envelope["answer"]) == (1, "no")
    data = envelope["data"]
    assert data["drc"]["unconnected"] >= 4  # every net of the ring is open
    assert [c["net"] for c in data["changed_nets"]] == ["A"]
    if keep:
        assert data["write"]["verdict"] == "allow_with_backup"
        assert board.read_bytes() != before
        assert data["not_written"] == ""
    else:
        assert data["write"] is None
        assert board.read_bytes() == before
        assert data["not_written"].startswith(f"not written: {data['drc']['unconnected']} unconnected, ")
        assert "--keep-partial" in data["not_written"]


def test_a_power_net_matching_a_parts_net_is_undone_and_routed_with_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cache = tmp_path / "cache"
    fake_build(cache)
    gnd_ring = {pad: "GND" if net == "D" else net for pad, net in RING_NETS.items()}
    board = ring_board(tmp_path / "p" / "ring.kicad_pcb", nets=gnd_ring)
    prefix = ["--set", f"krt.cache_dir={cache}", "route"]
    _, undone = cli_json(capsys, *prefix, "undo", str(board), "R1", "--components", "--power-net", "GND=0.6")
    assert [run["args"] for run in undone["data"]["runs"]] == [
        ["--component", "R1", "--undo"],
        ["--component", "R1", "--nets", "GND", "--undo"],
    ]
    args = [*prefix, "component", str(board), "R1", "--power-net", "GND=0.6", "--power-net", "VCC*=0.8", "--force"]
    _, routed = cli_json(capsys, *args)
    assert [run["args"][:4] for run in routed["data"]["runs"]] == [
        ["--component", "R1", "--power-nets", "GND"],
        ["--component", "R1", "--nets", "GND"],
    ]
