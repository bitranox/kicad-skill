"""The change-list file's text and flag entries: read, written back, keyed and merged, like every other kind."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from test_sheet_changes import MOVE, TOP

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_files.sheet_changes import (
    SHEET_CHANGES,
    FieldEntry,
    FieldKey,
    FlagEntry,
    FlagKey,
    MoveEntry,
    change_of,
    encode_sheet_changes,
    entry_key,
    entry_of,
    merge_by_key,
    read_sheet_changes,
)
from kicad_skill.domain.schematic.changes import FieldMove, FieldName, FlagMove

if TYPE_CHECKING:
    from pathlib import Path

FIELD = {
    "kind": "field",
    "sheet": TOP,
    "ref": "U3",
    "unit": 1,
    "field": "value",
    "from": [152.4, 83.82],
    "dx": -2.54,
    "dy": 0,
}


def _refusal(tmp_path: Path, entry: object) -> str:
    """What the reader says about a list holding only ``entry``, the file's name taken off."""
    path = (tmp_path / SHEET_CHANGES).resolve()
    path.write_text(json.dumps({"changes": [entry]}), encoding="utf-8")
    with pytest.raises(InputError) as refused:
        read_sheet_changes(path)
    return str(refused.value).removeprefix(f"{path}: ")


def test_a_text_entry_maps_to_its_change_and_back() -> None:
    entry = FieldEntry.model_validate(FIELD)
    assert change_of(entry) == FieldMove(TOP, "U3", 1, FieldName.VALUE, (152.4, 83.82), -2.54, 0.0)
    assert entry_of(change_of(entry)) == entry


def test_a_list_with_a_text_entry_reads_back_as_written(tmp_path: Path) -> None:
    changes = (FieldMove(TOP, "U3", 2, FieldName.REFERENCE, (152.4, 83.82), 0.0, 1.27),)
    path = (tmp_path / "list.json").resolve()
    path.write_bytes(encode_sheet_changes(changes))
    assert json.loads(path.read_bytes())["changes"][0]["field"] == "reference"
    assert read_sheet_changes(path) == changes


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ({**FIELD, "field": "footprint"}, "changes.0.field.field: Input should be 'reference' or 'value'"),
        ({key: value for key, value in FIELD.items() if key != "field"}, "changes.0.field.field: Field required"),
        ({**FIELD, "dy": 0.5}, "changes.0.field.dy: Value error, must lie on the 1.27 mm grid"),
    ],
    ids=["unknown-field", "no-field", "off-grid"],
)
def test_a_text_entry_that_does_not_fit_the_file_is_refused_with_its_field_named(
    tmp_path: Path, entry: dict[str, object], problem: str
) -> None:
    assert _refusal(tmp_path, entry).startswith(problem), _refusal(tmp_path, entry)


def test_a_text_entry_is_keyed_by_its_part_s_unit_and_which_text_it_is() -> None:
    value = FieldEntry.model_validate(FIELD)
    reference = FieldEntry.model_validate({**FIELD, "field": "reference"})
    assert entry_key(value) == FieldKey(TOP, "U3", 1, FieldName.VALUE)
    assert str(entry_key(value)) == f"the value text of U3 unit 1 on {TOP}"
    assert entry_key(reference) != entry_key(value)
    assert entry_key(FieldEntry.model_validate({**FIELD, "from": [0, 0], "dx": 5.08})) == entry_key(value)
    move = MoveEntry.model_validate({**MOVE, "ref": "U3"})
    assert entry_key(move) != entry_key(value)  # a move of the unit and a move of its text are two keys


def test_a_merge_replaces_a_text_entry_of_the_same_key_and_refuses_two_in_one_list() -> None:
    approved = [FieldEntry.model_validate(FIELD), FieldEntry.model_validate({**FIELD, "field": "reference"})]
    proposed = FieldEntry.model_validate({**FIELD, "dx": 2.54})
    assert merge_by_key(approved, [proposed], changes_name="changes.json") == (approved[1], proposed)
    with pytest.raises(InputError, match=f"two entries for the value text of U3 unit 1 on {TOP}"):
        merge_by_key([], [proposed, approved[0]], changes_name="changes.json")


FLAG = {"kind": "flag", "sheet": "mcu.kicad_sch", "from": [113.03, 105.41], "dx": -2.54, "dy": 0}


def test_a_flag_entry_maps_to_its_change_and_back() -> None:
    entry = FlagEntry.model_validate(FLAG)
    assert change_of(entry) == FlagMove("mcu.kicad_sch", (113.03, 105.41), -2.54, 0.0)
    assert entry_of(change_of(entry)) == entry


def test_a_flag_entry_is_keyed_by_where_the_flag_stands_and_merged_by_it() -> None:
    entry = FlagEntry.model_validate(FLAG)
    assert entry_key(entry) == FlagKey("mcu.kicad_sch", (113.03, 105.41))
    assert str(entry_key(entry)) == "the power flag at (113.03, 105.41) on mcu.kicad_sch"
    other = FlagEntry.model_validate({**FLAG, "from": [113.03, 106.68]})
    assert entry_key(other) != entry_key(entry)
    proposed = FlagEntry.model_validate({**FLAG, "dx": 2.54})
    assert merge_by_key([entry, other], [proposed], changes_name="changes.json") == (other, proposed)


def test_a_flag_entry_without_a_shift_is_refused(tmp_path: Path) -> None:
    entry = {key: value for key, value in FLAG.items() if key != "dy"}
    assert _refusal(tmp_path, entry).startswith("changes.0.flag.dy: Field required"), _refusal(tmp_path, entry)
