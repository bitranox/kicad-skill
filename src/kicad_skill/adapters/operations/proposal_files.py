"""What every review's proposal folder shares, board or schematic: its file names, input hashes and capped reads.

A review leaves a folder ``<stem>.review-<YYYYmmdd-HHMMSS>/`` beside the design it reviewed
(:func:`proposal_folder`) with the change list (:data:`PROPOSAL_CHANGES`) and the report (:data:`PROPOSAL_REPORT`,
written last); a trimmed list judged again is stored in :data:`REJUDGED_FOLDER` with its record
(:data:`REJUDGED_RECORD`, written last). The report names every file the review read (:class:`InputFile`) by its
SHA-256 (:func:`file_sha256`), so applying refuses a design that changed since. The JSON files are read as untrusted
input, each behind a byte cap checked as it is read (:func:`read_capped_json`).

This module imports only the standard library, pydantic and ``adapters.input_files``, so the schematic review
reads and writes its proposal without loading what the board review's own module (``proposal``) pulls in: the
router, the renderer and the board geometry.
"""

from __future__ import annotations

import hashlib
import shutil
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel, Field

from kicad_skill.adapters.input_files import InputError, capped_bytes, parsed_json

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path, PurePath

__all__ = [
    "MAX_INPUT_NAME",
    "PROPOSAL_CHANGES",
    "PROPOSAL_REPORT",
    "REJUDGED_FOLDER",
    "REJUDGED_RECORD",
    "SHA256_PATTERN",
    "CappedJson",
    "InputFile",
    "drop_rejudged_folder",
    "file_sha256",
    "input_name",
    "proposal_folder",
    "read_capped_json",
]

#: The change list's file name in a proposal folder.
PROPOSAL_CHANGES = "changes.json"

#: The report's file name in a proposal folder; written last, so a folder without it is incomplete.
PROPOSAL_REPORT = "report.json"

#: The subfolder holding a trimmed list's re-judged result and its record.
REJUDGED_FOLDER = "rejudged"

#: The re-judge's record in :data:`REJUDGED_FOLDER`; written last, so a subfolder without it holds nothing stored.
REJUDGED_RECORD = "rejudged.json"

#: The longest name a report gives an input file, in characters.
MAX_INPUT_NAME = 4096

#: A SHA-256 as a report holds it: 64 lower-case hex digits.
SHA256_PATTERN = r"^[0-9a-f]{64}$"

#: Bytes hashed per read: a large file is hashed in pieces, never held whole.
_CHUNK = 1 << 20


class InputFile(BaseModel, frozen=True, extra="forbid"):
    """One file the review read, as it was when the review started.

    Attributes:
        name: the file, relative to the design's folder when it lies there or below (with ``/``), else absolute.
        sha256: its content's SHA-256, lower-case hex.
    """

    name: str = Field(min_length=1, max_length=MAX_INPUT_NAME)
    sha256: str = Field(pattern=SHA256_PATTERN)


def proposal_folder(design: Path, now: datetime) -> Path:
    """Create the empty proposal folder ``<stem>.review-<YYYYmmdd-HHMMSS>`` beside ``design``, named for ``now``.

    The folder is created here, not later, so a review that cannot have one is refused before its agent runs, and
    two reviews of one design can never share one: the second to start in the same second is refused.

    Raises:
        InputError: the folder exists already, or cannot be created (the design's folder is not writable).
    """
    folder = design.with_name(f"{design.stem}.review-{now:%Y%m%d-%H%M%S}")
    try:
        folder.mkdir()
    except FileExistsError:
        raise InputError(f"{folder} exists already: another review started in the same second") from None
    except OSError as error:
        raise InputError(f"cannot create the proposal folder {folder}: {error.strerror}") from None
    return folder


def input_name(path: PurePath, design_dir: PurePath) -> str:
    """How a report names an input file: relative to ``design_dir`` (with ``/``) when it lies there or below.

    Example:
        >>> from pathlib import PurePosixPath as P
        >>> input_name(P("/p/b/x.kicad_pcb"), P("/p/b")), input_name(P("/r/roles.toml"), P("/p/b"))
        ('x.kicad_pcb', '/r/roles.toml')
    """
    try:
        return path.relative_to(design_dir).as_posix()
    except ValueError:
        return str(path)


def file_sha256(path: Path) -> str:
    """The SHA-256 of the file ``path``, read a piece at a time so a large file is never held whole.

    Raises:
        OSError: ``path`` is not a regular file (a missing one, a folder, a device or a pipe), or cannot be read.
    """
    if not path.is_file():
        raise FileNotFoundError(f"{path} is not a regular file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while piece := stream.read(_CHUNK):
            digest.update(piece)
    return digest.hexdigest()


def drop_rejudged_folder(folder: Path) -> None:
    """Remove the re-judge stored in the proposal ``folder``, if one is.

    Raises:
        OSError: it could not be removed.
    """
    try:
        shutil.rmtree(folder / REJUDGED_FOLDER)
    except FileNotFoundError:
        return


class CappedJson(NamedTuple):
    """A JSON file read under its cap: its bytes, and the value they hold."""

    raw: bytes
    value: object


def read_capped_json(path: Path, cap: int) -> CappedJson:
    """The bytes of the JSON file ``path`` and what they hold; no more than ``cap + 1`` bytes are ever read.

    The bytes are read by :func:`~kicad_skill.adapters.input_files.capped_bytes`, the read every capped JSON file
    goes through: a file larger than the cap by its size is refused before it is read, the read asks for one byte
    more than the open file's size (Python sets aside the whole amount a read asks for before it reads, so asking
    for the cap would take the cap's memory for a small file), and a file that grew in between is refused rather
    than read cut.

    Raises:
        InputError: the file is missing, not a regular file or unreadable, larger than ``cap`` bytes, grew while it
            was read, holds more values than any file a review writes, nests too deep, or is not UTF-8 or not JSON
            (:func:`~kicad_skill.adapters.input_files.parsed_json`).
    """
    if not path.is_file():
        raise InputError(f"{path} is missing or not a regular file")
    try:
        with path.open("rb") as stream:
            raw = capped_bytes(stream, source=path, max_bytes=cap)
    except OSError as error:
        raise InputError(f"cannot read {path}: {error.strerror}") from None
    return CappedJson(raw, parsed_json(raw, source=path))
