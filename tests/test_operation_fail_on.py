"""Which violations make a check's answer no: errors only, or errors and warnings, never the rest."""

from __future__ import annotations

import pytest

from kicad_skill.adapters.operations.checks import failing_count
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.check import DrcReport, Severity, Violation

REPORT = DrcReport(
    violations=tuple(Violation(type="t", severity=s) for s in (Severity.ERROR, Severity.WARNING, Severity.WARNING)),
    unconnected_items=(Violation(type="u", severity=Severity.ERROR),),
    schematic_parity=tuple(
        Violation(type="p", severity=s) for s in (Severity.EXCLUSION, Severity.INFO, Severity.IGNORE)
    ),
)


def test_fail_on_error_counts_errors_from_every_list() -> None:
    assert failing_count(REPORT, Severity.ERROR) == 2


def test_fail_on_warning_adds_the_warnings() -> None:
    assert failing_count(REPORT, Severity.WARNING) == 4


@pytest.mark.parametrize("severity", [Severity.INFO, Severity.EXCLUSION, Severity.IGNORE, Severity.DEBUG])
def test_any_other_bar_is_refused(severity: Severity) -> None:
    with pytest.raises(InputError, match="error or warning"):
        failing_count(REPORT, severity)
