"""The MCP server as a client sees it: a real ``kicad-skill mcp`` subprocess over stdio, without KiCad.

Refusals happen before kicad-cli starts and the BOM is written from a netlist file, so the
guard's behaviour over MCP is checked on any machine; tests/test_mcp_kicad.py drives every tool
against real boards.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident, segment, two_blocks
from mcp_helpers import ToolCall, mcp_session
from role_fixtures import board as role_board
from role_fixtures import part
from test_placement_review_kicad import claude_on_path

from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.krt.router import ROUTE_TIMEOUT
from kicad_skill.adapters.mcp_server import READ_TOOLS, WRITE_TOOLS
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
from kicad_skill.adapters.operations.proposal import MAX_CHANGE_CALLS
from kicad_skill.adapters.operations.schematic_review import GENERATOR_FILE, MAX_GENERATOR_FILE_BYTES

if TYPE_CHECKING:
    from pathlib import Path

LOCK = '{"hostname":"lab","username":"ann"}'
NET = """(export (version "E")
  (components (comp (ref "R1") (value "10k") (footprint "R:R")) (comp (ref "R2") (value "10k") (footprint "R:R")))
  (nets (net (code "1") (name "A") (node (ref "R1") (pin "1")) (node (ref "R2") (pin "1")))))
"""


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    done = run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo)
    assert done.returncode == 0, done.stderr


def test_the_server_lists_exactly_the_read_and_write_tools_with_their_hints(tmp_path: Path) -> None:
    tools, _ = mcp_session([], errlog=tmp_path / "server.err")
    hints = {tool.name: tool.annotations.read_only_hint if tool.annotations else None for tool in tools}
    assert hints == {**dict.fromkeys(READ_TOOLS, True), **dict.fromkeys(WRITE_TOOLS, False)}


def test_the_llm_tools_state_their_bounds_from_the_constants_and_name_the_configured_cap(tmp_path: Path) -> None:
    tools, _ = mcp_session([], errlog=tmp_path / "server.err")
    text = {tool.name: " ".join((tool.description or "").split()) for tool in tools}
    review = text["board_review_placement"]
    assert f"stops at its timeout ({AGENT_TIMEOUT:.0f} s)" in review
    assert f"up to {MAX_CHANGE_CALLS} kept calls, each router run up to {ROUTE_TIMEOUT:.0f} s" in review
    for name in ("board_review_placement", "board_place_auto"):
        assert "default: [llm] max_usd in the configuration" in text[name]
        assert ", 10)" not in text[name]


def test_apply_review_names_the_netlist_and_place_only_its_refusal_as_the_cli_does(tmp_path: Path) -> None:
    tools, _ = mcp_session([], errlog=tmp_path / "server.err")
    text = {tool.name: " ".join((tool.description or "").split()) for tool in tools}
    assert "the roles file or the netlist changed since the review" in text["board_apply_review"]
    assert "llm_max_usd set away from their defaults" in text["board_place_auto"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_writes_over_mcp_go_through_the_guard(tmp_path: Path) -> None:
    source = tmp_path / "a.net"
    source.write_text(NET, encoding="utf-8")
    locked = tmp_path / "locked.kicad_sch"
    locked.write_text("(kicad_sch)\n", encoding="utf-8")
    (tmp_path / "~locked.kicad_sch.lck").write_text(LOCK, encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    dirty = repo / "x.kicad_sch"
    dirty.write_text("(kicad_sch)\n", encoding="utf-8")
    _git(repo, "add", "--", "x.kicad_sch")
    _git(repo, "commit", "-q", "-m", "init")
    dirty.write_text("(kicad_sch edited)\n", encoding="utf-8")
    loose = tmp_path / "loose.kicad_sch"
    loose.write_text("(kicad_sch old)\n", encoding="utf-8")
    calls = [
        ToolCall("bom", {"source": str(source), "output": str(locked), "force": True}),
        ToolCall("bom", {"source": str(source), "output": str(dirty)}),
        ToolCall("bom", {"source": str(source), "output": str(dirty), "force": True}),
        ToolCall("bom", {"source": str(source), "output": str(loose)}),
    ]
    _, (on_lock, on_dirty, forced, outside) = mcp_session(calls, errlog=tmp_path / "server.err")
    assert on_lock.envelope["answer"] == "no"
    assert on_lock.envelope["data"]["write"]["verdict"] == "refuse_locked"
    assert locked.read_text(encoding="utf-8") == "(kicad_sch)\n"
    assert on_dirty.envelope["data"]["write"]["verdict"] == "refuse_dirty"
    assert forced.envelope["answer"] == "yes"
    assert (repo / "x.kicad_sch.bak").read_text(encoding="utf-8") == "(kicad_sch edited)\n"
    assert outside.envelope["data"]["write"]["verdict"] == "allow_with_backup"
    assert (tmp_path / "loose.kicad_sch.bak").read_text(encoding="utf-8") == "(kicad_sch old)\n"
    assert not any(reply.is_error for reply in (on_lock, on_dirty, forced, outside))


def test_a_path_that_is_not_the_expected_kicad_file_is_a_typed_tool_error(tmp_path: Path) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("not KiCad", encoding="utf-8")
    calls = [
        ToolCall("erc", {"schematic": str(notes)}),
        ToolCall("drc_refill", {"board": str(tmp_path / "missing.kicad_pcb"), "force": True}),
        ToolCall("netlist_same", {"first": str(notes), "second": str(notes)}),
    ]
    _, replies = mcp_session(calls, errlog=tmp_path / "server.err")
    assert [reply.is_error for reply in replies] == [True, True, True]
    # The SDK puts "Error executing tool <name>: " in front of the tool's own message.
    assert all(re.match(r"Error executing tool \w+: InputError: ", reply.text) for reply in replies), replies


def test_a_missing_kicad_cli_is_a_typed_tool_error(tmp_path: Path) -> None:
    calls = [ToolCall("version", {})]
    _, (reply,) = mcp_session(calls, errlog=tmp_path / "server.err", extra_env={"KICAD_CLI": str(tmp_path / "none")})
    assert reply.is_error
    assert reply.text.startswith("Error executing tool version: KicadCliError: ")


def test_routing_and_move_tools_are_refused_on_a_board_open_in_kicad(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb\n\t(version 20260206)\n)\n", encoding="utf-8")
    (tmp_path / "~b.kicad_pcb.lck").write_text(LOCK, encoding="utf-8")
    cache = tmp_path / "krt-cache"
    calls = [
        ToolCall("route_undo", {"board": str(board), "scope": "components", "names": ["U1"], "force": True}),
        ToolCall("route", {"board": str(board), "request": {"scope": "all"}, "force": True}),
        ToolCall("footprint_move", {"board": str(board), "move": {"reference": "U1", "rotate": 90}, "force": True}),
        ToolCall("net_rename", {"board": str(board), "old": "RESET", "new": "NRST", "force": True}),
        ToolCall("board_place_auto", {"board": str(board), "place": {}, "force": True}),
    ]
    _, replies = mcp_session(
        calls, errlog=tmp_path / "server.err", extra_env={"KICAD_SKILL___KRT__CACHE_DIR": str(cache)}
    )
    for reply in replies:
        assert not reply.is_error, reply.text
        assert (reply.envelope["answer"], reply.envelope["data"]["write"]["verdict"]) == ("no", "refuse_locked")
    assert not cache.exists()


def test_apply_moves_takes_a_block_entry_and_names_the_boards_blocks_when_it_names_none_of_them(
    tmp_path: Path,
) -> None:
    """The block name goes through the board's roles (here its sheet names) before anything is routed."""
    board = tmp_path / "b.kicad_pcb"
    board.write_text(role_board(part("U1", 20, 10, sheet="mcu"), part("R1", 30, 10, sheet="out")), encoding="utf-8")
    before = board.read_bytes()
    moves = {"moves": [{"block": "power", "rotate": 90}, {"parts": ["U1", "R1"], "shift": [1, 0]}]}
    call = ToolCall("board_apply_moves", {"board": str(board), "moves": moves})
    _, replies = mcp_session([call], errlog=tmp_path / "server.err")
    assert replies[0].is_error
    assert "InputError" in replies[0].text
    assert "the board has no block 'power'; its blocks are mcu, out" in replies[0].text
    assert board.read_bytes() == before


