"""Child processes that call in and then wait, and what tells that such a process is gone.

A child connects to a socket of the test. The system closes that connection when the process ends, however it ends, so
its end is seen without asking about a process id: on Windows the id a start gives may be that of a launcher, with the
Python that does the work below it.
"""

from __future__ import annotations

import contextlib
import socket
import subprocess
from typing import TYPE_CHECKING

from time_limits import HANG_GUARD

from kicad_skill.adapters.kicad_cli.runner import child_environment

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from types import TracebackType

    from kicad_skill.adapters.kicad_cli.runner import EnvChange

__all__ = ["Switchboard", "start_child"]


def start_child(argv: Sequence[str], *, cwd: Path, env: EnvChange | None, stdin: int) -> subprocess.Popen[str]:
    """Start a child as a runner does, for a test that holds the start or the process."""
    return subprocess.Popen(  # noqa: S603 - this Python with code of the test
        argv,
        cwd=cwd,
        env=child_environment(env),
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
    )


class Switchboard:
    """Takes the calls of the children."""

    def __init__(self) -> None:
        self._server = socket.create_server(("127.0.0.1", 0))
        self._server.settimeout(HANG_GUARD)
        self._calls: list[socket.socket] = []

    def __enter__(self) -> Switchboard:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        for call in (*self._calls, self._server):
            call.close()

    @property
    def calling(self) -> str:
        """Python statements with which a child calls in; it stays on the line until it ends."""
        port = self._server.getsockname()[1]
        return f"import socket; line = socket.create_connection(('127.0.0.1', {port}))"

    def start(self, argv: Sequence[str], *, cwd: Path, env: EnvChange | None, stdin: int) -> subprocess.Popen[str]:
        """Start a child and wait for its call, so that a time limit does not count how long Python takes to start."""
        process = start_child(argv, cwd=cwd, env=env, stdin=stdin)
        self.await_calls(1)
        return process

    def await_calls(self, count: int) -> None:
        """Wait until ``count`` more children have called in."""
        for _ in range(count):
            call, _ = self._server.accept()
            call.settimeout(HANG_GUARD)
            self._calls.append(call)

    def nobody_called(self) -> bool:
        """Whether no call waits to be taken."""
        self._server.settimeout(0)
        with contextlib.suppress(BlockingIOError):
            self._calls.append(self._server.accept()[0])
            return False
        return True

    def await_ends(self) -> None:
        """Wait until every child that called in is gone; one that stays fails the test with a time-out."""
        for call in self._calls:
            with contextlib.suppress(ConnectionError):  # Windows resets the connection of a process it ends
                assert call.recv(1) == b""
