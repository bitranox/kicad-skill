"""Run KiCadRoutingTools' placer (``place_simple``) on a copy of a board and hand back each seed's placement.

The chain is the one KRT's own placement skill runs, in the same pinned build the router uses:

1. ``py_placer/place_pose.py ... lock <fixed>``: the parts the caller fixes are locked where they are (skipped
   when nothing is fixed: the lock verb refuses an empty list);
2. ``make_unplaced.py --keep-locked``: every other part is piled off the board;
3. ``py_tools/check_floorplan.py --emit-intent --allow-unplaced``: the intent file (decap limits, keep-outs) the
   placer reads; the pile is its input by design, so the not-placed-yet refusal is turned off. KRT emits no
   decap limit by default, so the caller's limit (rule 11's warning distance unless told otherwise) is written
   into it as ``decaps.max_pin_distance_mm``: every supply pin's nearest cap on its net within that distance.
   KRT counts ANY cap on the pin's net, so a bulk cap beside the pin would meet the limit while the small
   cap sits far off; the caller's bulk caps go into ``decaps.exempt``, which takes them out of every pin's
   candidates, so the limit asks what rule 11 asks: a non-bulk cap within reach of each supply pin. The
   exemption also frees the bulk caps from KRT's own decap pull, so the caller's :class:`NearPin` claims
   (a bulk cap within rule 13's distance of the pin it serves) go in as ``proximity`` claims, its
   :class:`ReservedArea` rectangles as ``keepouts`` no part but the ones each allows may stand in, and each
   :class:`HoleKeepout` as a circular keep-out around a mounting hole's screw (rule 23);
4. ``py_tools/check_groups.py``: the groups file is checked against the board before anything is placed (exit 4
   refuses it: a movable part in no group, a part in two groups, a reference the board lacks);
5. ``py_placer/place_simple.py --groups --intent``: each seed placed by annealing, one board per seed; with
   a decap limit also ``--repair-decaps``, which moves a cap the anneal left past it to the nearest legal pose
   inside it (the limit is only a soft term of the anneal).

Every step must exit 0; any other code stops the chain and the run comes back with no seeds.

KRT seats parts at the board's copper-to-edge minimum, read from the ``.kicad_pro`` beside the board (the lock
and unplace steps carry it along), which is the fab's floor: a placed pad may stand 0.3 mm from the edge, where
rule 22 asks 1.5 mm. The copy's project therefore holds that minimum at least at :data:`PAD_EDGE_DISTANCE`
(:func:`edge_floor_project`); routing stages its own copy from the board's own files, so tracks keep the fab
floor.
Everything runs in a temporary folder and the user's board is never touched. The seed boards are not read
into memory together: :func:`placed_seeds` is a context manager whose :attr:`PlacerRun.seeds` lists the seed
files on disk, so a caller routes and scores one at a time and keeps only what it needs (a dozen boards of a
dense design would otherwise be held at once).
"""

from __future__ import annotations

import contextlib
import json
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from kicad_skill.adapters.kicad_cli.runner import run_tool
from kicad_skill.adapters.krt.router import LOG_LINES, krt_environment, stage_copy
from kicad_skill.domain.pcb.lint_support import DECOUPLING_WARNING, PAD_EDGE_DISTANCE

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.domain.pcb.groups import PlacementGroup

__all__ = [
    "PLACE_TIMEOUT",
    "HoleKeepout",
    "NearPin",
    "PlacedSeed",
    "PlacerOptions",
    "PlacerRun",
    "PlacerStep",
    "ReservedArea",
    "edge_floor_project",
    "groups_document",
    "hold_near",
    "keep_off_holes",
    "limit_decaps",
    "placed_seeds",
    "reserve_areas",
    "step_finished",
]

#: Seconds one placer step may take; ``place_simple`` anneals every seed and is the slowest.
PLACE_TIMEOUT = 3600.0

_LOCK = ("py_placer", "place_pose.py")
_UNPLACE = (".claude", "skills", "plan-pcb-placement", "scripts", "make_unplaced.py")
_FLOORPLAN = ("py_tools", "check_floorplan.py")
_GROUPS = ("py_tools", "check_groups.py")
_PLACE = ("py_placer", "place_simple.py")
_SEED_FILE = re.compile(r"s(\d+)\.kicad_pcb")
#: ``place_simple`` exits 4 when it placed every seed but left parts illegal in at least one (its own exit-code
#: list: "4 placed with parts left illegal"); the seeds are written and each seed's report names its illegal
#: parts, so the other seeds stand. Every other step finishes only with 0.
_PLACED_WITH_ILLEGAL = 4


