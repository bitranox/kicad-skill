"""Place a board's reference labels with KiCadRoutingTools' ``beautify_labels``, on a copy of the board.

``py_placer/beautify_labels.py`` puts every visible Reference label near its own part at one size and
orientation, clear of pads, holes, other labels and the board edge. It edits only the Reference text: copper,
parts and zones are left byte for byte, so a board routed and judged before the labels keeps its judgement.
A label it cannot place legally is left where it was and named; that is its exit 4, which is a finished run
here, not a failure. It does not check a label against another part's drawn silkscreen, so KiCad's DRC can
still report ``silk_overlap`` for a few.
"""

from __future__ import annotations

import glob
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from kicad_skill.adapters.kicad_cli.runner import run_tool
from kicad_skill.adapters.krt.router import LOG_LINES, krt_environment

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.adapters.krt.provision import KrtInstallation

__all__ = ["LABEL_TIMEOUT", "LabelRun", "place_labels"]

#: Seconds the label step may take; a board of 50 parts takes about 2 s.
LABEL_TIMEOUT = 600.0

_TOOL = ("py_placer", "beautify_labels.py")
#: 0: every label placed; 4: finished, but some labels could not be placed and were left as they were.
_FINISHED = (0, 4)
_SUMMARY = "JSON_SUMMARY: "


@dataclass(frozen=True)
class LabelRun:
    """One ``beautify_labels`` run.

    Attributes:
        text: the board with its labels placed; ``None`` when the run did not finish.
        returncode: the tool's exit code.
        placed: labels placed.
        total: labels the tool looked at (hidden ones are counted and skipped).
        unchanged: references whose label could not be placed and was left where it was.
        log: the tool's last output lines.
    """

    text: str | None
    returncode: int
    placed: int
    total: int
    unchanged: tuple[str, ...]
    log: str


def place_labels(
    installation: KrtInstallation, text: str, *, refs: Sequence[str] | None = None, timeout: float = LABEL_TIMEOUT
) -> LabelRun:
    """Place the reference labels of the board ``text`` and hand back the labelled board.

    Args:
        installation: the KRT build to run.
        text: the board's ``.kicad_pcb`` text.
        refs: the references whose labels are placed; ``None`` places every label. The others stay where they
            are, as obstacles the placed ones keep clear of.
        timeout: seconds the step may take.

    Returns:
        The run; its ``text`` is ``None`` when the tool exited with anything but 0 or 4.

    Raises:
        ToolError: the tool's Python cannot start or the step passes ``timeout``.
    """
    src = installation.root / "src"
    # The tool takes glob patterns: escaped, a reference holding `[` or `*` names only itself.
    scope = ["--refs", *(glob.escape(ref) for ref in refs)] if refs is not None else []
    with tempfile.TemporaryDirectory(prefix="kicad_skill_labels_") as tmp:
        board, labelled = Path(tmp) / "board.kicad_pcb", Path(tmp) / "labelled.kicad_pcb"
        board.write_text(text, encoding="utf-8")
        done = run_tool(
            [str(installation.python), "-X", "utf8", str(src.joinpath(*_TOOL)), str(board), str(labelled), *scope],
            cwd=src,
            env=krt_environment(),
            timeout=timeout,
        )
        finished = done.returncode in _FINISHED and labelled.is_file()
        result = labelled.read_text(encoding="utf-8") if finished else None
    summary = _summary(done.stdout)
    unchanged = summary.get("unchanged_refs")
    return LabelRun(
        text=result,
        returncode=done.returncode,
        placed=_count(summary.get("placed")),
        total=_count(summary.get("labels_total")),
        unchanged=tuple(str(r) for r in cast("list[object]", unchanged)) if isinstance(unchanged, list) else (),
        log="\n".join((done.stdout + done.stderr).strip().splitlines()[-LOG_LINES:]),
    )


def _summary(stdout: str) -> dict[str, object]:
    """The tool's ``JSON_SUMMARY:`` line as an object, ``{}`` when it printed none or something else."""
    for line in reversed(stdout.splitlines()):
        if line.startswith(_SUMMARY):
            data: object = json.loads(line.removeprefix(_SUMMARY))
            # json.loads gives str keys for an object; the cast names that for the checker, it converts nothing
            return cast("dict[str, object]", data) if isinstance(data, dict) else {}
    return {}


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0
