"""What the routing and placement operations return inside their :class:`~.results.Outcome`.

Same conventions as :mod:`.results`: paths as resolved strings, sizes in mm, every write's guard
verdict in a :class:`~.results.WriteData`.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from kicad_skill.adapters.operations.results import WriteData
from kicad_skill.domain.routing.krt import LeftOutCause
from kicad_skill.domain.routing.rules import Escalation, RouteAction, ScopeKind

__all__ = [
    "CoolingData",
    "DrcSummary",
    "KrtBuildData",
    "KrtRunData",
    "LeftOutData",
    "MoveData",
    "NetChange",
    "NetRenameData",
    "OrderData",
    "PassData",
    "PlacementData",
    "PowerNetData",
    "RouteData",
    "RouteRulesData",
]


class LeftOutData(BaseModel, frozen=True):
    """A patch of kicad-skill the router build is without, and why."""

    name: str
    cause: LeftOutCause
    reason: str


class KrtBuildData(BaseModel, frozen=True):
    """The router build in use: source, toolchain, module, and whether this call built it.

    Attributes:
        root: the build folder.
        repository: where the source came from.
        commit: the commit built (equal to the pin).
        patches: the patch files applied, in order: kicad-skill's own, then the user's.
        left_out: kicad-skill's own patches that do not fit this source or do not compile with it, so the build is
            without them.
        python_version: the Python of the router's environment.
        module_version: the version the compiled module reports.
        module_sha256: the compiled module's SHA-256.
        reused: an existing build matched and nothing was built.
        seconds: how long finding or building it took.
        rebuilt_because: why an existing build was not reused (empty when none was found or it was).
    """

    root: str
    repository: str
    commit: str
    patches: list[str]
    left_out: list[LeftOutData] = []
    python_version: str
    module_version: str
    module_sha256: str
    reused: bool
    seconds: float
    rebuilt_because: str = ""


class PowerNetData(BaseModel, frozen=True):
    """A power-net pattern and its width in mm."""

    pattern: str
    width: float


class RouteRulesData(BaseModel, frozen=True):
    """The rules a routing run was given; ``None`` sizes kept the board's Default net class."""

    track_width: float | None
    clearance: float | None
    via_size: float | None
    via_drill: float | None
    power_nets: list[PowerNetData]
    escalation: Escalation
    rip_existing: list[str]


class KrtRunData(BaseModel, frozen=True):
    """One ``route.py`` run: its arguments after the board, exit code and last output lines."""

    args: list[str]
    returncode: int
    log: str


class NetChange(BaseModel, frozen=True):
    """One net whose copper the request changed: tracks, vias, widths and length before and after."""

    net: str
    tracks_before: int
    tracks_after: int
    vias_before: int
    vias_after: int
    widths_before: list[float]
    widths_after: list[float]
    length_before_mm: float
    length_after_mm: float


class DrcSummary(BaseModel, frozen=True):
    """KiCad's DRC of the routed copy beside the board's project, zones refilled for the check only.

    Attributes:
        unconnected: unconnected items.
        errors: rule violations rated error (unconnected items not counted).
        warnings: rule violations rated warning.
        errors_by_type: KiCad's untranslated violation type to how many errors it has.
    """

    unconnected: int
    errors: int
    warnings: int
    errors_by_type: dict[str, int]


class PassData(BaseModel, frozen=True):
    """One pass of an ordered route: what it routed (``supply``, ``signal``, ``ground <net>``) and its nets."""

    name: str
    nets: list[str]


class CoolingData(BaseModel, frozen=True):
    """A heat part's cooling copper, laid out where the part stands now.

    Attributes:
        reference: the heat part.
        net: its tab's net.
        tab_pad: the tab pad.
        box: the cooling box, ``[x0, y0, x1, y1]`` in mm.
        vias: the thermal vias of its layout that stand on the finished board (none when the footprint brings its own).
        area_mm2: the filled copper of its cooling zones, both layers together.
        joined_mm2: all the filled copper of the tab's net joined to the tab (its cooling zones and any pour
            that abuts them), both layers together.
        rth_c_per_w: rule 17's estimate from the joined copper; ``None`` when the package has no table.
    """

    reference: str
    net: str
    tab_pad: str
    box: list[float]
    vias: int
    area_mm2: float
    joined_mm2: float
    rth_c_per_w: float | None