def step_finished(tool: str, returncode: int) -> bool:
    """The chain's step ``tool`` (its script name) finished, so the chain goes on.

    Example:
        >>> step_finished("place_simple.py", 4), step_finished("check_groups.py", 4)
        (True, False)
    """
    return returncode == 0 or (tool == _PLACE[-1] and returncode == _PLACED_WITH_ILLEGAL)


@dataclass(frozen=True)
class NearPin:
    """A part's pad held within ``max_mm`` of another part's pin, pad edge to pad edge (a KRT proximity claim).

    Attributes:
        ref: the part held, a bulk cap.
        pad: its pad that is measured, the cap's supply pad.
        near: the part it is held to.
        near_pad: the pin it is measured to.
        max_mm: the farthest the two pads may be apart, mm.
    """

    ref: str
    pad: str
    near: str
    near_pad: str
    max_mm: float


@dataclass(frozen=True)
class ReservedArea:
    """A rectangle of the board no part may stand in but the ones ``allow`` names (a KRT intent keep-out).

    Attributes:
        name: the keep-out's name in the intent and in KRT's verdicts.
        box: ``(x0, y0, x1, y1)`` in board mm, ``x0 < x1`` and ``y0 < y1``.
        allow: references that may stand in it.

    Raises:
        ValueError: a box with no room in it.
    """

    name: str
    box: tuple[float, float, float, float]
    allow: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        x0, y0, x1, y1 = self.box
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"reserved area {self.name!r} has no room: {self.box}")


@dataclass(frozen=True)
class HoleKeepout:
    """A mounting hole's keep-out: no part but the hole itself within ``radius`` of the screw's centre (rule 23).

    Attributes:
        reference: the hole, the one part that may stand in its keep-out.
        centre: ``(x, y)`` of the screw in board mm (:func:`~kicad_skill.domain.pcb.lint_support.hole_centres`).
        radius: how far every other courtyard keeps from the centre, mm.
    """

    reference: str
    centre: tuple[float, float]
    radius: float


@dataclass(frozen=True)
class PlacerOptions:
    """How one placer run goes.

    Attributes:
        fixed: references locked where they are (connectors the case fixes, mounting holes, and every part
            in no group, which ``check_groups`` would otherwise refuse).
        jobs: seeds placed in parallel.
        seeds: ``place_simple``'s ``--seeds`` list (``"0-3"``), ``None`` for its default seeds.
        timeout: seconds each step may take.
        decap_pin_mm: the farthest a supply pin's nearest cap may sit, mm (rule 11's warning distance by
            default); ``None`` leaves the intent without a decap limit and the caps unrepaired.
        decap_exempt: caps the limit does not count for any pin (the bulk caps), so a pin needs one of the
            others within the limit.
        near: parts held near a pin (the bulk caps, rule 13).
        reserved: areas kept free of every part but the ones each allows.
        holes: the mounting holes' keep-outs (rule 23), kept apart from ``reserved``, which a re-place replaces.
    """

    fixed: tuple[str, ...]
    jobs: int = 4
    seeds: str | None = None
    timeout: float = PLACE_TIMEOUT
    decap_pin_mm: float | None = DECOUPLING_WARNING
    decap_exempt: tuple[str, ...] = ()
    near: tuple[NearPin, ...] = ()
    reserved: tuple[ReservedArea, ...] = ()
    holes: tuple[HoleKeepout, ...] = ()


@dataclass(frozen=True)
class PlacerStep:
    """One finished tool run of the chain: which tool, its exit code and its last output lines."""

    tool: str
    returncode: int
    log: str


@dataclass(frozen=True)
class PlacedSeed:
    """One seed's placement on disk, inside the run's temporary folder.

    Attributes:
        seed: the seed number.
        board: the placed ``.kicad_pcb``; valid only inside the :func:`placed_seeds` block.
        report: ``place_simple``'s JSON report for the seed (``{}`` when it wrote none).
    """

    seed: int
    board: Path
    report: dict[str, object]

    @property
    def illegal(self) -> tuple[str, ...]:
        """The parts ``place_simple`` left illegal in this seed (on another part, off the board); empty when none.

        Example:
            >>> PlacedSeed(10, Path("s10.kicad_pcb"), {"illegal": ["U1"]}).illegal
            ('U1',)
        """
        named = self.report.get("illegal")
        return tuple(str(ref) for ref in cast("list[object]", named)) if isinstance(named, list) else ()

    @property
    def floorplan_errors(self) -> int | None:
        """The errors KRT's floorplan grade found in this seed as KRT placed it (unmet ``proximity`` claims, a supply
        pin's cap beyond the decap limit); ``None`` when KRT could not grade it or wrote no grade.

        Example:
            >>> seed = PlacedSeed(3, Path("s3.kicad_pcb"), {"floorplan": {"errors": 2, "rules": ["proximity"]}})
            >>> seed.floorplan_errors
            2
        """
        errors = self._floorplan().get("errors")
        return errors if isinstance(errors, int) and not isinstance(errors, bool) else None

    @property
    def floorplan_rules(self) -> tuple[str, ...]:
        """The rules behind :attr:`floorplan_errors`, as KRT names them; empty when none or not graded."""
        rules = self._floorplan().get("rules")
        return tuple(str(rule) for rule in cast("list[object]", rules)) if isinstance(rules, list) else ()

    def _floorplan(self) -> dict[str, object]:
        grade = self.report.get("floorplan")
        return cast("dict[str, object]", grade) if isinstance(grade, dict) else {}


