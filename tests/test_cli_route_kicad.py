"""``kicad-skill route`` on boards KiCad's DRC checks; the router is the stand-in ``fake_krt_route.py``.

The stand-in lays one short track per routed net and joins nothing, so on the ring board every
route leaves unconnected items.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board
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
