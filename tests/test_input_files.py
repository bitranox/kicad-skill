"""The capped read every caller-passed JSON file goes through: a file that grows while it is read is refused.

The file here is a real file in ``tmp_path``; what makes it grow is a second handle appending to it after the reader
took its size, which is what another process writing the file at that moment does. Nothing of kicad_skill is
patched: the open file is handed to :func:`capped_bytes`, the read every capped JSON reader makes.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError, capped_bytes, capped_json

if TYPE_CHECKING:
    from pathlib import Path


class _GrowsWhenRead(io.FileIO):
    """A real file another writer appends one byte to after its size was taken, just before it is read."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, "rb")
        self.path = path

    def read(self, size: int | None = -1, /) -> bytes:
        with self.path.open("ab") as writer:
            writer.write(b" ")
        return super().read(size) or b""


def _attempt(path: Path, *, grows: bool, max_bytes: int = 1024) -> bytes | Exception:
    """What the capped read of ``path`` returns or raises; a growing file when ``grows``."""
    stream = _GrowsWhenRead(path) if grows else io.FileIO(path, "rb")
    with stream:
        try:
            return capped_bytes(stream, source=path, max_bytes=max_bytes)
        except InputError as refused:
            return refused


def test_a_file_that_grows_after_its_size_was_taken_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_bytes(b'{"changes": []}')
    outcome = _attempt(path, grows=True)
    assert isinstance(outcome, InputError), outcome
    assert str(outcome) == f"{path} grew while it was read"
    assert path.read_bytes() == b'{"changes": []} '  # the growth really happened on disk


def test_a_file_that_does_not_grow_is_read_whole(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_bytes(b'{"changes": []}')
    assert _attempt(path, grows=False) == b'{"changes": []}'


def test_a_file_over_the_cap_is_refused_before_it_is_read(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_bytes(b"[" + b" " * 20 + b"]")
    outcome = _attempt(path, grows=True, max_bytes=21)
    assert isinstance(outcome, InputError), outcome
    assert str(outcome) == f"{path} is larger than 21 bytes"
    assert path.stat().st_size == 22  # refused by its size: the read that grows the file never ran


def test_a_file_at_the_cap_is_read(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_bytes(b"[" + b" " * 19 + b"]")
    assert _attempt(path, grows=False, max_bytes=21) == b"[" + b" " * 19 + b"]"


def test_capped_json_reads_through_the_capped_read(tmp_path: Path) -> None:
    path = (tmp_path / "list.json").resolve()
    path.write_bytes(b'{"changes": []}')
    assert capped_json(path, role="change list", max_bytes=15) == (path, {"changes": []})
    try:
        capped_json(path, role="change list", max_bytes=14)
    except InputError as refused:
        assert str(refused) == f"{path} is larger than 14 bytes"
    else:
        raise AssertionError("a file one byte over the cap was read")