def test_a_bad_route_request_is_a_typed_tool_error(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)\n", encoding="utf-8")
    request: dict[str, object] = {"scope": "nets", "names": [], "rules": {"track_width": 0}}
    _, replies = mcp_session([ToolCall("route", {"board": str(board), "request": request})], errlog=tmp_path / "e")
    assert replies[0].is_error
    assert "RouteRequestError" in replies[0].text


def test_route_takes_keep_partial_and_route_undo_takes_power_nets(tmp_path: Path) -> None:
    tools, _ = mcp_session([], errlog=tmp_path / "server.err")
    schemas = {tool.name: tool.input_schema["properties"] for tool in tools}
    assert schemas["route"]["keep_partial"]["default"] is False
    assert "power_nets" in schemas["route_undo"]


def test_a_bad_seed_list_is_a_typed_tool_error(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)\n", encoding="utf-8")
    call = ToolCall("board_place_auto", {"board": str(board), "place": {"seeds": "0-3; rm -rf /"}})
    _, replies = mcp_session([call], errlog=tmp_path / "e")
    assert replies[0].is_error
    assert "seeds" in replies[0].text
    assert board.read_text(encoding="utf-8") == "(kicad_pcb)\n"


def test_place_auto_over_mcp_takes_its_llm_cap_from_the_configuration_and_refuses_a_bad_one(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)\n", encoding="utf-8")
    call = ToolCall("board_place_auto", {"board": str(board), "place": {"repair_llm": True}})
    _, replies = mcp_session([call], errlog=tmp_path / "e", extra_env={"KICAD_SKILL___LLM__MAX_USD": "0"})
    assert "llm.max_usd" in replies[0].text
    assert board.read_text(encoding="utf-8") == "(kicad_pcb)\n"


