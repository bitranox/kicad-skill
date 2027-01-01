"""The DRC severities of a ``.kicad_pro`` that hide what a command has to see."""

from __future__ import annotations

import json

import pytest

from kicad_skill.domain.check.severities import with_open_links_reported

pytestmark = pytest.mark.os_agnostic


def _project(severities: object) -> str:
    return json.dumps({"board": {"design_settings": {"rule_severities": severities}}, "meta": {"version": 3}})


def test_ignored_open_links_are_reported_and_nothing_else_changes() -> None:
    given = with_open_links_reported(_project({"unconnected_items": "ignore", "silk_overlap": "ignore"}))
    assert json.loads(given) == json.loads(_project({"unconnected_items": "error", "silk_overlap": "ignore"}))


@pytest.mark.parametrize(
    "project",
    [
        _project({"unconnected_items": "warning"}),
        _project({"unconnected_items": "error"}),
        _project({"silk_overlap": "ignore"}),
        _project([]),
        '{"board": {"design_settings": null}}',
        '{"board": []}',
        "[]",
        "{}",
        "",
        "not json",
    ],
)
def test_a_project_that_does_not_hide_them_keeps_its_text(project: str) -> None:
    assert with_open_links_reported(project) == project
