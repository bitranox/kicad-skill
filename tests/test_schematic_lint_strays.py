"""field-distance and power-near-body on hand-made sheet geometry: which distance fires, and which message says why."""

from __future__ import annotations

from kicad_skill.domain.schematic.lint import (
    FIELD_DISTANCE,
    POWER_CLEARANCE,
    FieldView,
    PartView,
    PinView,
    PowerView,
    SheetGeometry,
    box_gap,
    field_box,
    field_strays,
    lint_sheet,
)

BODY = (0.0, 0.0, 10.16, 10.16)


def _part(ref: str, outline: tuple[float, float, float, float] | None, *fields: FieldView) -> PartView:
    return PartView(ref, 1, outline, (), fields)


def _flag(outline: tuple[float, float, float, float]) -> PowerView:
    value = FieldView("PWR_FLAG", (outline[0], outline[1] - 2.54), "")
    return PowerView("PWR_FLAG", (outline[0], outline[3]), 0, outline, value, points_down=False, flag=True)


def test_text_beside_its_body_is_clean() -> None:
    near = FieldView("U1", (10.16, -1.905), "left")  # above the top-right corner, as place_fields sets it
    assert field_strays(_part("U1", BODY, near), ()) == []


def test_text_past_the_limit_from_its_body_says_how_far_and_what_to_keep() -> None:
    far = FieldView("U1", (10.16, 19.05), "left")
    gap = box_gap(field_box(far), BODY)
    assert gap > FIELD_DISTANCE
    (stray,) = field_strays(_part("U1", BODY, far), ())
    assert stray.field == far
    assert stray.items == ("U1",)
    assert stray.message == (
        f"U1 text 'U1' at (10.16, 19.05) stands {round(gap, 2):g} mm from its body; keep it within 5.08 mm, "
        "beside the body"
    )


def test_text_at_the_limit_is_clean() -> None:
    probe = FieldView("U1", (10.16, 0.0), "left")
    box = field_box(probe)
    limit = FieldView("U1", (10.16, round(10.16 + FIELD_DISTANCE + (probe.at[1] - box[1]), 3)), "left")
    assert box_gap(field_box(limit), BODY) <= FIELD_DISTANCE + 0.01
    assert field_strays(_part("U1", BODY, limit), ()) == []


def test_text_just_past_the_limit_is_reported() -> None:
    probe = FieldView("U1", (10.16, 0.0), "left")
    rise = probe.at[1] - field_box(probe)[1]  # the box's top lies this far above its anchor
    past = FieldView("U1", (10.16, round(10.16 + FIELD_DISTANCE + 0.635 + rise, 3)), "left")
    assert [s.items for s in field_strays(_part("U1", BODY, past), ())] == [("U1",)]


def test_text_nearer_another_body_than_its_own_names_both_parts() -> None:
    text = FieldView("74AHCT1G125", (10.16, 13.97), "left")  # 3.2 mm under U1: close enough on its own
    other = _part("D8", (12.7, 15.24, 15.24, 20.32))  # but D8 is nearer still
    strays = field_strays(_part("U1", BODY, text), (other,))
    assert [s.items for s in strays] == [("U1", "D8")]
    stray = strays[0]
    assert stray.message.startswith("U1 text '74AHCT1G125' at (10.16, 13.97) stands nearer the body of D8 (")
    assert stray.message.endswith(" mm); move it next to U1")
    assert "keep it within" not in stray.message  # one sentence per direction, never both


def test_a_part_without_graphics_or_another_unit_of_its_part_gives_none() -> None:
    far = FieldView("J1", (10.16, 50.8), "left")
    assert field_strays(_part("J1", None, far), ()) == []
    text = FieldView("U1", (10.16, 13.97), "left")  # 3.2 mm under unit 1, nearer its own unit 2
    unit_2 = PartView("U1", 2, (12.7, 15.24, 15.24, 20.32), (), ())
    assert field_strays(_part("U1", BODY, text), (unit_2,)) == []  # another unit of one part is not "another part"


def test_lint_reports_each_stray_as_field_distance_at_the_text() -> None:
    far = FieldView("U1", (10.16, 19.05), "left")
    found = [f for f in lint_sheet(SheetGeometry(parts=(_part("U1", BODY, far),))) if f.rule == "field-distance"]
    assert [(f.severity, f.at, f.items) for f in found] == [("warning", (10.16, 19.05), ("U1",))]


def test_a_flag_closer_than_the_clearance_to_a_body_is_a_warning() -> None:
    flag = _flag((10.16 + 1.27, 2.54, 10.16 + 3.302, 5.08))  # its graphic 1.27 mm right of U1's body
    found = [
        f for f in lint_sheet(SheetGeometry(parts=(_part("U1", BODY),), powers=(flag,))) if f.rule == "power-near-body"
    ]
    assert [(f.message, f.items) for f in found] == [
        (
            "power flag at (11.43, 5.08) stands 1.27 mm from the body of U1; keep 2.54 mm clear, "
            "so it does not read as that part's",
            ("U1",),
        )
    ]


def test_a_flag_at_the_clearance_is_clean() -> None:
    flag = _flag((10.16 + POWER_CLEARANCE, 2.54, 10.16 + POWER_CLEARANCE + 2.032, 5.08))
    assert [
        f for f in lint_sheet(SheetGeometry(parts=(_part("U1", BODY),), powers=(flag,))) if f.rule == "power-near-body"
    ] == []


def test_a_power_symbol_close_to_a_body_is_named_by_its_net() -> None:
    value = FieldView("GND", (12.7, 8.89), "")
    ground = PowerView("GND", (12.7, 2.54), 0, (11.684, 2.54, 13.716, 5.08), value, points_down=True)
    found = [
        f
        for f in lint_sheet(SheetGeometry(parts=(_part("U1", BODY),), powers=(ground,)))
        if f.rule == "power-near-body"
    ]
    assert [f.message.split(" stands ")[0] for f in found] == ["power symbol GND at (12.7, 2.54)"]


def test_a_power_symbol_on_a_pin_of_the_part_it_crowds_is_one_finding_and_a_neighbour_still_counts() -> None:
    value = FieldView("GND", (12.7, 8.89), "")
    ground = PowerView("GND", (12.7, 2.54), 0, (11.684, 2.54, 13.716, 5.08), value, points_down=True)
    u1 = PartView("U1", 1, BODY, (PinView("U1", "1", (12.7, 2.54), (10.16, 2.54), "passive", "GND"),), ())
    u2 = _part("U2", (15.24, 0.0, 20.32, 10.16))  # 1.52 mm right of the symbol's graphic
    found = lint_sheet(SheetGeometry(parts=(u1, u2), powers=(ground,)))
    assert [f.items for f in found if f.rule == "power-near-body"] == [("U2",)]  # on U1's pin: not U1's too
    assert [f.rule for f in found if f.rule == "label-needs-wire"] == ["label-needs-wire"]  # where U1 counts it
