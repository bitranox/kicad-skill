"""One question to an engine in the router's own Python: a process of its own, asked and answered through files.

The question goes to a child script beside this file, which runs where this package is not installed, and its reply is
read into the caller's model. A process that dies, runs past its time or answers what the model refuses is a
:class:`~kicad_skill.adapters.kicad_cli.runner.ToolError` with the last lines it wrote.
"""

from __future__ import annotations

import contextlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from kicad_skill.adapters.kicad_cli.runner import ToolError, ToolTimeoutError
from kicad_skill.adapters.krt.router import LOG_LINES, krt_environment

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.adapters.kicad_cli.runner import CliResult, EnvChange
    from kicad_skill.adapters.krt.provision import KrtInstallation

__all__ = ["EngineQuestion", "RunsTool", "engine_reply", "require_fit"]

_SHOWN_PROBLEMS = 5

_Reply = TypeVar("_Reply", bound=BaseModel)


class RunsTool(Protocol):
    """What starts the process: :func:`~kicad_skill.adapters.kicad_cli.runner.run_tool`, or one that can be stopped."""

    def __call__(self, argv: Sequence[str], *, cwd: Path, env: EnvChange | None, timeout: float) -> CliResult: ...


@dataclass(frozen=True)
class EngineQuestion(Generic[_Reply]):
    """What one process is asked.

    Attributes:
        name: the engine's function; every message about the run begins with it.
        child: the script that asks it, called with the folder of the engine's module and the paths of the request, the
            reply and the note of what it is doing.
        request: the request as JSON.
        reply: what the reply has to be.
    """

    name: str
    child: Path
    request: str
    reply: type[_Reply]


def engine_reply(
    installation: KrtInstallation, question: EngineQuestion[_Reply], *, run: RunsTool, timeout: float
) -> _Reply:
    """The reply of one process to ``question``.

    What else ``run`` raises goes to the caller as it is, and the temporary folder is gone in every case.

    Raises:
        ToolError: the process could not start, died, ran past ``timeout`` or gave no reply its model takes. It is a
            :class:`~kicad_skill.adapters.kicad_cli.runner.ToolTimeoutError` when ``run`` raised one.
    """
    name = question.name
    with tempfile.TemporaryDirectory(prefix=f"kicad_skill_{name}_") as tmp:
        folder = Path(tmp)
        asked, told, progress = (folder / file for file in ("request.json", "reply.json", "progress.txt"))
        asked.write_text(question.request, encoding="utf-8")
        module = installation.root / "src" / "rust_router"
        # -I: no folder of this package and no variable of the caller's decides what the router's Python imports
        argv = [str(installation.python), "-I", str(question.child), *map(str, (module, asked, told, progress))]
        try:
            # Not in the temporary folder: on Windows one that is some process's current folder cannot be removed, and
            # the Python of an environment runs below a launcher, which may be gone before it.
            done = run(argv, cwd=installation.root, env=krt_environment(), timeout=timeout)
        except ToolError as error:
            kind = ToolTimeoutError if isinstance(error, ToolTimeoutError) else ToolError
            raise kind("\n".join((f"{name}: {error}", *_last_lines(_read(progress))))) from None
        lines = _last_lines(done.stdout, done.stderr)
        if not done.ok:
            raise ToolError("\n".join((f"{name}: the engine's process exited {done.returncode}:", *lines)))
        try:
            return question.reply.model_validate_json(_read(told))
        except ValidationError as error:
            raise ToolError("\n".join((f"{name}: no usable reply: {_problems(error)}", *lines))) from None


def require_fit(fits: bool, name: str, problem: str) -> None:  # noqa: FBT001 - reads as an assertion
    """Refuse a reply of the function ``name`` that is not one to its request.

    Raises:
        ToolError: ``fits`` is false; ``problem`` says what does not fit.
    """
    if not fits:
        raise ToolError(f"{name}: the reply does not fit the request: {problem}")


def _read(file: Path) -> str:
    """What ``file`` holds, ``""`` when the process never wrote it."""
    with contextlib.suppress(FileNotFoundError):
        return file.read_text(encoding="utf-8", errors="replace")
    return ""


def _last_lines(*streams: str) -> Iterator[str]:
    lines = [line for stream in streams for line in stream.splitlines() if line.strip()]
    yield from lines[-LOG_LINES:]


def _problems(error: ValidationError) -> str:
    shown = error.errors(include_url=False, include_input=False, include_context=False)[:_SHOWN_PROBLEMS]
    named = [": ".join(filter(None, (".".join(map(str, one["loc"])), one["msg"]))) for one in shown]
    rest = error.error_count() - len(shown)
    return "; ".join([*named, *([f"and {rest} more"] if rest > 0 else [])])
