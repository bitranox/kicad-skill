"""A design's write applies the change list beside its root (or the one the environment names) and writes a receipt.

The designs are test_schematic_changes' chain (IN - R1 - MID - R2 - OUT on the root) and, for the plain write,
test_schematic_hierarchy's three-sheet divider, the design its KiCad oracle tests read back. Every list is a real
file, every variable is set with ``monkeypatch.setenv`` (the environment is the seam the judge uses); nothing of
kicad_skill is patched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tracemalloc
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import needs_library
from test_schematic_changes import R2_AT, TOP, chain, drawing, label, move
from test_schematic_hierarchy import draw_design

from kicad_skill import __init__conf__
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_files.drag_receipt import (
    MAX_DETAIL,
    MAX_RECEIPT_BYTES,
    RECEIPT,
    LintKeyData,
    read_receipt,
    receipt_of,
    write_receipt,
)
from kicad_skill.adapters.kicad_files.sheet_changes import BlockEntry, TurnEntry
from kicad_skill.domain.schematic.changes import (
    BlockChange,
    ChangedDesign,
    ChangeOutcome,
    ChangeStatus,
    LintKey,
    Refusal,
    SymbolTurn,
)
from kicad_skill.domain.schematic.geometry import GRID
from kicad_skill.domain.schematic.project_settings import project_text
from kicad_skill.schematic import (
    DESIGN_OUT_VARIABLE,
    SHEET_CHANGES,
    SHEET_CHANGES_VARIABLE,
    ChangeListError,
    DragReceipt,
    Schematic,
    Sheet,
    encode_sheet_changes,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.domain.schematic.changes import SheetChange
    from kicad_skill.schematic import Netlist, SymbolLibrary

pytestmark = needs_library

#: A move of R2 the pass refuses as wire-overlap: 20 grid steps right drags its wire back over the OUT wire.
REFUSED = move("R2", R2_AT, 20, 0)


def _list(folder: Path, changes: Sequence[SheetChange], name: str = SHEET_CHANGES) -> Path:
    path = folder / name
    path.write_bytes(encode_sheet_changes(changes))
    return path


def _hashes(folder: Path) -> dict[str, str]:
    """Every file in ``folder`` by name, with the SHA-256 of its bytes."""
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


def _receipt(folder: Path) -> DragReceipt:
    """The receipt in ``folder``, which must be there."""
    assert (folder / RECEIPT).is_file(), sorted(p.name for p in folder.iterdir())
    return read_receipt(folder / RECEIPT)


def _write(design: Schematic, root: Path) -> list[Path] | str:
    """What the write wrote, or the refusal of a stopped write: a test then fails on its assertion either way."""
    try:
        return design.write(root)
    except ChangeListError as stopped:
        return str(stopped)


def _r2(design_folder: Path) -> str:
    """The root sheet's text, to look for R2's position."""
    return (design_folder / TOP).read_text(encoding="utf-8")


def test_without_a_list_the_write_is_the_design_s_text_files_byte_for_byte_and_writes_no_receipt(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    design = Schematic(divider, library, project="hier")
    draw_design(design)
    written = design.write(tmp_path / "hier.kicad_sch")
    expected = {name: text.encode("utf-8") for name, text in design.text_files("hier.kicad_sch").items()}
    expected["hier.kicad_pro"] = project_text(None, name="hier.kicad_pro").encode("utf-8")
    assert {p.name: p.read_bytes() for p in sorted(tmp_path.iterdir())} == dict(sorted(expected.items()))
    assert [p.name for p in written] == ["hier.kicad_sch", "regulator.kicad_sch", "divider.kicad_sch"]


def test_the_list_beside_the_root_is_applied_and_the_receipt_written_beside_it(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    design = chain(library)
    _list(tmp_path, [move("R2", R2_AT, 2, 0)])
    written = design.write(tmp_path / TOP)
    assert [p.name for p in written] == [TOP]
    assert "(at 78.74 50.8 90)" in _r2(tmp_path)
    receipt = _receipt(tmp_path)
    assert [(e.index, e.entry.kind, e.reason) for e in receipt.applied] == [(0, "move", None)]
    assert (receipt.stale, receipt.refused, receipt.written) == ((), (), (TOP,))
    assert drawing(design) == drawing(chain(library)), "the caller's design is never changed"


def test_a_written_move_takes_a_flag_on_a_wire_of_its_own_along_with_the_pin(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    _list(tmp_path, [move("R3", (114.3, 76.2), 2, 2)])
    chain(library, "tags").write(tmp_path / TOP)
    assert [(e.index, e.entry.kind) for e in _receipt(tmp_path).applied] == [(0, "move")]
    text = _r2(tmp_path)
    assert '(lib_id "power:PWR_FLAG")\n\t\t(at 116.84 85.09 180)' in text
    assert "(xy 116.84 82.55)\n\t\t\t(xy 116.84 85.09)" in text  # its wire, straight below the moved pin


def test_the_list_the_environment_names_wins_over_the_one_beside_the_root(
    library: SymbolLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "elsewhere"
    other.mkdir()
    _list(tmp_path, [move("R2", R2_AT, 2, 0)])
    monkeypatch.setenv(SHEET_CHANGES_VARIABLE, str(_list(other, [move("R2", R2_AT, 0, 4)], name="mine.json")))
    chain(library).write(tmp_path / TOP)
    assert "(at 76.2 55.88 90)" in _r2(tmp_path)
    assert "(at 78.74 50.8 90)" not in _r2(tmp_path)


def test_a_judge_s_write_leaves_the_real_folder_untouched_and_writes_everything_into_its_own(
    library: SymbolLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, judged = tmp_path / "real", tmp_path / "judged"
    real.mkdir()
    judged.mkdir()
    chain(library).write(real / TOP)
    _list(real, [])
    erc = '{"erc": {"rule_severities": {"pin_not_connected": "ignore"}}}\n'
    (real / "top.kicad_pro").write_text(erc, encoding="utf-8")
    before = _hashes(real)
    monkeypatch.setenv(SHEET_CHANGES_VARIABLE, str(_list(tmp_path, [move("R2", R2_AT, 2, 0)], name="cand.json")))
    monkeypatch.setenv(DESIGN_OUT_VARIABLE, str(judged))
    written = chain(library).write(real / TOP)
    assert _hashes(real) == before
    assert written == [judged / TOP]
    assert sorted(p.name for p in judged.iterdir()) == [RECEIPT, "top.kicad_pro", TOP]
    assert '"pin_not_connected": "ignore"' in (judged / "top.kicad_pro").read_text(encoding="utf-8")
    assert "(at 78.74 50.8 90)" in _r2(judged)


def test_a_judge_s_write_without_a_list_still_writes_a_receipt(
    library: SymbolLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(DESIGN_OUT_VARIABLE, str(tmp_path))
    chain(library).write(tmp_path / "gone" / TOP)
    receipt = _receipt(tmp_path)
    assert (receipt.applied, receipt.stale, receipt.refused, receipt.written) == ((), (), (), (TOP,))


def test_the_receipt_holds_every_field(library: SymbolLibrary, tmp_path: Path) -> None:
    changes = [REFUSED, move("R9", R2_AT, 2, 0), move("R2", R2_AT, 12, 0), label("MID", (63.5, 50.8), 2, 0)]
    _list(tmp_path, changes)
    with pytest.raises(ChangeListError):
        chain(library).write(tmp_path / TOP)
    receipt = _receipt(tmp_path)
    assert receipt.protocol == 1
    assert receipt.kicad_skill == __init__conf__.version
    assert [(e.index, e.reason) for e in receipt.refused] == [(0, Refusal.WIRE_OVERLAP)]
    assert receipt.refused[0].detail
    assert [(e.index, e.reason, e.detail) for e in receipt.stale] == [(1, None, "R9 unit 1 is not on top.kicad_sch")]
    assert [(e.index, e.entry.kind, e.detail) for e in receipt.applied] == [(2, "move", ""), (3, "label", "")]
    assert receipt.applied[1].entry.model_dump(mode="json") == {
        "kind": "label", "sheet": TOP, "net": "MID", "from": [63.5, 50.8], "dx": 2.54, "dy": 0.0
    }  # fmt: skip
    assert (receipt.lint_before, receipt.lint_after) == (LintKeyData(errors=0, warnings=0, crossings=0),
                                                         LintKeyData(errors=3, warnings=1, crossings=0))  # fmt: skip
    assert receipt.written == ()


def test_a_refused_entry_stops_a_real_write_naming_it_and_writes_only_the_receipt(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    changes = _list(tmp_path, [label("MID", (63.5, 50.8), 2, 0), REFUSED])
    with pytest.raises(ChangeListError) as stopped:
        chain(library).write(tmp_path / TOP)
    assert sorted(p.name for p in tmp_path.iterdir()) == [RECEIPT, SHEET_CHANGES]
    message = str(stopped.value)
    assert message.startswith(f"{changes}: 1 entry refused, no sheet written: entry 1 (move of R2 unit 1 on {TOP}) "
                              "wire-overlap: "), message  # fmt: skip
    assert message.endswith(f". Remove it from {changes} and write again; {tmp_path / RECEIPT} lists every entry")
    assert [o.index for o in stopped.value.refused] == [1]
    assert (stopped.value.changes, stopped.value.receipt) == (changes, tmp_path / RECEIPT)


def test_a_refused_turn_is_named_as_a_turn_and_its_receipt_entry_reads_back_as_one(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    changes = _list(tmp_path, [SymbolTurn(TOP, "R2", 1, R2_AT, 90)])
    with pytest.raises(ChangeListError) as stopped:
        chain(library).write(tmp_path / TOP)
    assert f": entry 0 (turn of R2 unit 1 on {TOP}) turn-too-long: it draws " in str(stopped.value)
    assert str(stopped.value).startswith(f"{changes}: 1 entry refused")
    (refused,) = _receipt(tmp_path).refused
    turn = {"kind": "turn", "sheet": TOP, "ref": "R2", "unit": 1, "from": list(R2_AT), "angle": 90}
    assert (refused.entry, refused.reason) == (TurnEntry.model_validate(turn), Refusal.TURN_TOO_LONG)


def test_a_refused_block_is_named_as_a_block_and_its_receipt_entry_reads_back_as_one(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    _list(tmp_path, [BlockChange(TOP, None, ("R2",), R2_AT, 0.0, 0.0, 90)])
    with pytest.raises(ChangeListError) as stopped:
        chain(library).write(tmp_path / TOP)
    detail = (
        "it draws 16.51 mm of wire for 8.89 mm deleted, 1.86 times as long; at 1.5 times or more a turn must lower the "
        "lint (errors, warnings, crossings), which went from (0, 0, 0) to (0, 2, 0)"
    )
    assert f": entry 0 (block R2 on {TOP}) turn-too-long: {detail}" in str(stopped.value)
    (refused,) = _receipt(tmp_path).refused
    entry = {"kind": "block", "sheet": TOP, "parts": ["R2"], "from": list(R2_AT), "angle": 90}
    assert (refused.entry, refused.reason) == (BlockEntry.model_validate(entry), Refusal.TURN_TOO_LONG)


def test_a_refused_entry_leaves_the_sheets_of_an_earlier_write_as_they_were(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    chain(library).write(tmp_path / TOP)
    before = _hashes(tmp_path)
    _list(tmp_path, [REFUSED, REFUSED])
    with pytest.raises(
        ChangeListError, match=r"2 entries refused, no sheet written: entry 0 .*; entry 1 .*Remove them"
    ):
        chain(library).write(tmp_path / TOP)
    after = _hashes(tmp_path)
    assert {name: after[name] for name in before} == before
    assert sorted(after) == sorted([*before, SHEET_CHANGES, RECEIPT])


def test_under_a_judge_a_refused_entry_is_put_back_listed_and_the_rest_written(
    library: SymbolLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    _list(tmp_path, [REFUSED, move("R2", R2_AT, 2, 0)])
    monkeypatch.setenv(DESIGN_OUT_VARIABLE, str(out))
    assert _write(chain(library), tmp_path / TOP) == [out / TOP]
    receipt = _receipt(out)
    assert [(e.index, e.reason) for e in receipt.refused] == [(0, Refusal.WIRE_OVERLAP)]
    assert [e.index for e in receipt.applied] == [1]
    assert receipt.written == (TOP,)
    assert "(at 78.74 50.8 90)" in _r2(out)


def test_a_stale_entry_is_skipped_logged_as_a_warning_and_listed(
    library: SymbolLibrary, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    changes = _list(tmp_path, [move("R2", (78.74, 50.8), 2, 0), move("R2", R2_AT, 2, 0)])
    with caplog.at_level(logging.WARNING, logger="kicad_skill.adapters.kicad_files.schematic_files"):
        chain(library).write(tmp_path / TOP)
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (
            logging.WARNING,
            f"{changes}: entry 0 (move of R2 unit 1 on {TOP}) is stale and skipped: "
            "R2 unit 1 sits at (76.2, 50.8), not at (78.74, 50.8)",
        )
    ]
    receipt = _receipt(tmp_path)
    assert ([e.index for e in receipt.stale], [e.index for e in receipt.applied]) == ([0], [1])


def test_a_stale_label_entry_is_named_as_a_label_in_the_warning(
    library: SymbolLibrary, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _list(tmp_path, [label("NOPE", (88.9, 50.8), 0, 4)])
    with caplog.at_level(logging.WARNING, logger="kicad_skill.adapters.kicad_files.schematic_files"):
        chain(library).write(tmp_path / TOP)
    assert [r.getMessage().split(": ", 1)[1] for r in caplog.records] == [
        f"entry 0 (label NOPE on {TOP}) is stale and skipped: no label NOPE at (88.9, 50.8) on {TOP}"
    ]


def test_a_single_sheet_ignores_a_list_beside_it(library: SymbolLibrary, tmp_path: Path) -> None:
    sheet = chain(library).root  # a design's root is a plain Sheet, written on its own here
    assert isinstance(sheet, Sheet)
    _list(tmp_path, [move("R2", R2_AT, 2, 0)])
    sheet.write(tmp_path / TOP)
    assert sorted(p.name for p in tmp_path.iterdir()) == [SHEET_CHANGES, "top.kicad_pro", TOP]
    assert (tmp_path / TOP).read_text(encoding="utf-8") == sheet.text()


@pytest.mark.parametrize("variable", [SHEET_CHANGES_VARIABLE, DESIGN_OUT_VARIABLE])
def test_a_variable_set_but_empty_is_refused_rather_than_read_as_unset(
    library: SymbolLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "")
    monkeypatch.chdir(tmp_path)  # read as a path, "" is the working folder: a write there lands in tmp_path
    with pytest.raises(ValueError, match=f"{variable} is set but empty"):
        chain(library).write(tmp_path / TOP)
    assert list(tmp_path.iterdir()) == []


def test_a_judge_s_folder_that_does_not_exist_is_refused(
    library: SymbolLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(DESIGN_OUT_VARIABLE, str(tmp_path / "missing"))
    with pytest.raises(ValueError, match=f"{DESIGN_OUT_VARIABLE} names .*missing, which is not an existing folder"):
        chain(library).write(tmp_path / TOP)
    assert list(tmp_path.iterdir()) == []


def test_a_list_the_environment_names_that_is_missing_is_refused_and_nothing_written(
    library: SymbolLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SHEET_CHANGES_VARIABLE, str(tmp_path / "typo.json"))
    with pytest.raises(ValueError, match=r"change list .*typo.json does not exist"):
        chain(library).write(tmp_path / TOP)
    assert list(tmp_path.iterdir()) == []


def test_writing_twice_applies_the_list_once_each_time(library: SymbolLibrary, tmp_path: Path) -> None:
    design = chain(library)
    _list(tmp_path, [move("R2", R2_AT, 2, 0)])
    design.write(tmp_path / TOP)
    first = (tmp_path / TOP).read_bytes()
    design.write(tmp_path / TOP)
    assert (tmp_path / TOP).read_bytes() == first
    assert [e.index for e in _receipt(tmp_path).applied] == [0]


def test_a_detail_longer_than_the_receipt_takes_is_cut_and_the_receipt_reads_back(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    long = ChangeOutcome(0, REFUSED, ChangeStatus.REFUSED, Refusal.BODY_OVERLAP, "x" * (MAX_DETAIL + 1))
    fits = ChangeOutcome(1, REFUSED, ChangeStatus.REFUSED, Refusal.BODY_OVERLAP, "y" * MAX_DETAIL)
    changed = ChangedDesign(chain(library), (long, fits), LintKey(0, 0, 0), LintKey(0, 0, 0))
    receipt: DragReceipt | str
    try:
        receipt = receipt_of(changed, written=[TOP])
    except ValueError as refused:  # a detail the receipt's model does not take
        receipt = str(refused)
    assert isinstance(receipt, DragReceipt), receipt
    assert [e.detail for e in receipt.refused] == ["x" * (MAX_DETAIL - 3) + "...", "y" * MAX_DETAIL]
    assert read_receipt(write_receipt(tmp_path, receipt)) == receipt


def _peak(design: Schematic, folder: Path, count: int) -> int:
    """Peak traced bytes of a write applying ``count`` moves of R2, right and back."""
    changes = [move("R2", (76.2 + 2 * GRID * (i % 2), 50.8), -2 if i % 2 else 2, 0) for i in range(count)]
    _list(folder, changes)
    tracemalloc.start()
    try:
        design.write(folder / TOP)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(_receipt(folder).applied) == count
    return peak


def test_a_write_holds_a_bounded_amount_per_entry(library: SymbolLibrary, tmp_path: Path) -> None:
    design = chain(library)
    _peak(design, tmp_path, 2)  # warm the symbol caches the first call fills
    small, large = _peak(design, tmp_path, 8), _peak(design, tmp_path, 64)
    assert (large - small) / (64 - 8) < 4096, (small, large)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (("protocol", 2), "protocol: Input should be 1"),
        (("unexpected", 1), "unexpected: Extra inputs are not permitted"),
        (("kicad_skill", ""), "kicad_skill: String should have at least 1 character"),
    ],
    ids=["another-protocol", "extra-key", "no-version"],
)
def test_a_receipt_of_another_protocol_or_shape_is_refused(
    library: SymbolLibrary, tmp_path: Path, change: tuple[str, object], problem: str
) -> None:
    _list(tmp_path, [])
    chain(library).write(tmp_path / TOP)
    held = json.loads((tmp_path / RECEIPT).read_bytes())
    held[change[0]] = change[1]
    (tmp_path / RECEIPT).write_text(json.dumps(held), encoding="utf-8")
    with pytest.raises(InputError, match=f"{RECEIPT}: {problem}"):
        read_receipt(tmp_path / RECEIPT)


def test_a_receipt_over_its_byte_cap_is_refused_without_being_parsed(tmp_path: Path) -> None:
    path = tmp_path / RECEIPT
    path.write_bytes(b"x" * (MAX_RECEIPT_BYTES + 1))
    with pytest.raises(InputError, match=f"is larger than {MAX_RECEIPT_BYTES} bytes"):
        read_receipt(path)
