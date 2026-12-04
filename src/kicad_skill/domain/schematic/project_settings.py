"""The schematic settings a design's ``.kicad_pro`` carries for the builder: the label offset ratio.

KiCad keeps a label's text a fraction of the text size clear of its connection point: above
the wire for a local label, past the flag for a hierarchical one. The fraction is the project's
"label offset ratio" (``schematic.drawing.text_offset_ratio``). At KiCad's default 0.15 the gap
behind a hierarchical label's flag is 0.19 mm, and ``AIN_SEL`` behind its flag reads as
``DAIN_SEL``; at 0.5 it is 0.64 mm. One setting moves both kinds of label, so a local label's
text also stands higher off its wire, and stacked local labels need lines 5.08 mm apart (lint
``label-spacing``). KiCad reads the setting from the ``.kicad_pro`` named like the schematic it
opens, and falls back to 0.15 without one, so the builder writes it with every sheet.

KiCad writes the project file as two-space JSON with a final newline and raw UTF-8, which
:func:`project_text` reproduces, so a project KiCad wrote changes only in the one setting.
"""

from __future__ import annotations

import json
from typing import cast

__all__ = ["LABEL_OFFSET_RATIO", "PROJECT_VERSION", "project_text"]

LABEL_OFFSET_RATIO = 0.5  # of the text size: a hierarchical label's text clears its flag by 0.64 mm
PROJECT_VERSION = 3  # the project file version KiCad 9 and 10 write in "meta"


def project_text(existing: str | None, *, name: str) -> str:
    """The text of the project file ``name`` with the builder's label offset ratio set.

    Args:
        existing: the file's current text, or None when there is none yet; then a minimal
            project holding only its name and the ratio is returned, which KiCad fills with its
            defaults when it opens it.
        name: the project file's name (``board.kicad_pro``), for its ``meta`` block and errors.

    Returns:
        ``existing`` itself when it already holds the ratio (whatever its layout), else the
        project re-serialised the way KiCad writes it, every other setting kept.

    Raises:
        ValueError: ``existing`` is not JSON, or its ``schematic`` or ``schematic.drawing``
            is not an object; it is left for a person to look at, never overwritten.

    Example:
        >>> import json
        >>> json.loads(project_text(None, name="b.kicad_pro"))["schematic"]
        {'drawing': {'text_offset_ratio': 0.5}}
    """
    if existing is None:
        data: dict[str, object] = {"meta": {"filename": name, "version": PROJECT_VERSION}}
    else:
        data = _parsed(existing, name)
    drawing = _object(_object(data, "schematic", name), "drawing", name)
    if existing is not None and drawing.get("text_offset_ratio") == LABEL_OFFSET_RATIO:
        return existing
    drawing["text_offset_ratio"] = LABEL_OFFSET_RATIO
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _parsed(text: str, name: str) -> dict[str, object]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} is not a KiCad project file (not JSON: {exc.msg})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{name} is not a KiCad project file (not a JSON object)")
    return cast("dict[str, object]", data)  # JSON object keys are always strings


def _object(parent: dict[str, object], field: str, name: str) -> dict[str, object]:
    """``parent[field]``, created empty when missing; refused when it is not an object."""
    child = parent.setdefault(field, {})
    if not isinstance(child, dict):
        raise ValueError(f"{name}: '{field}' is not an object, so it is not a KiCad project file")
    return cast("dict[str, object]", child)  # JSON object keys are always strings
