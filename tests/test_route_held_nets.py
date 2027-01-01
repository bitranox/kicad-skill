"""``route undo`` and ``route --reroute`` on nets a routed block holds: never undone, named, and routed by a re-route.

The router is the stand-in, which a lock does not stop: what stays, stays because no undo was given it. Net ``A`` is
held by the block left, ``B`` by the block right; ``LINK`` leaves both and no block holds copper of it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from block_fixtures import ground_via, ident, segment, two_blocks
from board_fixtures import needs_cli_and_footprints
from click.testing import CliRunner
from krt_fixtures import fake_build
from routed_block_fixtures import track

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.route_order import route_board_ordered
from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.adapters.operations.routing_inputs import RouteRequestInput
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items, lock_copper
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.routing.krt import KrtSourceError
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

ALL = RouteScope(kind=ScopeKind.ALL)


#: The one track each block holds.
_BLOCK_TRACKS = {ident("a"), ident("b")}


def nets(*names: str) -> RouteScope:
    return RouteScope(kind=ScopeKind.NETS, names=names)


def group(name: str, *members: str) -> str:
    held = tuple(ident(member) for member in members)
    return render_group(BoardGroup(name=name, uuid=ident(name), members=held))


def blocks_board(folder: Path, *extra: str, left: tuple[str, ...] = ("R1", "R2", "a")) -> Path:
    """The two-block board with a locked track of ``A`` and of ``B`` in their blocks, and ``LINK`` routed outside.

    ``B`` and ``LINK`` run from pad to pad: KiCad gives a track that touches another net's copper that net on saving.
    """
    folder.mkdir(parents=True, exist_ok=True)
    tracks = (segment("A", "a"), track("b", "B", (36, 10), (36, 14)), track("link", "LINK", (11, 10), (34, 10)))
    text = two_blocks(*tracks, *extra, group("block:left", *left), group("block:right", "R3", "R4", "b"))
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(lock_copper(text, [ident("a"), ident("b")]), encoding="utf-8")
    return pcb


def copper(pcb: Path) -> dict[str, str]:
    """The net of each track by UUID."""
    return {item.uuid: item.net for item in copper_items(pcb.read_text(encoding="utf-8"))}


# --- refused before the router is built --------------------------------------------------------

#: Settings no router can be built from: a request that got as far as the build fails with KrtSourceError.
_NO_ROUTER = KrtSettings(repository="")


@pytest.mark.parametrize(
    ("scope", "said"),
    [
        (nets("A"), "net A is held by the routed block left"),
        (nets("[A]", "NOPE"), "net A is held by the routed block left"),
        (nets("B", "A"), "net A is held by the routed block left, net B by the routed block right"),
        (RouteScope(kind=ScopeKind.COMPONENTS, names=("R2",)), "net A is held by the routed block left"),
    ],
)
def test_an_undo_of_held_nets_alone_is_refused_before_the_router_is_built(
    tmp_path: Path, scope: RouteScope, said: str
) -> None:
    pcb = blocks_board(tmp_path / "p")
    before = pcb.read_bytes()
    with pytest.raises(InputError, match=f"{said}.* route-blocks --clear-loose, .* route-blocks --remove left"):
        route_board(pcb, request=RouteRequest(action=RouteAction.UNDO, scope=scope), settings=_NO_ROUTER)
    assert pcb.read_bytes() == before


def test_the_blocks_that_share_a_net_are_named_in_one_order_whatever_the_groups_on_the_board(tmp_path: Path) -> None:
    """The order KiCad saves the groups in differs from one routed board to the next."""
    text = two_blocks(segment("A", "a"), segment("A", "b"), group("block:right", "b"), group("block:left", "a"))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(lock_copper(text, [ident("a"), ident("b")]), encoding="utf-8")
    with pytest.raises(
        InputError,
        match=r"by the routed blocks left, right, .* route-blocks --remove left --remove right$",
    ):
        route_board(pcb, request=RouteRequest(action=RouteAction.UNDO, scope=nets("A")), settings=_NO_ROUTER)


@pytest.mark.parametrize("action", list(RouteAction))
def test_a_broken_block_group_is_refused_before_the_router_is_built(tmp_path: Path, action: RouteAction) -> None:
    pcb = blocks_board(tmp_path / "p", left=("R1", "R2", "gone"))
    with pytest.raises(InputError, match="broken block groups"):
        route_board(pcb, request=RouteRequest(action=action, scope=nets("LINK")), settings=_NO_ROUTER)


def test_route_all_refuses_a_broken_block_group_before_the_router_is_built(tmp_path: Path) -> None:
    pcb = blocks_board(tmp_path / "p", left=("R1", "R2", "gone"))
    with pytest.raises(InputError, match="broken block groups"):
        route_board_ordered(pcb, order=OrderRequest(), settings=_NO_ROUTER)


def test_route_all_refuses_a_block_group_that_lacks_a_part_the_roles_put_in_it(tmp_path: Path) -> None:
    """Without the roles nothing tells that R2 belongs in ``left``, so only the request that has them is refused."""
    pcb = blocks_board(tmp_path / "p", left=("R1", "a"))
    order = OrderRequest(given=GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"}))
    with pytest.raises(InputError, match="R2"):
        route_board_ordered(pcb, order=order, settings=_NO_ROUTER)
    with pytest.raises(KrtSourceError):
        route_board_ordered(pcb, order=OrderRequest(), settings=_NO_ROUTER)


# --- with the stand-in router and KiCad's DRC -------------------------------------------------

_runs = [*needs_cli_and_footprints, pytest.mark.os_posix]


def _run(pcb: Path, tmp_path: Path, request: RouteRequest, *, partial: bool = True) -> tuple[Outcome, RouteData]:
    outcome = route_board(pcb, request=request, settings=fake_build(tmp_path / "cache"), keep_partial=partial)
    assert isinstance(outcome.data, RouteData)
    return outcome, outcome.data


class TestWithTheStandIn:
    pytestmark = _runs

    def test_an_undo_of_everything_deletes_what_no_block_holds_and_names_the_rest(self, tmp_path: Path) -> None:
        pcb = blocks_board(tmp_path / "p")
        outcome, data = _run(pcb, tmp_path, RouteRequest(action=RouteAction.UNDO, scope=ALL))
        assert outcome.answer is Answer.YES
        assert copper(pcb) == {ident("a"): "A", ident("b"): "B"}
        assert [change.net for change in data.changed_nets] == ["LINK"]
        groups, *held = outcome.skipped
        assert groups.what == "block groups"
        assert [entry.what for entry in held] == ["net A", "net B"]
        assert "block right" in held[1].reason
        assert "--clear-loose" in held[1].reason
        assert held[1].reason.endswith("route-blocks --remove right")

    @pytest.mark.parametrize(
        ("scope", "undone", "routed", "held"),
        [
            pytest.param(
                nets("LINK", "A"), ["LINK", "A", "!A"], ["--nets", "LINK", "A"], ["net A"], id="beside-a-free"
            ),
            pytest.param(nets("*"), ["*", "!A", "!B"], ["--nets", "*"], ["net A", "net B"], id="star"),
            pytest.param(ALL, ["*", "!A", "!B"], [], ["net A", "net B"], id="all"),
            pytest.param(nets("*", "!A"), ["*", "!A", "!B"], ["--nets", "*", "!A"], ["net B"], id="excluded-net"),
            pytest.param(nets("!B"), ["!B", "!A"], ["--nets", "!B"], ["net A"], id="exclusion-alone"),
        ],
    )
    def test_a_reroute_undoes_the_nets_no_block_holds_and_routes_every_net_asked_for(
        self, tmp_path: Path, scope: RouteScope, undone: list[str], routed: list[str], held: list[str]
    ) -> None:
        pcb = blocks_board(tmp_path / "p")
        outcome, data = _run(pcb, tmp_path, RouteRequest(action=RouteAction.REROUTE, scope=scope))
        undo, route = (run.args for run in data.runs)
        assert (undo, route[: route.index("--max-ripup")]) == (["--nets", *undone, "--undo"], routed)
        assert ident("link") not in copper(pcb)
        assert {item.uuid for item in copper_items(pcb.read_text(encoding="utf-8")) if item.locked} == _BLOCK_TRACKS
        assert [entry.what for entry in outcome.skipped if entry.what.startswith("net ")] == held

    @pytest.mark.parametrize("scope", [["nets", "A"], ["nets", "B", "A"], ["component", "R2"]])
    def test_a_reroute_of_held_nets_alone_undoes_nothing_and_routes_them(
        self, tmp_path: Path, scope: list[str]
    ) -> None:
        pcb = blocks_board(tmp_path / "p")
        fake_build(tmp_path / "cache")
        kind, *names = scope
        args = ["route", kind, str(pcb), *names, "--reroute", "--keep-partial", "--json"]
        result = CliRunner().invoke(cli, ["--set", f"krt.cache_dir={tmp_path / 'cache'}", *args], obj=build_testing)
        envelope: Any = json.loads(result.stdout)
        runs: list[Any] = envelope["data"]["runs"] if envelope["ok"] else []
        asked = ["--component", *names] if kind == "component" else ["--nets", *names]
        assert [run["args"][: len(asked)] for run in runs] == [asked]
        assert "--undo" not in runs[0]["args"]
        assert set(copper(pcb)) >= {*_BLOCK_TRACKS, ident("link")}

    def test_a_held_net_is_said_to_be_joined_by_a_reroute_and_to_stay_by_an_undo(self, tmp_path: Path) -> None:
        said: dict[RouteAction, str] = {}
        for action in (RouteAction.UNDO, RouteAction.REROUTE):
            pcb = blocks_board(tmp_path / action.value)
            outcome, _ = _run(pcb, pcb.parent, RouteRequest(action=action, scope=nets("LINK", "A")))
            (said[action],) = [entry.reason for entry in outcome.skipped if entry.what == "net A"]
        way_out = (
            "first run route-blocks --clear-loose, which deletes the tracks and vias outside the blocks (ground copper "
            "stays), then take the block's own copper away: route-blocks --remove left"
        )
        assert said == {
            RouteAction.UNDO: (
                f"held by the routed block left, so its copper stays; to route such a net anew, {way_out}"
            ),
            RouteAction.REROUTE: (
                "held by the routed block left: its existing copper stays and is only joined (outside the blocks the "
                f"router may trim loose ends); to route it anew from scratch, {way_out}"
            ),
        }

    def test_a_reroute_names_the_loose_copper_of_a_held_net_that_ends_on_nothing(self, tmp_path: Path) -> None:
        """``old`` and ``via`` of ``A`` are outside its block; ``a``, in it, and ``other``, not asked for: not named."""
        old = segment("A", "old").replace("(start 1 1) (end 2 1)", "(start 20.5 30) (end 25 30)")
        via = ground_via(30, 31.25, "via").replace('"GND"', '"A"')
        other = segment("B", "other").replace("(start 1 1) (end 2 1)", "(start 20.5 35) (end 25 35)")
        for action, named in ((RouteAction.REROUTE, 1), (RouteAction.ROUTE, 0), (RouteAction.UNDO, 0)):
            pcb = blocks_board(tmp_path / action.value, old, via, other)
            outcome, data = _run(pcb, pcb.parent, RouteRequest(action=action, scope=nets("LINK", "A")))
            loose = [entry for entry in outcome.skipped if entry.what.startswith("loose ")]
            assert len(loose) == named, action
            assert data.write is not None and {ident("old"), ident("via")} <= set(copper(pcb))
            for entry in loose:
                assert entry.what == "loose copper of net A"
                assert "track at (20.5, 30), via at (30, 31.25)" in entry.reason
                assert "(1, 1)" not in entry.reason
                assert "--clear-loose" in entry.reason

    def test_a_board_without_blocks_gets_the_arguments_and_the_bytes_it_got_before(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        log = tmp_path / "calls"
        monkeypatch.setenv("FAKE_KRT_LOG", str(log))
        pcb = tmp_path / "b.kicad_pcb"
        pcb.write_text(two_blocks(segment("A", "a")), encoding="utf-8")
        outcome, _ = _run(pcb, tmp_path, RouteRequest(action=RouteAction.REROUTE, scope=nets("A", "NOPE")))
        calls = [json.loads(line)["argv"][2:] for line in log.read_text(encoding="utf-8").splitlines()]
        assert calls[0] == ["--nets", "A", "NOPE", "--undo"]
        assert calls[1] == [
            *("--nets", "A", "NOPE", "--max-ripup", "0", "--escalation", "off", "--no-fix-drc-settings")
        ]
        assert outcome.skipped == ()

    def test_a_reroute_of_everything_as_mcp_asks_for_it_undoes_every_net_first(self, tmp_path: Path) -> None:
        pcb = tmp_path / "b.kicad_pcb"
        pcb.write_text(two_blocks(segment("A", "a"), segment("LINK", "link")), encoding="utf-8")
        request = RouteRequestInput.model_validate({"scope": "all", "reroute": True}).to_request()
        _, data = _run(pcb, tmp_path, request)
        assert data.runs[0].args == ["--nets", "*", "--undo"]
        assert not {ident("a"), ident("link")} & set(copper(pcb))

    def test_unlocked_copper_of_a_block_is_locked_before_the_router_starts(self, tmp_path: Path) -> None:
        """Track ``c`` of ``A`` is in the block and unlocked; a plain route touches none of it, and writes it locked."""
        pcb = blocks_board(tmp_path / "p", segment("A", "c"), left=("R1", "R2", "a", "c"))
        outcome, _ = _run(pcb, tmp_path, RouteRequest(action=RouteAction.ROUTE, scope=nets("LINK")))
        assert "block groups" in [entry.what for entry in outcome.skipped]
        locked = {item.uuid for item in copper_items(pcb.read_text(encoding="utf-8")) if item.locked}
        assert locked == {ident("a"), ident("b"), ident("c")}

    @pytest.mark.parametrize("action", list(RouteAction))
    def test_a_result_that_lost_block_copper_is_not_written_whatever_was_asked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: RouteAction
    ) -> None:
        monkeypatch.setenv("FAKE_KRT_LOSE", ident("a"))
        pcb = blocks_board(tmp_path / "p")
        before = pcb.read_bytes()
        outcome, data = _run(pcb, tmp_path, RouteRequest(action=action, scope=nets("LINK")))
        assert (outcome.answer, data.write, pcb.read_bytes()) == (Answer.NO, None, before)
        assert data.not_written.startswith("a routed block would not stay whole: ")
        assert [entry.what for entry in outcome.skipped] == ["block groups"]
        assert data.drc is not None

    @pytest.mark.parametrize("partial", [False, True])
    def test_route_all_writes_no_result_that_lost_block_copper(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, partial: bool
    ) -> None:
        monkeypatch.setenv("FAKE_KRT_LOSE", ident("a"))
        pcb = blocks_board(tmp_path / "p")
        before = pcb.read_bytes()
        settings = fake_build(tmp_path / "cache")
        outcome = route_board_ordered(pcb, order=OrderRequest(), settings=settings, keep_partial=partial)
        assert isinstance(outcome.data, RouteData)
        assert (outcome.answer, outcome.data.write, pcb.read_bytes()) == (Answer.NO, None, before)
        assert outcome.data.not_written.startswith("a routed block would not stay whole: ")
        assert [entry.what for entry in outcome.skipped] == ["block groups"]

    def test_route_all_locks_the_copper_of_a_block_before_the_router_starts(self, tmp_path: Path) -> None:
        pcb = blocks_board(tmp_path / "p", segment("A", "c"), left=("R1", "R2", "a", "c"))
        settings = fake_build(tmp_path / "cache")
        outcome = route_board_ordered(pcb, order=OrderRequest(), settings=settings, keep_partial=True)
        assert isinstance(outcome.data, RouteData) and outcome.data.write is not None
        locked = {item.uuid for item in copper_items(pcb.read_text(encoding="utf-8")) if item.locked}
        assert locked == {ident("a"), ident("b"), ident("c")}

    def test_a_failed_run_still_says_what_was_left_out(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FAKE_KRT_FAIL", "--undo")
        pcb = blocks_board(tmp_path / "p")
        outcome, data = _run(pcb, tmp_path, RouteRequest(action=RouteAction.UNDO, scope=nets("LINK", "B")))
        assert "exited 3" in data.not_written
        assert [entry.what for entry in outcome.skipped] == ["block groups", "net B"]

    @pytest.mark.parametrize("action", [RouteAction.UNDO, RouteAction.REROUTE])
    def test_a_net_locked_outside_any_block_is_named_and_the_answer_stays(
        self, tmp_path: Path, action: RouteAction
    ) -> None:
        pcb = tmp_path / "b.kicad_pcb"
        locked = lock_copper(two_blocks(segment("LINK", "link"), segment("A", "a")), [ident("link")])
        pcb.write_text(locked, encoding="utf-8")
        outcome, _ = _run(pcb, tmp_path, RouteRequest(action=action, scope=nets("LINK", "A")))
        (entry,) = outcome.skipped
        assert entry.what == "net LINK"
        assert "locked" in entry.reason
        assert "unlock" in entry.reason
        assert outcome.answer is (Answer.YES if action is RouteAction.UNDO else Answer.NO)

    def test_a_plain_route_names_no_locked_net_since_it_undoes_none(self, tmp_path: Path) -> None:
        pcb = tmp_path / "b.kicad_pcb"
        pcb.write_text(lock_copper(two_blocks(segment("LINK", "link")), [ident("link")]), encoding="utf-8")
        outcome, _ = _run(pcb, tmp_path, RouteRequest(action=RouteAction.ROUTE, scope=nets("LINK")))
        assert outcome.skipped == ()