def _project(folder: Path, generator_file: str | None) -> Path:
    """A root sheet in ``folder`` with its netlist and, unless ``None``, ``generator_file`` beside it."""
    folder.mkdir(parents=True)
    root = folder / "top.kicad_sch"
    root.write_text("(kicad_sch)\n", encoding="utf-8")
    (folder / "top.net").write_text("(export)\n", encoding="utf-8")
    if generator_file is not None:
        (folder / GENERATOR_FILE).write_text(generator_file, encoding="utf-8")
    return root


def _recorder(tmp_path: Path) -> tuple[list[str], Path]:
    """A generator that records its argv and folder in ``tmp_path/ran.json`` and exits 3; its command and record."""
    record = tmp_path / "ran.json"
    script = tmp_path / "recorder.py"
    script.write_text(
        "import json, os, pathlib, sys\n"
        f"pathlib.Path({str(record)!r}).write_text(json.dumps([sys.argv[1:], os.getcwd()]))\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)], record


def test_the_schematic_review_tool_runs_no_program_but_the_one_its_root_s_generator_file_names(tmp_path: Path) -> None:
    command, record = _recorder(tmp_path)
    named = json.dumps({"argv": [*command, "smd"]})
    roots = {
        "none": _project(tmp_path / "none", None),
        "malformed": _project(tmp_path / "malformed", named[:-1]),
        "oversized": _project(tmp_path / "oversized", named + " " * MAX_GENERATOR_FILE_BYTES),
        "control": _project(tmp_path / "control", json.dumps({"argv": [*command, "smd\nrm -rf ~"]})),
    }
    calls = [ToolCall("schematic_review", {"root": str(root)}) for root in roots.values()]
    given = {"root": str(roots["none"]), "review": {"generator": [*command, "smd"]}}
    tools, replies = mcp_session([*calls, ToolCall("schematic_review", given)], errlog=tmp_path / "server.err")
    prefix = "Error executing tool schematic_review: "
    expected = ["GeneratorFileMissingError", "InputError", "InputError", "InputError"]
    assert [reply.is_error for reply in replies] == [True] * 5
    assert [reply.text.removeprefix(prefix).split(":")[0] for reply in replies[:4]] == expected, replies
    assert str(roots["none"].parent / GENERATOR_FILE) in replies[0].text
    assert "control character" in replies[3].text
    assert "review.generator\n  Extra inputs are not permitted" in replies[4].text, "it takes no caller's command"
    assert not record.exists(), "no program ran"
    tool = next(tool for tool in tools if tool.name == "schematic_review")
    assert tool.annotations is not None
    hints = tool.annotations
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint, hints.open_world_hint) == (
        False,
        True,
        False,
        True,
    )
    text = " ".join((tool.description or "").split())
    assert f"runs a program with the user's rights: only the project's own generator, which {GENERATOR_FILE}" in text


@pytest.mark.os_posix  # the stand-in claude is a script found on PATH by name
def test_the_schematic_review_tool_runs_the_generator_file_s_command_in_its_workdir(tmp_path: Path) -> None:
    command, record = _recorder(tmp_path)
    root = _project(tmp_path / "project" / "sheets", json.dumps({"argv": [*command, "smd"], "workdir": ".."}))
    kicad_cli = tmp_path / "kicad-cli"
    kicad_cli.write_text("", encoding="utf-8")
    env = {"PATH": claude_on_path(tmp_path / "bin"), "KICAD_CLI": str(kicad_cli)}
    calls = [ToolCall("schematic_review", {"root": str(root)})]
    _, (reply,) = mcp_session(calls, errlog=tmp_path / "server.err", extra_env=env)
    assert reply.is_error
    assert reply.text.startswith("Error executing tool schematic_review: GeneratorFailedError: the generator exited")
    argv, folder = json.loads(record.read_text(encoding="utf-8"))
    assert (argv, folder) == (["smd"], str((tmp_path / "project").resolve()))
    assert not any(path.name.startswith("top.review-") for path in root.parent.iterdir())


def test_route_blocks_takes_a_block_away_and_clears_loose_copper_without_kicad(tmp_path: Path) -> None:
    group = " ".join(f'"{ident(name)}"' for name in ("R1", "R2", "in"))
    text = two_blocks(
        segment("A", "in"), segment("A", "out"), f'\t(group "block:left" (uuid "{ident("g")}") (members {group}))'
    )
    board = tmp_path / "b.kicad_pcb"
    board.write_text(text, encoding="utf-8")

    def call(**request: object) -> ToolCall:
        return ToolCall("board_route_blocks", {"board": str(board), "request": request})

    calls = [call(clear_loose=True), call(remove=["left"]), call(remove=["left"], clear_loose=True)]
    _, (cleared, removed, both) = mcp_session(calls, errlog=tmp_path / "server.err")
    assert (cleared.envelope["answer"], cleared.envelope["data"]["deleted"]) == (
        "yes",
        [{"net": "A", "tracks": 1, "vias": 0}],
    )
    assert (removed.envelope["answer"], removed.envelope["data"]["removed"]) == (
        "yes",
        [{"name": "left", "tracks": 1, "vias": 0}],
    )
    assert both.is_error and "leave out remove" in both.text
    assert "(segment" not in board.read_text(encoding="utf-8")
