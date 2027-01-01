"""The runner that keeps its processes, so that another thread can end them: what each run and each stop comes to.

The children are real ones, this Python running a line of code. Where the moment of a stop matters, the test hands in
the function that starts the process and holds it, or the process, at that moment.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import TYPE_CHECKING, NoReturn

import pytest
from time_limits import HANG_GUARD
from waiting_children import Switchboard, start_child

from kicad_skill.adapters.kicad_cli.runner import (
    CliResult,
    EnvChange,
    ProcessError,
    ToolError,
    ToolRunner,
    ToolStoppedError,
    ToolTimeoutError,
    child_environment,
    run_tool,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from concurrent.futures import Future
    from pathlib import Path

#: Longer than any test waits for an end, so that a child is never gone by itself.
WAIT = f"; import time; time.sleep({2 * HANG_GUARD})"


@pytest.fixture
def board() -> Iterator[Switchboard]:
    with Switchboard() as made:
        yield made


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(4) as made:
        yield made


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


@pytest.mark.parametrize(
    ("code", "env"),
    [
        pytest.param("import os; print(os.getcwd(), os.environ.get('SEEN'))", EnvChange({"SEEN": "yes"}), id="place"),
        pytest.param("import sys; print('no', file=sys.stderr); sys.exit(4)", None, id="a failure"),
        pytest.param("import sys; sys.stdout.buffer.write(b'\\xff ' + 'gr\\xfcn'.encode())", None, id="odd bytes"),
        pytest.param("print('x' * 300_000)", None, id="more than a pipe holds"),
    ],
)
def test_a_run_gives_what_run_tool_gives(tmp_path: Path, code: str, env: EnvChange | None) -> None:
    done = ToolRunner().run(python(code), cwd=tmp_path, env=env, timeout=HANG_GUARD)
    assert done == run_tool(python(code), cwd=tmp_path, env=env, timeout=HANG_GUARD)


def test_a_program_that_cannot_start_is_a_failure(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="cannot start") as caught:
        ToolRunner().run([str(tmp_path / "no-such-tool")], cwd=tmp_path, env=None, timeout=HANG_GUARD)
    assert caught.type is ToolError


def test_a_run_past_its_time_is_a_failure_of_its_own_type_and_the_process_is_gone(
    tmp_path: Path, board: Switchboard
) -> None:
    with pytest.raises(ToolTimeoutError, match=r"did not finish within 0\.5 s"):
        ToolRunner(start=board.start).run(python(board.calling + WAIT), cwd=tmp_path, env=None, timeout=0.5)
    board.await_ends()


def test_a_stop_is_no_failure_and_no_time_out() -> None:
    """A caller that goes on after a failed run must not go on after a stop by the same ``except``."""
    assert issubclass(ToolTimeoutError, ToolError)
    assert issubclass(ToolStoppedError, ProcessError)
    assert not issubclass(ToolStoppedError, ToolError)


def test_a_stop_ends_the_runs_of_other_threads_and_lets_no_new_one_start(
    tmp_path: Path, board: Switchboard, pool: ThreadPoolExecutor
) -> None:
    runner = ToolRunner()
    argv = python(board.calling + WAIT)
    runs = [pool.submit(runner.run, argv, cwd=tmp_path, env=None, timeout=HANG_GUARD) for _ in range(2)]
    board.await_calls(2)
    runner.stop()
    board.await_ends()
    for run in runs:
        with pytest.raises(ToolStoppedError):
            run.result(HANG_GUARD)
    with pytest.raises(ToolStoppedError):
        runner.run(argv, cwd=tmp_path, env=None, timeout=HANG_GUARD)
    assert board.nobody_called()


def test_a_second_stop_and_one_without_any_run_do_nothing(tmp_path: Path) -> None:
    runner = ToolRunner()
    done = runner.run(python("print(1)"), cwd=tmp_path, env=None, timeout=HANG_GUARD)
    runner.stop()
    runner.stop()
    assert done.stdout == "1\n"


def test_a_stop_while_a_process_is_being_started_waits_for_it_and_ends_it(
    tmp_path: Path, pool: ThreadPoolExecutor
) -> None:
    starting, go_on = threading.Event(), threading.Event()
    made: list[subprocess.Popen[str]] = []

    def slowly(argv: Sequence[str], *, cwd: Path, env: EnvChange | None, stdin: int) -> subprocess.Popen[str]:
        starting.set()
        assert go_on.wait(HANG_GUARD)
        made.append(start_child(argv, cwd=cwd, env=env, stdin=stdin))
        return made[0]

    runner = ToolRunner(start=slowly)
    run = pool.submit(runner.run, python("0" + WAIT), cwd=tmp_path, env=None, timeout=HANG_GUARD)
    assert starting.wait(HANG_GUARD)
    stop = pool.submit(runner.stop)
    assert not wait([stop], 0.3).done
    go_on.set()
    stop.result(HANG_GUARD)
    assert made[0].returncode is not None
    with pytest.raises(ToolStoppedError):
        run.result(HANG_GUARD)


def test_the_result_of_a_process_that_ended_before_the_stop_stands(tmp_path: Path, pool: ThreadPoolExecutor) -> None:
    ended, go_on = threading.Event(), threading.Event()

    class Held(subprocess.Popen[str]):
        """Ends, and tells its run of it only when the test says so."""

        def communicate(self, input: str | None = None, timeout: float | None = None) -> tuple[str, str]:  # noqa: A002 - the name of the method it stands for
            said = super().communicate(input, timeout)
            ended.set()
            assert go_on.wait(HANG_GUARD)
            return said

    def held(argv: Sequence[str], *, cwd: Path, env: EnvChange | None, stdin: int) -> subprocess.Popen[str]:
        pipe = subprocess.PIPE
        return Held(argv, cwd=cwd, env=child_environment(env), stdin=stdin, stdout=pipe, stderr=pipe, encoding="utf-8")

    runner = ToolRunner(start=held)
    run: Future[CliResult] = pool.submit(
        runner.run, python("print('whole')"), cwd=tmp_path, env=None, timeout=HANG_GUARD
    )
    assert ended.wait(HANG_GUARD)
    runner.stop()
    go_on.set()
    assert run.result(HANG_GUARD).stdout == "whole\n"


@pytest.mark.os_posix
def test_a_process_that_does_not_end_when_asked_is_killed(
    tmp_path: Path, board: Switchboard, pool: ThreadPoolExecutor
) -> None:
    runner = ToolRunner(grace=0.2)
    deaf = f"import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); {board.calling}{WAIT}"
    run = pool.submit(runner.run, python(deaf), cwd=tmp_path, env=None, timeout=HANG_GUARD)
    board.await_calls(1)
    began = time.monotonic()
    runner.stop()
    assert time.monotonic() - began < HANG_GUARD
    board.await_ends()
    with pytest.raises(ToolStoppedError):
        run.result(HANG_GUARD)


def test_an_interrupt_during_the_short_wait_still_ends_every_process(tmp_path: Path, pool: ThreadPoolExecutor) -> None:
    waiting = threading.Event()

    class Interrupted(subprocess.Popen[str]):
        """Does not end when asked, and the wait for it is interrupted once."""

        def terminate(self) -> None:
            waiting.set()

        def wait(self, timeout: float | None = None) -> int:
            if waiting.is_set() and threading.current_thread() is threading.main_thread():
                waiting.clear()
                raise KeyboardInterrupt
            return super().wait(timeout)

    made: list[subprocess.Popen[str]] = []
    up = threading.Event()

    def interrupted(argv: Sequence[str], *, cwd: Path, env: EnvChange | None, stdin: int) -> subprocess.Popen[str]:
        pipe = subprocess.PIPE
        made.append(
            Interrupted(
                argv, cwd=cwd, env=child_environment(env), stdin=stdin, stdout=pipe, stderr=pipe, encoding="utf-8"
            )
        )
        up.set()
        return made[0]

    runner = ToolRunner(start=interrupted)
    run = pool.submit(runner.run, python("0" + WAIT), cwd=tmp_path, env=None, timeout=HANG_GUARD)
    assert up.wait(HANG_GUARD)
    with pytest.raises(KeyboardInterrupt):
        runner.stop()
    assert made[0].returncode is not None
    with pytest.raises(ToolStoppedError):
        run.result(HANG_GUARD)


def test_an_interrupt_in_the_thread_of_a_run_ends_its_process(tmp_path: Path) -> None:
    made: list[subprocess.Popen[str]] = []

    class Interrupted(subprocess.Popen[str]):
        def communicate(self, input: str | None = None, timeout: float | None = None) -> NoReturn:  # noqa: A002 - the name of the method it stands for
            raise KeyboardInterrupt

    def interrupted(argv: Sequence[str], *, cwd: Path, env: EnvChange | None, stdin: int) -> subprocess.Popen[str]:
        pipe = subprocess.PIPE
        made.append(
            Interrupted(
                argv, cwd=cwd, env=child_environment(env), stdin=stdin, stdout=pipe, stderr=pipe, encoding="utf-8"
            )
        )
        return made[0]

    with pytest.raises(KeyboardInterrupt):
        ToolRunner(start=interrupted).run(python("0" + WAIT), cwd=tmp_path, env=None, timeout=HANG_GUARD)
    assert made[0].returncode is not None


def test_an_error_in_the_block_of_a_runner_ends_its_processes(
    tmp_path: Path, board: Switchboard, pool: ThreadPoolExecutor
) -> None:
    def fail() -> NoReturn:
        raise LookupError("the caller's own")

    runs: list[Future[CliResult]] = []
    with pytest.raises(LookupError), ToolRunner() as runner:
        argv = python(board.calling + WAIT)
        runs.append(pool.submit(runner.run, argv, cwd=tmp_path, env=None, timeout=HANG_GUARD))
        board.await_calls(1)
        fail()
    board.await_ends()
    with pytest.raises(ToolStoppedError):
        runs[0].result(HANG_GUARD)


@pytest.mark.os_posix
def test_an_interrupt_at_the_terminal_does_not_reach_the_children(tmp_path: Path) -> None:
    """It would end one as if it had failed, before the caller has stopped anything."""
    leads = python("import os; print(os.getpgid(0) == os.getpid())")
    done = ToolRunner().run(leads, cwd=tmp_path, env=None, timeout=HANG_GUARD)
    assert done.stdout == "True\n"


def test_the_child_s_input_ends_when_the_process_that_started_it_is_killed(tmp_path: Path, board: Switchboard) -> None:
    """The one sign a child has of it, on every system."""
    child = python(f"{board.calling}; import os; os.read(0, 1)")
    parent = (
        "import json, pathlib, sys\n"
        "from kicad_skill.adapters.kicad_cli.runner import ToolRunner\n"
        "ToolRunner().run(json.loads(sys.argv[1]), cwd=pathlib.Path(sys.argv[2]), env=None, timeout=600)\n"
    )
    # its own input stays open here, so a child that merely inherited that one would wait on
    with subprocess.Popen([*python(parent), json.dumps(child), str(tmp_path)], stdin=subprocess.PIPE) as running:  # noqa: S603 - as above
        try:
            board.await_calls(1)
        finally:
            running.kill()
        board.await_ends()
