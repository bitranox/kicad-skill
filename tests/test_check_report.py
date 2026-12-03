"""kicad-cli's JSON reports parse into typed results, whatever language the descriptions are in."""

from __future__ import annotations

import json

import pytest
from kicad_reports import DRC_JSON, ERC_JSON

from kicad_skill.check import (
    DrcReport,
    ParityStatus,
    ReportError,
    Severity,
    Violation,
    parse_drc_report,
    parse_erc_report,
    severity_counts,
)


def test_an_erc_report_holds_every_sheet_and_counts_its_violations_per_severity() -> None:
    report = parse_erc_report(ERC_JSON)
    assert [sheet.path for sheet in report.sheets][:2] == ["/", "/adc_frontend1/"]
    assert (report.errors, report.warnings) == (3, 2)
    assert report.counts()[Severity.EXCLUSION] == 0
    assert (report.source, report.kicad_version) == ("pwm_attiny_tht.kicad_sch", "10.0.8")
    assert report.coordinate_units == "mm"


def test_violations_are_found_by_kicads_untranslated_type_key() -> None:
    report = parse_erc_report(ERC_JSON)
    found = report.of_type("pin_not_connected")
    assert len(found) == 1
    assert found[0].severity is Severity.ERROR
    assert found[0].items[0].uuid
    assert found[0].items[0].pos is not None


def test_a_drc_report_keeps_rule_violations_unconnected_items_and_parity_apart() -> None:
    report = parse_drc_report(DRC_JSON, parity=ParityStatus.CHECKED)
    rules = ["clearance", "silk_overlap", "silk_over_copper", "silk_edge_clearance"]
    assert [v.type for v in report.violations] == rules
    assert report.unconnected_items == ()
    assert {v.type for v in report.schematic_parity} == {
        "footprint_symbol_mismatch",
        "footprint_symbol_field_mismatch",
        "net_conflict",
    }
    assert len(report.all_violations()) == 7
    assert (report.errors, report.warnings, report.parity) == (1, 6, ParityStatus.CHECKED)


def test_a_drc_clearance_names_both_items_by_uuid() -> None:
    clearance = parse_drc_report(DRC_JSON).of_type("clearance")[0]
    assert len(clearance.items) == 2
    assert all(len(item.uuid) == 36 for item in clearance.items)


def test_parity_defaults_to_not_requested_and_is_never_read_from_the_json() -> None:
    planted = json.loads(DRC_JSON) | {"parity": "checked"}
    assert parse_drc_report(json.dumps(planted)).parity is ParityStatus.NOT_REQUESTED


def test_a_field_a_later_kicad_adds_is_ignored() -> None:
    later = json.loads(ERC_JSON) | {"new_field": [1, 2]}
    later["sheets"][0]["violations"][0]["excluded"] = False
    assert parse_erc_report(json.dumps(later)).warnings == 2


def test_an_unknown_severity_is_refused_rather_than_counted_wrongly() -> None:
    odd = json.loads(DRC_JSON)
    odd["violations"][0]["severity"] = "critical"
    with pytest.raises(ReportError, match=r"violations\.0\.severity"):
        parse_drc_report(json.dumps(odd))


@pytest.mark.parametrize("text", ["", "not json", '{"sheets": "nope"}', "[]"])
def test_text_that_is_no_report_is_refused(text: str) -> None:
    with pytest.raises(ReportError, match="not a KiCad ERC report"):
        parse_erc_report(text)


def test_a_drc_shape_error_names_the_drc() -> None:
    with pytest.raises(ReportError, match="not a KiCad DRC report"):
        parse_drc_report('{"violations": [{"type": "x"}]}')


def test_severity_counts_list_every_severity() -> None:
    counts = severity_counts([Violation(type="a", severity=Severity.INFO)])
    assert set(counts) == set(Severity)
    assert counts[Severity.INFO] == 1
    assert sum(counts.values()) == 1


def test_an_empty_report_has_nothing_to_count() -> None:
    assert DrcReport().counts() == dict.fromkeys(Severity, 0)
