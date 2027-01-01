"""Files a caller passes, checked before anything reads them: the path's kind, then the JSON's size, values and model.

The CLI and the MCP server take paths from outside (a shell, an MCP client), and a generator reads the change list
beside its sheets, so neither may hand kicad-cli a file that is not the KiCad file the operation expects, nor parse
a JSON file whose size nobody bounded. This module imports nothing but the standard library and pydantic, so a
low-level adapter (``kicad_files``) reads its JSON with the same caps the operations use without importing
``adapters.operations``, whose package imports ``kicad_files.schematic_files`` and would close an import cycle.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import IO, TypeVar

from pydantic import BaseModel, ValidationError

__all__ = [
    "MAX_JSON_DEPTH",
    "MAX_JSON_INT_DIGITS",
    "MAX_JSON_VALUES",
    "MAX_SHOWN_PROBLEMS",
    "InputError",
    "capped_bytes",
    "capped_json",
    "existing_file",
    "output_file",
    "parsed_json",
    "validated",
]

_Model = TypeVar("_Model", bound=BaseModel)

#: The most JSON values (arrays, objects and their elements) a file read here may hold. The longest change list a
#: review writes holds about 57,000 (32 calls of 256 moves, each move an object of four members and a shift list);
#: a moves file or a report holds far fewer. They are counted on the raw bytes before anything is parsed, because a
#: byte cap bounds the bytes alone: two bytes of ``{}`` parse to an object of tens of bytes, and each object that
#: does not fit its model costs a problem of a few hundred bytes more, so a 4 MiB list once took 1.6 GB to refuse.
MAX_JSON_VALUES = 1 << 16

#: The most arrays and objects a file read here may hold inside one another. A change list, the deepest of them, nests
#: fewer than ten. Python's own limit is no bound: since 3.14 the decoder nests as deep as the thread's stack reaches,
#: so under an unlimited stack it reads a list nested as deep as :data:`MAX_JSON_VALUES` allows.
MAX_JSON_DEPTH = 64

#: The most digits an integer in a file read here may have: CPython's default ``int_max_str_digits``, set here so
#: every interpreter refuses the same literal whatever its own limit (a Python 3.10 before 3.10.7 has none, and
#: ``PYTHONINTMAXSTRDIGITS=0`` lifts it). No number a review or a moves file holds comes near it.
MAX_JSON_INT_DIGITS = 4300

#: The most problems a refusal names; the rest are counted.
MAX_SHOWN_PROBLEMS = 10

#: A JSON string, skipped whole (its brackets and commas are text); a lone quote, which opens a string that never
#: ends, so the count stops there and the parse refuses it; or an opening bracket or a comma, each of which opens a
#: value, or a closing bracket.
_JSON_TOKEN = re.compile(rb'"[^"\\]*(?:\\.[^"\\]*)*"|"|[\[{,\]}]')


class InputError(ValueError):
    """A path the caller passed is missing or not the kind of file the operation needs."""


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def existing_file(path: str | Path, *, suffixes: tuple[str, ...], role: str) -> Path:
    """``path`` resolved, refused unless it ends in one of ``suffixes`` and is an existing file.

    Args:
        path: what the caller passed.
        suffixes: the accepted file kinds, such as ``(".kicad_sch",)``.
        role: what the file is for, used in the refusal (``schematic``, ``board``).

    Raises:
        InputError: the suffix is not one of ``suffixes``, or no such file exists.

    Example:
        >>> existing_file("notes.txt", suffixes=(".kicad_pcb",), role="board")
        Traceback (most recent call last):
        ...
        kicad_skill.adapters.input_files.InputError: board must be a .kicad_pcb file, got notes.txt
    """
    resolved = _resolved(path)
    if resolved.suffix not in suffixes:
        raise InputError(f"{role} must be a {' or '.join(suffixes)} file, got {resolved.name}")
    if not resolved.is_file():
        raise InputError(f"{role} {resolved} does not exist")
    return resolved


def output_file(path: str | Path, *, role: str) -> Path:
    """``path`` resolved as a file to write; its folder must exist and it must not be a folder.

    Raises:
        InputError: the folder does not exist, or the path is a folder.
    """
    resolved = _resolved(path)
    if resolved.is_dir():
        raise InputError(f"{role} {resolved} is a folder, not a file")
    if not resolved.parent.is_dir():
        raise InputError(f"{role} {resolved}: folder {resolved.parent} does not exist")
    return resolved


def capped_bytes(stream: IO[bytes], *, source: Path, max_bytes: int) -> bytes:
    """The bytes of the open file ``stream`` (``source``); never more than ``max_bytes + 1`` bytes are read.

    The size is taken from the open file and the read asks for one byte more than it: a file that grew in between
    (another process writing it, or a procfs file, whose size reads as 0) is refused rather than read past its size,
    and the read buffer is the file's size, not the cap.

    Raises:
        InputError: the file is larger than ``max_bytes``, or grew while it was read.
    """
    size = os.fstat(stream.fileno()).st_size
    if size > max_bytes:
        raise InputError(f"{source} is larger than {max_bytes} bytes")
    raw = stream.read(size + 1)
    if len(raw) > size:
        raise InputError(f"{source} grew while it was read")
    return raw


def capped_json(path: str | Path, *, role: str, max_bytes: int) -> tuple[Path, object]:
    """The JSON a ``.json`` file holds, and the file; never more than ``max_bytes + 1`` bytes are read.

    The bytes are read by :func:`capped_bytes`.

    Raises:
        InputError: the file is missing or not a ``.json``, larger than ``max_bytes``, grew while it was read, or
            is not JSON within the caps of :func:`parsed_json`.
    """
    source = existing_file(path, suffixes=(".json",), role=role)
    with source.open("rb") as stream:
        raw = capped_bytes(stream, source=source, max_bytes=max_bytes)
    return source, parsed_json(raw, source=source)


def parsed_json(raw: bytes, *, source: Path) -> object:
    """What the JSON ``raw``, read from ``source``, holds; its values and nesting counted before it is parsed.

    Raises:
        InputError: ``raw`` holds more than :data:`MAX_JSON_VALUES` values (the count stops there, so the rest is
            never looked at), nests deeper than :data:`MAX_JSON_DEPTH`, holds an integer of more than
            :data:`MAX_JSON_INT_DIGITS` digits, or is not UTF-8 or not JSON.
    """
    _check_shape(raw, source=source)
    try:
        return json.loads(raw.decode("utf-8"), parse_int=_bounded_int)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InputError(f"{source} is not JSON: {error}") from None
    except _LongIntegerError:
        raise InputError(f"{source} holds an integer of more than {MAX_JSON_INT_DIGITS} digits") from None


def _check_shape(raw: bytes, *, source: Path) -> None:
    """Refuse JSON of too many values or too deep a nesting from its brackets and commas, parsing nothing.

    Raises:
        InputError: ``raw`` holds more than :data:`MAX_JSON_VALUES` values or nests deeper than
            :data:`MAX_JSON_DEPTH`.
    """
    values, depth, deepest = 1, 0, 0
    for found in _JSON_TOKEN.finditer(raw):
        token = found.group()
        if token == b'"':
            break
        if token in (b"]", b"}"):
            depth -= 1
        elif len(token) == 1:
            values += 1
            if values > MAX_JSON_VALUES:
                raise InputError(f"{source} holds more than {MAX_JSON_VALUES} JSON values")
            depth += token != b","
            deepest = max(deepest, depth)
    if deepest > MAX_JSON_DEPTH:
        raise InputError(f"{source} nests deeper than {MAX_JSON_DEPTH} levels of JSON")


class _LongIntegerError(ValueError):
    """An integer literal longer than :data:`MAX_JSON_INT_DIGITS` digits."""


def _bounded_int(literal: str) -> int:
    """A JSON integer literal as an int, refused past :data:`MAX_JSON_INT_DIGITS` digits before it is converted.

    Raises:
        _LongIntegerError: the literal has more digits than that.
    """
    if len(literal.lstrip("-")) > MAX_JSON_INT_DIGITS:
        raise _LongIntegerError(literal[:16])
    return int(literal)


def validated(model: type[_Model], data: object, *, source: Path | str) -> _Model:
    """``data`` as ``model``.

    Raises:
        InputError: ``data`` does not fit ``model``: one ``field: reason`` per problem, ``source`` named; past
            :data:`MAX_SHOWN_PROBLEMS` the rest are counted.
    """
    try:
        return model.model_validate(data)
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
            for e in error.errors(include_url=False, include_input=False)[:MAX_SHOWN_PROBLEMS]
        ]
        if (rest := error.error_count() - len(problems)) > 0:
            problems.append(f"and {rest} more")
        raise InputError(f"{source}: {'; '.join(problems)}") from None
