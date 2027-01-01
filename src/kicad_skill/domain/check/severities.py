"""The DRC severities of a board's project, where one would hide what a command has to judge.

KiCad leaves a finding whose severity is ``ignore`` out of its report altogether, ``--severity-all`` or not. A command
that reads the open links to tell whether its own copper connects would then find nothing open on any board.

Example:
    >>> ignoring = '{"board": {"design_settings": {"rule_severities": {"unconnected_items": "ignore"}}}}'
    >>> json.loads(with_open_links_reported(ignoring))
    {'board': {'design_settings': {'rule_severities': {'unconnected_items': 'error'}}}}
"""

from __future__ import annotations

import json
from typing import cast

__all__ = ["with_open_links_reported"]

_SEVERITIES_PATH = ("board", "design_settings", "rule_severities")
_OPEN_LINKS = "unconnected_items"


def with_open_links_reported(project: str) -> str:
    """The ``.kicad_pro`` text ``project`` with open links an error where it ignores them.

    Any other text comes back as it is, one that is no readable project too: KiCad then takes its defaults, which
    report open links.
    """
    try:
        data: object = json.loads(project)
    except ValueError:
        return project
    level = data
    for key in _SEVERITIES_PATH:
        level = cast("dict[str, object]", level).get(key) if isinstance(level, dict) else None
    if not isinstance(level, dict):
        return project
    severities = cast("dict[str, object]", level)
    if severities.get(_OPEN_LINKS) != "ignore":
        return project
    severities[_OPEN_LINKS] = "error"
    return json.dumps(data, indent=2) + "\n"