class OrderData(BaseModel, frozen=True):
    """How an ordered ``route all`` went (plan 5d).

    Attributes:
        passes: the router passes in order.
        pours: the ground nets poured by this request (a pour the board already held is refilled, not listed).
        solid_pads: pads (``U3.1``) joined to their zones solidly because their relief spokes starved.
        ground_open_after_fill: per ground net, the unconnected items KiCad's DRC listed once the pours were filled.
        stitch_vias: per ground net, the vias that joined filled pieces nothing else joined (nets with none left out).
        ground_necked: the ground nets routed once more with a neck allowed, because the ground pass left them open.
        ground_tracks: track segments of ground nets on the result.
        cooling: each heat part's cooling copper.
        narrower: the nets drawn narrower than they stood before a move, since that width did not pass; for the move
            command, which names them in ``skipped``, and not part of a report.
    """

    passes: list[PassData]
    pours: list[str]
    solid_pads: list[str]
    ground_open_after_fill: dict[str, int]
    stitch_vias: dict[str, int]
    ground_necked: list[str]
    ground_tracks: int
    cooling: list[CoolingData]
    narrower: list[str] = Field(default_factory=list[str], exclude=True)


class RouteData(BaseModel, frozen=True):
    """A routing request on a board: what was asked, what the router did and what it changed.

    Attributes:
        board: the ``.kicad_pcb``.
        action: route, undo or reroute.
        scope: every net, named nets, or named components' nets.
        names: the nets or components named.
        rules: the rules the route run was given (an undo takes none).
        krt: the router build.
        runs: the ``route.py`` runs, in order; the request stops at the first that fails.
        changed_nets: the nets whose tracks or vias differ after the request; when the result was
            held back, the nets that would have changed.
        unchanged_nets: how many nets with copper kept it byte for byte.
        drc: the DRC of the routed result, before it was written or held back; ``None`` when a run failed.
        write: the board write, or the one the guard refused after the run; ``None`` when none was tried.
        not_written: why the board was not written (a failed run, a route that left items
            unconnected or DRC errors and was not asked to keep the partial result, or the guard's refusal); empty
            when it was.
        seconds: wall time of the routing runs.
        order: the passes, pours and cooling copper of an ordered ``route all``; ``None`` otherwise.
    """

    board: str
    action: RouteAction
    scope: ScopeKind
    names: list[str]
    rules: RouteRulesData
    krt: KrtBuildData
    runs: list[KrtRunData]
    changed_nets: list[NetChange]
    unchanged_nets: int
    drc: DrcSummary | None
    write: WriteData | None
    not_written: str
    seconds: float
    order: OrderData | None = None


class PlacementData(BaseModel, frozen=True):
    """Where a footprint sits: its origin in mm and its rotation in degrees."""

    x: float
    y: float
    angle: float


class MoveData(BaseModel, frozen=True):
    """A footprint moved or turned at file level.

    Attributes:
        board: the ``.kicad_pcb``.
        reference: the footprint's reference designator.
        before: its placement before.
        after: its placement after.
        pivot: the point it was turned about, in mm.
        about: ``centre`` (its courtyard's, or its outline's, centre) or ``origin`` (KiCad's own choice).
        write: the board write.
        texts_note: what to do about the texts ``board place-texts`` printed and about those of the board itself, which
            stay where they are and may be false now; empty when the board holds none.
    """

    board: str
    reference: str
    before: PlacementData
    after: PlacementData
    pivot: list[float]
    about: str
    write: WriteData
    texts_note: str = ""


class NetRenameData(BaseModel, frozen=True):
    """A net renamed at file level: nothing moved, only the atoms naming it changed.

    Attributes:
        board: the ``.kicad_pcb``.
        old: the net's name before, as KiCad shows it.
        new: its name now, as KiCad shows it.
        count: how many ``(net ...)`` lists named it (pads, tracks, vias, zones, a net table entry).
        write: the board write.
        texts_note: what to do about the texts ``board place-texts`` printed, which may be false now; empty when
            the board holds none.
    """

    board: str
    old: str
    new: str
    count: int
    write: WriteData
    texts_note: str = ""
