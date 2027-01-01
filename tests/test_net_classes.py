"""Which classes a net gets: read by the router's sizes and by the clearances of a move, which must not differ."""

from __future__ import annotations

import json

import pytest

from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.routing.steer import net_class_sizes


def _project(settings: dict[str, object]) -> str:
    classes = [{"name": "Default", "track_width": 0.2}, {"name": "High", "track_width": 2.0, "priority": 0}]
    return json.dumps({"net_settings": {"classes": classes, **settings}})


def _pattern(pattern: object) -> dict[str, object]:
    return {"netclass_patterns": [{"netclass": "High", "pattern": pattern}]}


@pytest.mark.parametrize(
    ("settings", "net", "width"),
    [
        (_pattern("V*"), "VIN", 2.0),
        (_pattern("V*"), "AVIN", 0.2),
        (_pattern("V?"), "VI", 2.0),
        (_pattern("V(IN|CC)"), "VCC", 2.0),
        (_pattern("+5V"), "+5V", 2.0),
        (_pattern("D[0]"), "D[0]", 2.0),
        (_pattern("vin"), "VIN", 0.2),
        (_pattern(None), "None", 0.2),
        ({"netclass_assignments": {"VIN": ["High"]}}, "VIN", 2.0),
        ({"netclass_assignments": {"VIN": "High"}}, "VIN", 2.0),
        ({"netclass_assignments": {"VIN": None}}, "VIN", 0.2),
        ({}, "VIN", 0.2),
    ],
    ids=[
        "star",
        "star not at the start",
        "question mark",
        "regular expression",
        "plus",
        "brackets in a name",
        "case",
        "no pattern",
        "a list of classes",
        "one class by name, as before KiCad 9",
        "no class",
        "nothing",
    ],
)
def test_the_router_and_the_moves_read_the_same_class_of_a_net(
    settings: dict[str, object], net: str, width: float
) -> None:
    project = _project(settings)
    assert (net_class_sizes(project, net).track, net_clearances(project).track_width(net)) == (width, width)