@dataclass(frozen=True)
class PlacerRun:
    """The chain's steps, the seeds it placed (empty when a step failed), its wall time and the intent it placed by.

    ``intent`` is the floorplan intent ``place_simple`` read, the caller's limits and claims included; ``{}``
    when the chain stopped before the intent was written.
    """

    steps: tuple[PlacerStep, ...]
    seeds: tuple[PlacedSeed, ...]
    seconds: float
    intent: dict[str, object]

    @property
    def ok(self) -> bool:
        """True when every step ran and at least one seed was placed."""
        return bool(self.seeds)


def groups_document(groups: Sequence[PlacementGroup], board_name: str) -> dict[str, object]:
    """The groups file ``place_simple`` reads, from :func:`kicad_skill.domain.pcb.groups.placement_groups`.

    Example:
        >>> from kicad_skill.domain.pcb.groups import PlacementGroup
        >>> doc = groups_document([PlacementGroup("mcu", ("U1",), "U1", (), ("adc",))], "b.kicad_pcb")
        >>> doc["groups"][0]["apart"], doc["schema"]
        (['adc'], 1)
    """
    return {
        "schema": 1,
        "board": board_name,
        "groups": [
            {
                "name": g.name,
                "anchor": g.anchor,
                "refs": list(g.refs),
                "near": list(g.near),
                "apart": list(g.apart),
                "why": f"schematic block {g.name}",
            }
            for g in groups
        ],
    }


