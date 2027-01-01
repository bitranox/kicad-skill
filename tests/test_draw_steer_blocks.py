"""``board draw-routes`` and ``board steer-routes`` on a board with routed blocks: refused, kept whole, or not written.

The ring board with ``S`` between R2.2 and R4.1. The block ``mcu`` holds R2 and a locked track of ``A`` that touches
no pad, so nothing but the group speaks for it. The router is the stand-in, which joins nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from ring_block_fixtures import HELD, held_ring, in_block, locked_copper, ring_track

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_draw import DrawData, draw_board_routes
from kicad_skill.adapters.operations.board_steer import SteerData, steer_board_routes
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing_inputs import DrawInput, SteerInput
from kicad_skill.domain.pcb.copper_lock import copper_items

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

pytestmark = needs_cli_and_footprints

#: From R2.2 to R4.1: joins the open net, so the result is better.
_JOIN = [(35.16, 22.0), (40.0, 22.0), (40.0, 40.0)]
#: Settings no router can be built from: a request that got as far as the build fails with another error.
_NO_ROUTER = KrtSettings(repository="")


def _draw(net: str, points: list[tuple[float, float]], *, replace: bool = False, **more: object) -> DrawInput:
    route = {"net": net, "width": 0.3, "legs": [{"layer": "F.Cu", "points": points}], "replace": replace}
    return DrawInput.model_validate({"routes": [route], **more})


def _steer(*nets: str, reroute: bool = True, **more: object) -> SteerInput:
    return SteerInput.model_validate({"passes": [{"nets": list(nets), "reroute": reroute}], **more})


# --- draw-routes ------------------------------------------------------------------------------


def _drawn(outcome: Outcome) -> DrawData:
    assert isinstance(outcome.data, DrawData)
    return outcome.data


def test_drawing_refuses_a_broken_block_group(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb", members=(HELD, ident("nothing")))
    before = board.read_bytes()
    with pytest.raises(InputError, match="broken block groups"):
        draw_board_routes(board, _draw("S", _JOIN))
    assert board.read_bytes() == before


def test_drawing_refuses_to_replace_a_net_a_block_holds(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb", nets={"A": "/x/A{slash}1"})
    said = r"net /x/A/1 is held by the routed block mcu, .*leave replace out.* --clear-loose, .* --remove mcu"
    with pytest.raises(InputError, match=said):
        draw_board_routes(board, _draw("/x/A/1", [(10, 47), (15, 47)], replace=True))


def test_copper_drawn_beside_a_held_net_is_written_and_in_no_block(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    members = in_block(board)
    outcome = draw_board_routes(board, _draw("A", [(10, 47), (15, 47)], keep="always"))
    assert (outcome.answer, _drawn(outcome).not_written) == (Answer.YES, "")
    assert [entry.what for entry in outcome.skipped] == ["block groups"]
    tracks = {item.uuid for item in copper_items(board.read_text(encoding="utf-8")) if item.net == "A"}
    assert len(tracks) == 2
    assert in_block(board) == members
    assert tracks & members == {HELD}


def test_drawing_with_a_roles_file_checks_the_parts_of_the_blocks(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    roles = tmp_path / "roles.toml"
    roles.write_text('[blocks]\nR1 = "mcu"\nR2 = "mcu"\n', encoding="utf-8")
    with pytest.raises(InputError, match="R1"):
        draw_board_routes(board, _draw("S", _JOIN, roles=str(roles)))


def test_a_drawing_that_is_no_better_says_so_in_not_written(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    outcome = draw_board_routes(board, _draw("S", [(35.16, 22), (35.16, 30)]))
    assert outcome.answer is Answer.NO
    assert _drawn(outcome).not_written.startswith("not better than the board as it was")


@pytest.mark.parametrize("keep", ["better", "always"])
def test_a_drawing_that_loses_block_copper_is_not_written_whatever_keep_says(tmp_path: Path, keep: str) -> None:
    # KiCad gives an item whose id is no UUID a new one, and the group then lists it no longer
    board = held_ring(tmp_path / "p.kicad_pcb", ring_track("not-a-uuid", 47), members=(HELD, "not-a-uuid"))
    before = board.read_bytes()
    outcome = draw_board_routes(board, _draw("S", _JOIN, keep=keep))
    data = _drawn(outcome)
    assert data.after.key() < data.before.key()
    assert data.not_written.startswith("a routed block would not stay whole: block mcu: ")
    assert (outcome.answer, data.kept, data.write, board.read_bytes()) == (Answer.NO, False, None, before)


# --- steer-routes -----------------------------------------------------------------------------


def _steered(outcome: Outcome) -> SteerData:
    assert isinstance(outcome.data, SteerData)
    return outcome.data


def test_steering_refuses_a_broken_block_group_before_the_router_is_built(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb", members=(HELD, ident("nothing")))
    with pytest.raises(InputError, match="broken block groups"):
        steer_board_routes(board, _steer("S"), settings=_NO_ROUTER)


def test_steering_refuses_to_reroute_a_held_net_before_the_router_is_built(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb", nets={"A": "/x/A{slash}1"})
    said = r"net /x/A/1 is held by the routed block mcu, .*reroute false.* --clear-loose, .* --remove mcu"
    with pytest.raises(InputError, match=said):
        steer_board_routes(board, _steer("S", "/x/A/1"), settings=_NO_ROUTER)


def test_steering_with_a_roles_file_checks_the_parts_of_the_blocks(tmp_path: Path) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    roles = tmp_path / "roles.toml"
    roles.write_text('[blocks]\nR1 = "mcu"\nR2 = "mcu"\n', encoding="utf-8")
    with pytest.raises(InputError, match="R1"):
        steer_board_routes(board, _steer("S", roles=str(roles)), settings=_NO_ROUTER)


@pytest.mark.os_posix
class TestWithTheStandIn:
    def _run(self, board: Path, tmp_path: Path, steer: SteerInput) -> Outcome:
        return steer_board_routes(board, steer, settings=fake_build(tmp_path / "cache"))

    def test_a_pass_without_reroute_runs_on_a_held_net_and_its_copper_is_in_no_block(self, tmp_path: Path) -> None:
        board = held_ring(tmp_path / "p.kicad_pcb")
        members = in_block(board)
        outcome = self._run(board, tmp_path, _steer("A", reroute=False, keep="always"))
        assert (outcome.answer, _steered(outcome).not_written) == (Answer.YES, "")
        assert [entry.what for entry in outcome.skipped] == ["block groups"]
        assert in_block(board) == members

    def test_unlocked_copper_of_a_block_is_locked_before_the_router_starts(self, tmp_path: Path) -> None:
        loose = ident("loose")
        board = held_ring(tmp_path / "p.kicad_pcb", ring_track(loose, 47, locked=False), members=(HELD, loose))
        assert self._run(board, tmp_path, _steer("S", keep="always")).answer is Answer.YES
        assert {HELD, loose} <= locked_copper(board)

    @pytest.mark.parametrize("keep", ["better", "always"])
    def test_a_result_that_lost_block_copper_is_not_written_whatever_keep_says(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep: str
    ) -> None:
        monkeypatch.setenv("FAKE_KRT_LOSE", HELD)
        board = held_ring(tmp_path / "p.kicad_pcb")
        before = board.read_bytes()
        outcome = self._run(board, tmp_path, _steer("S", keep=keep))
        data = _steered(outcome)
        assert data.after is not None
        assert data.not_written.startswith("a routed block would not stay whole: block mcu: ")
        assert (outcome.answer, data.kept, board.read_bytes()) == (Answer.NO, False, before)

    def test_a_result_that_is_no_better_says_so_in_not_written(self, tmp_path: Path) -> None:
        board = held_ring(tmp_path / "p.kicad_pcb")
        data = _steered(self._run(board, tmp_path, _steer("S")))
        assert data.not_written.startswith("not better than the board as it was")

    def test_a_failed_run_is_named_in_not_written(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FAKE_KRT_FAIL", "--nets")
        board = held_ring(tmp_path / "p.kicad_pcb")
        data = _steered(self._run(board, tmp_path, _steer("S")))
        assert (data.after, data.not_written) == (None, "route.py run 1 exited 3; nothing was written")

    def test_copper_in_a_keepout_is_named_in_not_written(self, tmp_path: Path) -> None:
        board = held_ring(tmp_path / "p.kicad_pcb")
        area = {"x0": 0.5, "y0": 0.5, "x1": 3, "y1": 12}
        data = _steered(self._run(board, tmp_path, _steer("S", keepouts=[area])))
        assert data.entered
        assert data.not_written == "copper of net S reached into keep-out 0"

    def test_a_net_locked_outside_the_blocks_is_named_in_skipped(self, tmp_path: Path) -> None:
        board = held_ring(tmp_path / "p.kicad_pcb", ring_track(ident("mine"), 47, net="S"))
        outcome = self._run(board, tmp_path, _steer("S"))
        assert [entry.what for entry in outcome.skipped] == ["block groups", "net S"]
        again = self._run(board, tmp_path / "two", _steer("S", reroute=False))
        assert [entry.what for entry in again.skipped] == ["block groups"]
