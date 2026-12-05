"""Run KiCadRoutingTools' placer (``place_simple``) on a copy of a board and hand back each seed's placement.

The chain is the one KRT's own placement skill runs, in the same pinned build the router uses:

1. ``py_placer/place_pose.py ... lock <fixed>``: the parts the caller fixes are locked where they are (skipped
   when nothing is fixed: the lock verb refuses an empty list);
2. ``make_unplaced.py --keep-locked``: every other part is piled off the board;
3. ``py_tools/check_floorplan.py --emit-intent --allow-unplaced``: the intent file (decap limits, keep-outs) the
   placer reads; the pile is its input by design, so the not-placed-yet refusal is turned off;
4. ``py_tools/check_groups.py``: the groups file is checked against the board before anything is placed (exit 4
   refuses it: a movable part in no group, a part in two groups, a reference the board lacks);
5. ``py_placer/place_simple.py --groups --intent``: each seed placed by annealing, one board per seed.

Every step must exit 0; any other code stops the chain and the run comes back with no seeds.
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

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.domain.pcb.groups import PlacementGroup

__all__ = ["PLACE_TIMEOUT", "PlacedSeed", "PlacerOptions", "PlacerRun", "PlacerStep", "groups_document", "placed_seeds"]

#: Seconds one placer step may take; ``place_simple`` anneals every seed and is the slowest.
PLACE_TIMEOUT = 3600.0

_LOCK = ("py_placer", "place_pose.py")
_UNPLACE = (".claude", "skills", "plan-pcb-placement", "scripts", "make_unplaced.py")
_FLOORPLAN = ("py_tools", "check_floorplan.py")
_GROUPS = ("py_tools", "check_groups.py")
_PLACE = ("py_placer", "place_simple.py")
_SEED_FILE = re.compile(r"s(\d+)\.kicad_pcb")


@dataclass(frozen=True)
class PlacerOptions:
    """How one placer run goes.

    Attributes:
        fixed: references locked where they are (connectors the case fixes, mounting holes, and every part
            in no group, which ``check_groups`` would otherwise refuse).
        jobs: seeds placed in parallel.
        seeds: ``place_simple``'s ``--seeds`` list (``"0-3"``), ``None`` for its default seeds.
        timeout: seconds each step may take.
    """

    fixed: tuple[str, ...]
    jobs: int = 4
    seeds: str | None = None
    timeout: float = PLACE_TIMEOUT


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


@dataclass(frozen=True)
class PlacerRun:
    """The chain's steps, the seeds it placed (empty when a step failed) and its wall time."""

    steps: tuple[PlacerStep, ...]
    seeds: tuple[PlacedSeed, ...]
    seconds: float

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
    """``place_simple``'s JSON report, ``{}`` when it wrote none or wrote something other than an object."""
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


@contextlib.contextmanager
def placed_seeds(
    installation: KrtInstallation, board: Path, groups: dict[str, object], options: PlacerOptions
) -> Generator[PlacerRun]:
    """Place a copy of ``board`` with KRT's placer; the seed boards live until the ``with`` block ends.

    Args:
        installation: the KRT build (the same one :func:`route_copy` runs).
        board: the ``.kicad_pcb``; its ``.kicad_pro`` and ``.kicad_dru`` are copied along.
        groups: the groups file, from :func:`groups_document`.
        options: what is fixed, how many seeds and how fast (:class:`PlacerOptions`).

    Yields:
        The run; its ``seeds`` are empty when a step failed, and its ``steps`` say which.

    Raises:
        ToolError: the placer's Python cannot start or a step passes ``timeout``.
    """
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="kicad_skill_place_") as tmp:
        folder = Path(tmp)
        copy = stage_copy(board, folder)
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
                ],
            ),
        ]
        steps: list[PlacerStep] = []
        for tool, args in chain:
            steps.append(_step(installation, tool, args, timeout=options.timeout))
            if steps[-1].returncode != 0:
                yield PlacerRun(tuple(steps), (), round(time.monotonic() - started, 2))
                return
        yield PlacerRun(tuple(steps), _seeds(out), round(time.monotonic() - started, 2))