def limit_decaps(intent: Path, pin_mm: float, *, exempt: Sequence[str] = ()) -> None:
    """Write ``decaps.max_pin_distance_mm`` and ``decaps.exempt`` into KRT's intent file, keeping its other keys.

    Args:
        intent: the ``--emit-intent`` file.
        pin_mm: the farthest a supply pin's nearest cap on its net may sit, mm.
        exempt: references added to ``decaps.exempt`` (after any it already names), so no pin counts them.

    Raises:
        ValueError: the file does not hold a JSON object, or its ``decaps`` is not one.
    """
    data = json.loads(intent.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{intent.name} does not hold a JSON object")
    decaps = cast("dict[str, object]", data).setdefault("decaps", {})
    if not isinstance(decaps, dict):
        raise ValueError(f"{intent.name}: decaps is not an object")
    spec = cast("dict[str, object]", decaps)
    spec["max_pin_distance_mm"] = pin_mm
    if exempt:
        named = spec.get("exempt")
        before = [str(r) for r in cast("list[object]", named)] if isinstance(named, list) else []
        spec["exempt"] = before + [r for r in exempt if r not in before]
    intent.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def hold_near(intent: Path, claims: Sequence[NearPin]) -> None:
    """Add one ``proximity`` claim per :class:`NearPin` to KRT's intent file, after any claims it holds.

    A claim for a pair the intent already holds is left out: KRT refuses two claims about one pair.

    Args:
        intent: the ``--emit-intent`` file.
        claims: the parts to hold near a pin.

    Raises:
        ValueError: the file does not hold a JSON object, or its ``proximity`` is not a list.
    """
    data = json.loads(intent.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{intent.name} does not hold a JSON object")
    held = cast("dict[str, object]", data).setdefault("proximity", [])
    if not isinstance(held, list):
        raise ValueError(f"{intent.name}: proximity is not a list")
    rows = cast("list[object]", held)
    pairs: set[tuple[object, object]] = set()
    for row in rows:
        if isinstance(row, dict):
            known = cast("dict[str, object]", row)
            pairs.add((known.get("ref"), known.get("near")))
    for claim in claims:
        if (claim.ref, claim.near) in pairs:
            continue
        pairs.add((claim.ref, claim.near))
        rows.append(
            {
                "ref": claim.ref,
                "near": claim.near,
                "max_mm": claim.max_mm,
                "basis": "pad_edge",
                "pads": {claim.ref: [claim.pad], claim.near: [claim.near_pad]},
            }
        )
    intent.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def reserve_areas(intent: Path, areas: Sequence[ReservedArea]) -> None:
    """Add one ``keepouts`` entry per :class:`ReservedArea` to KRT's intent file, after any it holds.

    Args:
        intent: the ``--emit-intent`` file.
        areas: the areas to keep free.

    Raises:
        ValueError: the file does not hold a JSON object, or its ``keepouts`` is not a list.
    """
    _add_keepouts(intent, [{"name": a.name, "rect": list(a.box), "allow": list(a.allow)} for a in areas])


def keep_off_holes(intent: Path, holes: Sequence[HoleKeepout]) -> None:
    """Add one circular ``keepouts`` entry per :class:`HoleKeepout` to KRT's intent file, after any it holds.

    KRT tests a circle against each part's courtyard, so no courtyard but the hole's own comes within the radius
    of the screw's centre (rule 23).

    Args:
        intent: the ``--emit-intent`` file.
        holes: the mounting holes to keep clear.

    Raises:
        ValueError: the file does not hold a JSON object, or its ``keepouts`` is not a list.
    """
    _add_keepouts(
        intent,
        [
            {
                "name": f"{h.reference} screw and tool (rule 23)",
                "circle": [h.centre[0], h.centre[1], h.radius],
                "allow": [h.reference],
            }
            for h in holes
        ],
    )


def _add_keepouts(intent: Path, entries: list[dict[str, object]]) -> None:
    data = json.loads(intent.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{intent.name} does not hold a JSON object")
    held = cast("dict[str, object]", data).setdefault("keepouts", [])
    if not isinstance(held, list):
        raise ValueError(f"{intent.name}: keepouts is not a list")
    cast("list[object]", held).extend(entries)
    intent.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def _step(installation: KrtInstallation, tool: tuple[str, ...], args: Sequence[str], *, timeout: float) -> PlacerStep:
    src = installation.root / "src"
    done = run_tool(
        [str(installation.python), "-X", "utf8", str(src.joinpath(*tool)), *args],
        cwd=src,
        env=krt_environment(),
        timeout=timeout,
    )
    log = "\n".join((done.stdout + done.stderr).strip().splitlines()[-LOG_LINES:])
    return PlacerStep(tool=tool[-1], returncode=done.returncode, log=log)


def _report(path: Path) -> dict[str, object]:
    """A JSON object a tool wrote (a seed's report, the intent), ``{}`` when it wrote none or something else."""
    if not path.is_file():
        return {}
    data: object = json.loads(path.read_text(encoding="utf-8"))
    # json.loads gives str keys for an object; the cast names that for the checker, it converts nothing
    return cast("dict[str, object]", data) if isinstance(data, dict) else {}


def _seeds(folder: Path) -> tuple[PlacedSeed, ...]:
    found: list[PlacedSeed] = []
    for path in folder.iterdir():
        match = _SEED_FILE.fullmatch(path.name)
        if match is None:
            continue
        found.append(PlacedSeed(seed=int(match[1]), board=path, report=_report(path.with_suffix(".json"))))
    return tuple(sorted(found, key=lambda s: s.seed))


#: The levels of a ``.kicad_pro`` that hold its board design rules, and the copper-to-edge minimum among them.
_RULES_PATH = ("board", "design_settings", "rules")
_EDGE_RULE = "min_copper_edge_clearance"


def edge_floor_project(text: str | None, floor: float) -> str:
    """The ``.kicad_pro`` ``text`` with its copper-to-edge minimum raised to at least ``floor`` mm.

    Nothing else changes. A larger value stays; a missing, zero or non-numeric one (KiCad writes 0 for "not set")
    becomes ``floor``. ``None``, a board with no project file, gives a project holding only that rule: KRT reads
    whether a board declares any rule only in its DRC and assembly checks, never in the placer.

    Args:
        text: the project file's text, or ``None`` when the board has none.
        floor: the least copper-to-edge distance, mm.

    Returns:
        The project text to stage beside the placer's copy.

    Raises:
        ValueError: the text is not JSON, or it or a level on the rule's path is not an object.

    Examples:
        >>> declared = '{"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.3}}}}'
        >>> held = edge_floor_project(declared, 1.5)
        >>> json.loads(held)["board"]["design_settings"]["rules"]["min_copper_edge_clearance"]
        1.5
    """
    data: object = {} if text is None else json.loads(text)
    level = data
    for key in _RULES_PATH:
        if not isinstance(level, dict):
            raise ValueError(f".kicad_pro: the level holding {key!r} is not an object")
        level = cast("dict[str, object]", level).setdefault(key, {})
    if not isinstance(level, dict):
        raise ValueError(".kicad_pro: the board design rules are not an object")
    rules = cast("dict[str, object]", level)
    declared = rules.get(_EDGE_RULE)
    larger = isinstance(declared, (int, float)) and not isinstance(declared, bool) and declared > floor
    rules[_EDGE_RULE] = declared if larger else floor
    return json.dumps(data, indent=2) + "\n"


@contextlib.contextmanager
def placed_seeds(
    installation: KrtInstallation,
    board: Path,
    groups: dict[str, object],
    options: PlacerOptions,
    *,
    text: str | None = None,
) -> Generator[PlacerRun]:
    """Place a copy of ``board`` with KRT's placer; the seed boards live until the ``with`` block ends.

    Args:
        installation: the KRT build (the same one :func:`route_copy` runs).
        board: the ``.kicad_pcb``; its ``.kicad_pro`` and ``.kicad_dru`` are copied along.
        groups: the groups file, from :func:`groups_document`.
        options: what is fixed, how many seeds and how fast (:class:`PlacerOptions`).
        text: the board text to place in place of the file's (the file's project files are still copied);
            ``None`` places the file as it is.

    Yields:
        The run; its ``seeds`` are empty when a step failed, and its ``steps`` say which.

    Raises:
        ToolError: the placer's Python cannot start or a step passes ``timeout``.
        ValueError: the board's ``.kicad_pro`` is not shaped like a KiCad project (:func:`edge_floor_project`).
    """
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="kicad_skill_place_") as tmp:
        folder = Path(tmp)
        copy = stage_copy(board, folder)
        if text is not None:
            copy.write_text(text, encoding="utf-8")
        project = copy.with_suffix(".kicad_pro")
        held = edge_floor_project(project.read_text(encoding="utf-8") if project.is_file() else None, PAD_EDGE_DISTANCE)
        project.write_text(held, encoding="utf-8")
        # place_pose's lock verb refuses an empty list of references, so with nothing fixed the copy goes
        # straight to make_unplaced (its --keep-locked then keeps only what the board itself locks)
        locked = folder / "locked.kicad_pcb" if options.fixed else copy
        unplaced = folder / "unplaced.kicad_pcb"
        intent, groups_file, out = folder / "intent.json", folder / "groups.json", folder / "seeds"
        out.mkdir()
        groups_file.write_text(json.dumps(groups, indent=1), encoding="utf-8")
        lock = [(_LOCK, [str(copy), str(locked), "lock", *options.fixed])] if options.fixed else []
        chain: list[tuple[tuple[str, ...], list[str]]] = [
            *lock,
            (_UNPLACE, [str(locked), str(unplaced), "--keep-locked"]),
            # the pile is this step's input by design; without the flag a board whose parts are all
            # movable is refused (exit 3) because nothing on it looks placed yet
            (_FLOORPLAN, [str(unplaced), "--emit-intent", str(intent), "--allow-unplaced"]),
            (_GROUPS, [str(unplaced), "--groups", str(groups_file)]),
            (
                _PLACE,
                [
                    str(unplaced),
                    str(out / "s{seed}.kicad_pcb"),
                    *("--groups", str(groups_file), "--intent", str(intent), "--jobs", str(options.jobs)),
                    *("--json", str(out / "s{seed}.json")),
                    *(("--seeds", options.seeds) if options.seeds else ()),
                    *(("--repair-decaps",) if options.decap_pin_mm is not None else ()),
                ],
            ),
        ]
        steps: list[PlacerStep] = []
        for tool, args in chain:
            steps.append(_step(installation, tool, args, timeout=options.timeout))
            if not step_finished(steps[-1].tool, steps[-1].returncode):
                yield PlacerRun(tuple(steps), (), round(time.monotonic() - started, 2), _report(intent))
                return
            if tool == _FLOORPLAN and options.decap_pin_mm is not None:
                limit_decaps(intent, options.decap_pin_mm, exempt=options.decap_exempt)
            if tool == _FLOORPLAN and options.near:
                hold_near(intent, options.near)
            if tool == _FLOORPLAN and options.reserved:
                reserve_areas(intent, options.reserved)
            if tool == _FLOORPLAN and options.holes:
                keep_off_holes(intent, options.holes)
        yield PlacerRun(tuple(steps), _seeds(out), round(time.monotonic() - started, 2), _report(intent))
