"""Reading single values out of a KiCad JSON text (a ``.kicad_pro``) whose shape nothing guarantees.

A value that is missing, or of another kind than asked for, is read as not set: the project file belongs to KiCad, and
every reader here has a default for what it does not say.
"""

from __future__ import annotations

import json
from typing import cast

__all__ = ["json_at", "json_items", "json_number", "json_objects"]


def json_at(text: str | None, *keys: str) -> object:
    """The value under ``keys``, one object inside the other, in the JSON ``text``; ``None`` where there is none.

    Example:
        >>> json_at('{"a": {"b": 2}}', "a", "b"), json_at("no json", "a"), json_at(None, "a")
        (2, None, None)
    """
    try:
        value: object = json.loads(text or "{}")
    except ValueError:
        return None
    for key in keys:
        value = json_items(value).get(key)
    return value


def json_items(value: object) -> dict[str, object]:
    """``value`` when it is a JSON object, else an empty one."""
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def json_objects(value: object) -> list[dict[str, object]]:
    """The objects in ``value`` when it is a JSON array, what else it holds left out."""
    return [json_items(item) for item in cast("list[object]", value) if item] if isinstance(value, list) else []


def json_number(value: object) -> float | None:
    """``value`` when it is a JSON number (true and false are none), else ``None``."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
