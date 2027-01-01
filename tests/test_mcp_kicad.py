"""Every MCP tool over a real stdio session against real boards; ERC and DRC equal direct kicad-cli runs.

The small board (stock footprints) carries the DRC, zone refill and fab tools; a copy of the real
THT board, with its schematic hierarchy, carries the schematic, BOM, JLC and jobset tools. Both
live in tmp_path, outside git, so every design-file write leaves a ``.bak``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from board_fixtures import (
    HAVE_REAL_BOARD,
    HAVE_STOCK_AXIAL,
    REAL_BOARD_SKIP_REASON,
    REAL_BOARD_STEM,
    Placed,
    copy_real_board,
    ring_board,
    write_board,
)
from cli_helpers import kicad_report, violation_keys, violation_kinds
from kicad_fixtures import HAVE_KICAD_CLI, kicad_cli
from mcp_helpers import ToolCall, ToolReply, mcp_session
from proposal_fixtures import four_board, proposal_beside
from redraw_fixtures import StandIn, written
from role_fixtures import netlist_file
from test_pcb_ground_lattice import drawn, pad
from test_pcb_ground_lattice_kicad import board_file
from test_placement_review_kicad import claude_on_path
from test_redraw_tracks import JOINT, A
from test_route_operation import routed_board_file
from test_schematic_apply import proposal_at
from test_schematic_judge import STAND_IN
from test_schematic_review_kicad import reviewed_design

from kicad_skill.adapters.mcp_server import READ_TOOLS, WRITE_TOOLS
from kicad_skill.adapters.operations.schematic_review import GENERATOR_FILE
from kicad_skill.domain.pcb.geometry import read_board

pytestmark = [
    pytest.mark.kicad,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
    pytest.mark.skipif(
        not (HAVE_KICAD_CLI and HAVE_STOCK_AXIAL),
        reason="kicad-cli or the stock footprint libraries missing",
    ),
    pytest.mark.skipif(not HAVE_REAL_BOARD, reason=REAL_BOARD_SKIP_REASON),
]


def _jobset(folder: Path) -> Path:
    job = {"id": "11111111-1111-1111-1111-111111111111", "type": "pcb_export_pos", "settings": {"format": "csv"}}
    output = {"id": "22222222-2222-2222-2222-222222222222", "type": "folder", "settings": {"output_path": "out"}}
    path = folder / "pos.kicad_jobset"
    path.write_text(json.dumps({"jobs": [job], "outputs": [output], "meta": {"version": 1}}), encoding="utf-8")
    return path


def _route_calls(board: Path, ring: Path, labels: Path, redrawn: Path) -> list[ToolCall]:
    """Route, move, rename and place calls; two route the ring board, where the stand-in router leaves nets open.

    The labels are placed on a copy of the ring board of their own: a write to the ring would replace the
    ``.bak`` the last route call is judged by.
    """
    roles = board.parent / "roles.toml"
    roles.write_text('[blocks]\nR1 = "only"\n', encoding="utf-8")
    request = {"scope": "nets", "names": ["A"], "reroute": True, "rules": {"track_width": 0.5}}
    return [
        ToolCall("route_setup", {}),
        ToolCall("footprint_move", {"board": str(board), "move": {"reference": "R1", "rotate": 90}}),
        ToolCall("route", {"board": str(board), "request": request}),
        ToolCall("route_undo", {"board": str(board), "scope": "nets", "names": ["B"]}),
        ToolCall("net_rename", {"board": str(board), "old": "A", "new": "~{A}"}),
        ToolCall("board_place_auto", {"board": str(board), "place": {"roles": str(roles), "seeds": "0", "jobs": 1}}),
        ToolCall(
            "board_apply_moves", {"board": str(board), "moves": {"moves": [{"reference": "R1", "shift": [500, 0]}]}}
        ),
        ToolCall("board_draw_routes", {"board": str(ring), "routes": {"routes": [_STUB]}}),
        ToolCall("board_round_bends", {"board": str(ring)}),
        ToolCall("board_finish_tracks", {"board": str(ring), "max_width": ["A=1"]}),
        _vias_call(labels.parent.parent / "poured"),
        ToolCall("board_redraw_tracks", {"board": str(redrawn), "request": {"nets": ["A"], "via_price": 25}}),
        ToolCall("board_align_parts", {"board": str(labels), "request": {"fixed": ["R1", "R2", "R3"], "seeds": 1}}),
        ToolCall("board_place_texts", {"board": str(labels), "texts": _TEXTS}),
        ToolCall("board_place_labels", {"board": str(labels), "refs": ["R2"]}),
        ToolCall("board_steer_routes", {"board": str(ring), "steer": _STEER}),
        _blocks_call(labels.parent.parent / "blocks"),
        ToolCall("route", {"board": str(ring), "request": request}),
        ToolCall("route", {"board": str(ring), "request": request, "keep_partial": True}),
    ]


def _vias_call(folder: Path) -> ToolCall:
    """ground-vias on a board of its own with one ground poured on both sides."""
    folder.mkdir()
    board = board_file(folder, drawn(pad(5, 20, 1.5, 1.5, net="GND", more="thru_hole circle")))
    return ToolCall("board_ground_vias", {"board": str(board), "request": {"spacing": 6.0}})


def _blocks_call(folder: Path) -> ToolCall:
    """route-blocks over a ring board of its own whose four parts are one block, named by a roles file."""
    ring = ring_board(folder / "ring.kicad_pcb")
    roles = folder / "roles.toml"
    roles.write_text("[blocks]\n" + "".join(f'R{n} = "ring"\n' for n in range(1, 5)), encoding="utf-8")
    return ToolCall("board_route_blocks", {"board": str(ring), "request": {"roles": str(roles), "blocks": ["ring"]}})


#: A stub on the ring board's net A that reaches nothing: KiCad judges it no better, so it is not written and the
#: ring is routed afterwards as it was.
_STUB = {"net": "A", "width": 0.25, "legs": [{"layer": "F.Cu", "points": [[1, 1], [2, 1]]}]}

#: One text beside a part of the ring board.
_TEXTS = {"parts": [{"ref": "R1", "text": "IN", "side": "any"}]}

#: One steered pass over net A with a keep-out in a corner: the stand-in router adds a segment that joins nothing,
#: away from the keep-out, so the result is judged no better and the ring board stays as it was.
_STEER = {"passes": [{"nets": ["A"], "width": 0.3}], "keepouts": [{"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.5}]}


def _calls(small: Path, real: Path, tmp_path: Path) -> list[ToolCall]:
    sch = str(real.with_suffix(".kicad_sch"))
    return [
        ToolCall("version", {}),
        ToolCall("erc", {"schematic": sch}),
        ToolCall("drc", {"board": str(small), "schematic_parity": False}),
        ToolCall("drc", {"board": str(real)}),
        ToolCall("netlist_same", {"first": sch, "second": str(real)}),
        ToolCall("schematic_check", {"schematic": sch}),
        ToolCall("netlist_export", {"schematic": sch, "output": str(tmp_path / "exported.net")}),
        ToolCall("bom", {"source": sch}),
        ToolCall("fab_export", {"board": str(small), "render": "none"}),
        ToolCall("jlc", {"board": str(real)}),
        ToolCall("jobset_run", {"project": str(real.with_suffix(".kicad_pro")), "jobset": str(_jobset(real.parent))}),
        ToolCall("drc_refill", {"board": str(small), "schematic_parity": False}),
        ToolCall("board_pour_check", {"board": str(real)}),
        ToolCall("board_problems", {"board": str(real)}),
        ToolCall("board_area", {"board": str(real), "x": 40, "y": 20, "radius": 10, "files": _one_block(real)}),
        ToolCall("board_area_render", {"board": str(real), "x": 40, "y": 20, "output": str(tmp_path / "area.png")}),
        ToolCall("board_nearest_fit", {"board": str(small), "reference": "R2", "x": 30, "y": 30}),
        ToolCall("board_review_placement", {"board": str(small)}),
        ToolCall("board_apply_review", {"proposal": str(proposal_beside(four_board(tmp_path / "apply")).folder)}),
        _schematic_review_call(tmp_path / "schematic"),
        ToolCall("schematic_apply_review", {"proposal": str(proposal_at(tmp_path / "sch-apply").folder)}),
    ]


def _schematic_review_call(folder: Path) -> ToolCall:
    """A schematic review of the stand-in generator's design, named by its generator file; the stand-in claude on
    PATH judges nothing."""
    root = reviewed_design(folder).root
    generator = {"argv": [sys.executable, str(STAND_IN), str(root)]}
    (root.parent / GENERATOR_FILE).write_text(json.dumps(generator), encoding="utf-8")
    return ToolCall("schematic_review", {"root": str(root)})


def _one_block(board: Path) -> dict[str, str]:
    """The files argument of a board read tool: a netlist putting every part of ``board`` in the block ``probe``."""
    references = [part.reference for part in read_board(board.read_text(encoding="utf-8")).footprints]
    net = netlist_file(board.parent / "probe.net", dict.fromkeys(references, "probe"))
    return {"netlist": str(net)}


def _assert_placer_stopped(placed: dict[str, Any]) -> None:
    """The stand-in KRT build has the router only, so the first placer step fails and nothing is written."""
    assert (placed["answer"], placed["data"]["seeds"], placed["data"]["write"]) == ("no", [], None)
    assert placed["data"]["steps"][-1]["returncode"] != 0


def _assert_route_calls(by_call: dict[str, ToolReply], cache: Path) -> None:
    """The routing, move, rename, place and apply-moves calls each did what their arguments ask."""
    assert by_call["route_setup"].envelope["data"]["root"].startswith(str(cache))
    assert by_call["footprint_move"].envelope["data"]["after"]["angle"] == 90
    rerouted = by_call["route"].envelope["data"]
    assert [(c["net"], c["widths_after"]) for c in rerouted["changed_nets"]] == [("A", [0.5])]
    assert [c["net"] for c in by_call["route_undo"].envelope["data"]["changed_nets"]] == ["B"]
    _assert_placer_stopped(by_call["board_place_auto"].envelope)
    renamed = by_call["net_rename"].envelope
    assert (renamed["answer"], renamed["data"]["new"]) == ("yes", "~{A}")
    assert renamed["data"]["count"] >= 1
    moved = by_call["board_apply_moves"].envelope
    assert (moved["answer"], moved["data"]["misfits"], moved["data"]["after"]) == ("no", ["R1"], None)
    drawn = by_call["board_draw_routes"].envelope
    assert (drawn["answer"], drawn["data"]["kept"], drawn["data"]["items"]) == ("no", False, 1)
    bends = by_call["board_round_bends"].envelope
    assert (bends["answer"], bends["data"]["arcs"], bends["data"]["left"]) == ("yes", 0, [])
    finished = by_call["board_finish_tracks"].envelope
    assert (finished["answer"], finished["data"]["nets"], finished["data"]["write"]) == ("yes", [], None)
    redrawn = by_call["board_redraw_tracks"].envelope
    assert (redrawn["answer"], redrawn["data"]["nets"], redrawn["data"]["drawings"]) == ("yes", ["A"], 1)
    aligned = by_call["board_align_parts"].envelope  # one part alone makes no row, so nothing is searched
    assert (aligned["answer"], aligned["data"]["seeds"], aligned["data"]["write"]) == ("no", [], None)
    assert "only R4 can move" in aligned["data"]["not_written"]
    vias = by_call["board_ground_vias"].envelope
    assert (vias["answer"], {one["net"] for one in vias["data"]["placed"]}) == ("yes", {"GND"})
    texts = by_call["board_place_texts"].envelope
    assert (texts["answer"], [t["text"] for t in texts["data"]["texts"]]) == ("yes", ["IN"])
    labels = by_call["board_place_labels"].envelope
    assert (labels["answer"], labels["data"]["total"], labels["data"]["unchanged"]) == ("yes", 1, [])
    steered = by_call["board_steer_routes"].envelope
    assert (steered["answer"], steered["data"]["kept"], steered["data"]["entered"]) == ("no", False, [])
    (run,) = steered["data"]["runs"]
    layer = steered["data"]["keepout_layer"]
    assert run["args"][run["args"].index("--keepout-layer") + 1] == layer
    assert run["args"][run["args"].index("--track-width") + 1] == "0.3"
    # the stand-in writes tracks without a UUID, which no group can hold: the block's fault, not the tool's error
    routed = by_call["board_route_blocks"].envelope
    assert (routed["answer"], routed["data"]["write"]) == ("no", None)
    (block,) = routed["data"]["blocks"]
    assert (block["name"], block["nets"]) == ("ring", ["A", "B", "C", "D"])
    assert [(fault["kind"], "no UUID" in fault["message"]) for fault in block["faults"]] == [("router_failed", True)]


def _assert_reviews(by_call: dict[str, ToolReply], small: Path, tmp_path: Path) -> None:
    """Both reviews ran up to their agent, the stand-in claude on PATH, which judged nothing; the schematic review
    ran the generator with the approved list first; both apply tools write their proposal."""
    reviewed = by_call["board_review_placement"].envelope
    assert (reviewed["answer"], reviewed["data"]["judged"], reviewed["data"]["proposal"]) == ("no", 0, None)
    assert not any(path.name.startswith("p.review-") for path in small.parent.iterdir())
    schematic = by_call["schematic_review"].envelope
    assert (schematic["answer"], schematic["data"]["judged"], schematic["data"]["proposal"]) == ("no", 0, None)
    assert schematic["data"]["before"]["lint_errors"] == 3, "the generator ran with the approved list"
    applied = by_call["board_apply_review"].envelope
    assert (applied["answer"], applied["data"]["step"], applied["data"]["write"]["verdict"]) == (
        "yes",
        "written",
        "allow_with_backup",
    )
    apply_folder = Path(applied["data"]["proposal"])
    assert (tmp_path / "apply" / "p.kicad_pcb").read_bytes() == (apply_folder / "p.kicad_pcb").read_bytes()
    schematic_applied = by_call["schematic_apply_review"].envelope
    assert (schematic_applied["answer"], schematic_applied["data"]["step"]) == ("yes", "written")


def _assert_repair_reads(by_call: dict[str, ToolReply], tmp_path: Path) -> None:
    """The tools an LLM reads before it repairs a board: the area, its picture, the nearest fit, the problems."""
    area = by_call["board_area"].envelope
    assert area["answer"] == "yes" and area["data"]["parts"]
    assert {part["block"] for part in area["data"]["parts"]} == {"probe"}, "the netlist given puts every part there"
    drawn_area = by_call["board_area_render"].envelope["data"]
    assert drawn_area["render"] == str(tmp_path / "area.png")
    assert (tmp_path / "area.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    fit = by_call["board_nearest_fit"].envelope
    assert (fit["answer"], fit["data"]["move"]["reference"]) == ("yes", "R2")
    problems = by_call["board_problems"].envelope["data"]
    assert problems["errors"] == sum(p["severity"] == "error" for p in problems["problems"])


def _sheet_violations(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [v for sheet in report["sheets"] for v in sheet["violations"]]


def test_every_tool_answers_over_stdio_and_checks_equal_kicad_cli(tmp_path: Path) -> None:
    (tmp_path / "small").mkdir()
    small = write_board(tmp_path / "small" / "p.kicad_pcb", [Placed("R1", 10, 10), Placed("R2", 10, 11)])
    real = copy_real_board(tmp_path / "real")
    direct_erc = kicad_report(tmp_path, "sch", "erc", str(real.with_suffix(".kicad_sch")))
    direct_small = kicad_report(tmp_path, "pcb", "drc", str(small))
    direct_real = kicad_report(tmp_path, "pcb", "drc", "--schematic-parity", str(real))
    routed = routed_board_file(tmp_path / "routed", with_parts=True)
    (tmp_path / "redrawn").mkdir()
    redrawn = written(tmp_path / "redrawn", JOINT, *A)
    cache = Path(StandIn(tmp_path, redrawn).settings.cache_dir)
    ring = ring_board(tmp_path / "ring" / "ring.kicad_pcb")
    ring_before = ring.read_bytes()
    labels = ring_board(tmp_path / "labels" / "ring.kicad_pcb")
    calls = _calls(small, real, tmp_path) + _route_calls(routed, ring, labels, redrawn)
    env = {"KICAD_SKILL___KRT__CACHE_DIR": str(cache), "PATH": claude_on_path(tmp_path / "bin")}
    _, replies = mcp_session(calls, errlog=tmp_path / "server.err", extra_env=env)
    by_call: dict[str, ToolReply] = {}
    for call, reply in zip(calls, replies, strict=True):
        assert not reply.is_error, (call, reply.text)
        assert reply.envelope["ok"] is True
        by_call.setdefault(call.name, reply)
    assert {call.name for call in calls} == set(READ_TOOLS) | set(WRITE_TOOLS)

    assert by_call["version"].envelope["data"]["version"] == kicad_cli("version").stdout.strip()
    erc = by_call["erc"].envelope["data"]["report"]
    assert violation_keys(_sheet_violations(erc)) == violation_keys(_sheet_violations(direct_erc))
    small_drc = by_call["drc"].envelope["data"]["report"]
    assert violation_kinds(small_drc["violations"]) == violation_kinds(direct_small["violations"])
    real_drc = replies[3].envelope["data"]["report"]
    for key in ("violations", "unconnected_items", "schematic_parity"):
        assert violation_keys(real_drc[key]) == violation_keys(direct_real[key]), key

    assert by_call["netlist_same"].envelope["answer"] == "yes"
    assert by_call["schematic_check"].envelope["data"]["board"]["same"] is True
    assert (tmp_path / "exported.net").is_file()
    assert (real.parent / "fab" / f"{REAL_BOARD_STEM}_bom.csv").is_file()
    assert (small.parent / "fab" / "p_gerbers.zip").is_file()
    assert (real.parent / "fab" / f"{REAL_BOARD_STEM}_CPL_JLC.csv").is_file()
    assert by_call["jobset_run"].envelope["answer"] == "yes"
    _assert_repair_reads(by_call, tmp_path)
    _assert_reviews(by_call, small, tmp_path)
    refill = by_call["drc_refill"].envelope["data"]["refill"]
    assert refill["verdict"] == "allow_with_backup"
    assert (small.parent / "p.kicad_pcb.bak").is_file()

    _assert_route_calls(by_call, cache)

    held, kept = (reply.envelope for reply in replies[-2:])
    assert (held["answer"], held["data"]["write"], kept["answer"]) == ("no", None, "no")
    assert held["data"]["not_written"].startswith(f"not written: {held['data']['drc']['unconnected']} unconnected, ")
    assert kept["data"]["write"]["verdict"] == "allow_with_backup"
    assert (ring.parent / "ring.kicad_pcb.bak").read_bytes() == ring_before
