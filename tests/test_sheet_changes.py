"""The change-list file ``sheet-changes.json``: written and read back, and every way a file is refused.

Every file here is written by the test into ``tmp_path`` and read through :func:`read_sheet_changes`, the one
reader ``Schematic.write`` and the review use; nothing is patched.
"""

from __future__ import annotations

import json
import tracemalloc
from collections import deque
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from kicad_skill.adapters.input_files import MAX_JSON_VALUES, InputError
from kicad_skill.adapters.kicad_files.drag_receipt import (
    MAX_DETAIL,
    MAX_RECEIPT_BYTES,
    MAX_WRITTEN,
    RECEIPT_PROTOCOL,
    DragReceipt,
    LintKeyData,
    ReceiptEntry,
    read_receipt,
    write_receipt,
)
from kicad_skill.adapters.kicad_files.sheet_changes import (
    MAX_BLOCK_PARTS,
    MAX_SHEET_CHANGES,
    MAX_SHEET_CHANGES_BYTES,
    MAX_TEXT,
    SHEET_CHANGES,
    BlockEntry,
    LabelEntry,
    MoveEntry,
    SheetChangesFile,
    TurnEntry,
    change_of,
    encode_sheet_changes,
    entry_of,
    read_sheet_changes,
)
from kicad_skill.domain.schematic.changes import (
    BlockChange,
    FieldMove,
    FieldName,
    LabelMove,
    Refusal,
    SymbolMove,
    SymbolTurn,
)
from kicad_skill.domain.schematic.geometry import GRID

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.schematic.changes import SheetChange

TOP = "top.kicad_sch"
MOVE = {"kind": "move", "sheet": TOP, "ref": "R2", "unit": 1, "from": [76.2, 50.8], "dx": 2.54, "dy": 0}
LABEL = {"kind": "label", "sheet": "mcu.kicad_sch", "net": "MID", "from": [63.5, 50.8], "dx": -1.27, "dy": 0}
TURN = {"kind": "turn", "sheet": TOP, "ref": "R2", "unit": 1, "from": [76.2, 50.8], "angle": 90}
BLOCK = {"kind": "block", "sheet": "mcu.kicad_sch", "block": "mcu", "from": [114.3, 88.9], "dy": 5.08}
PARTS = {"kind": "block", "sheet": TOP, "parts": ["R7", "D7"], "from": [152.4, 50.8], "angle": 180}
#: An astral character: JSON's longest escape (a surrogate pair, 12 bytes) for one character of a name.
WIDE = chr(0x1F600)


def _file(tmp_path: Path, held: object, *, name: str = SHEET_CHANGES) -> Path:
    path = (tmp_path / name).resolve()  # the reader names the file resolved (macOS /private/var, Windows 8.3)
    path.write_text(json.dumps(held), encoding="utf-8")
    return path


def _read(path: Path) -> tuple[SheetChange, ...] | str:
    """The changes the file lists, or the refusal's text: a test then fails on its assertion either way.

    Any ``ValueError`` is caught, not only ``InputError``: the domain's own grid and unit checks raise a plain one,
    and a refusal that reaches the caller as that, rather than with the file and field named, is a failure too.
    """
    try:
        return read_sheet_changes(path)
    except ValueError as refused:
        return str(refused)


def test_a_list_written_by_the_encoder_reads_back_as_the_same_changes(tmp_path: Path) -> None:
    changes: list[SheetChange] = [
        SymbolMove(TOP, "R2", 1, (76.2 + 2 * GRID, 50.8 - GRID), 3 * GRID, 0.0),  # float noise: 78.74000000000001
        LabelMove("mcu.kicad_sch", "~{RESET}", (63.5, 50.8), 2 * GRID, -GRID),
        SymbolMove(TOP, "U1", 2, (101.6, 50.8), 0.0, -4 * GRID),
        SymbolTurn(TOP, "R8", 1, (101.6 + GRID, 76.2), 270),
        BlockChange("mcu.kicad_sch", "mcu", (), (114.3, 88.9), 0.0, 4 * GRID),
        BlockChange(TOP, None, ("R7", "D7"), (152.4, 50.8), GRID, 0.0, 90),
    ]
    path = (tmp_path / SHEET_CHANGES).resolve()
    path.write_bytes(encode_sheet_changes(changes))
    written = json.loads(path.read_bytes())
    assert written["changes"][0] == {"kind": "move", "sheet": TOP, "ref": "R2", "unit": 1, "from": [78.74, 49.53],
                                     "dx": 3.81, "dy": 0.0}  # fmt: skip
    assert written["changes"][1]["kind"] == "label"
    assert written["changes"][3] == {"kind": "turn", "sheet": TOP, "ref": "R8", "unit": 1, "from": [102.87, 76.2],
                                     "angle": 270}  # fmt: skip
    assert written["changes"][4] == {"kind": "block", "sheet": "mcu.kicad_sch", "block": "mcu", "parts": [],
                                     "from": [114.3, 88.9], "dx": 0.0, "dy": 5.08, "angle": 0}  # fmt: skip
    assert written["changes"][5]["block"] is None
    assert written["changes"][5]["parts"] == ["R7", "D7"]
    assert _read(path) == (
        SymbolMove(TOP, "R2", 1, (78.74, 49.53), 3.81, 0.0),
        LabelMove("mcu.kicad_sch", "~{RESET}", (63.5, 50.8), 2.54, -1.27),
        SymbolMove(TOP, "U1", 2, (101.6, 50.8), 0.0, -5.08),
        SymbolTurn(TOP, "R8", 1, (102.87, 76.2), 270),
        BlockChange("mcu.kicad_sch", "mcu", (), (114.3, 88.9), 0.0, 5.08),
        BlockChange(TOP, None, ("R7", "D7"), (152.4, 50.8), 1.27, 0.0, 90),
    )


def test_an_empty_list_is_a_valid_list(tmp_path: Path) -> None:
    assert _read(_file(tmp_path, {"changes": []})) == ()
    assert encode_sheet_changes([]) == b'{\n  "changes": []\n}\n'


def test_each_kind_of_entry_maps_to_its_change_and_back() -> None:
    move = MoveEntry.model_validate(MOVE)
    label = LabelEntry.model_validate(LABEL)
    turn = TurnEntry.model_validate(TURN)
    assert change_of(move) == SymbolMove(TOP, "R2", 1, (76.2, 50.8), 2.54, 0.0)
    assert change_of(label) == LabelMove("mcu.kicad_sch", "MID", (63.5, 50.8), -1.27, 0.0)
    assert change_of(turn) == SymbolTurn(TOP, "R2", 1, (76.2, 50.8), 90)
    assert entry_of(change_of(move)) == move
    assert entry_of(change_of(label)) == label
    assert entry_of(change_of(turn)) == turn
    named, listed = BlockEntry.model_validate(BLOCK), BlockEntry.model_validate(PARTS)
    assert change_of(named) == BlockChange("mcu.kicad_sch", "mcu", (), (114.3, 88.9), 0.0, 5.08)
    assert change_of(listed) == BlockChange(TOP, None, ("R7", "D7"), (152.4, 50.8), 0.0, 0.0, 180)
    assert entry_of(change_of(named)) == named
    assert entry_of(change_of(listed)) == listed


def test_a_move_entry_without_a_unit_moves_unit_1(tmp_path: Path) -> None:
    entry = {key: value for key, value in MOVE.items() if key != "unit"}
    assert _read(_file(tmp_path, {"changes": [entry]})) == (SymbolMove(TOP, "R2", 1, (76.2, 50.8), 2.54, 0.0),)


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ({**MOVE, "dx": 1.0}, "changes.0.move.dx: Value error, must lie on the 1.27 mm grid"),
        ({**MOVE, "from": [76.2, 50.9]}, "changes.0.move.from.1: Value error, must lie on the 1.27 mm grid"),
        ({**LABEL, "dy": 0.5}, "changes.0.label.dy: Value error, must lie on the 1.27 mm grid"),
        ({**MOVE, "dy": 1001.33}, "changes.0.move.dy: Input should be less than or equal to 1000"),
        ({**MOVE, "dx": True}, "changes.0.move.dx: Input should be a valid number"),
        ({**MOVE, "dx": "2.54"}, "changes.0.move.dx: Input should be a valid number"),
        ({**MOVE, "unit": 0}, "changes.0.move.unit: Input should be greater than or equal to 1"),
        ({**MOVE, "unit": 1.0}, "changes.0.move.unit: Input should be a valid integer"),
        ({**MOVE, "kind": "spin"}, "changes.0: Input tag 'spin' found using 'kind' does not match"),
        ({**TURN, "angle": 45}, "changes.0.turn.angle: Input should be 90, 180 or 270"),
        ({**TURN, "angle": "90"}, "changes.0.turn.angle: Input should be 90, 180 or 270"),
        ({**TURN, "dx": 0}, "changes.0.turn.dx: Extra inputs are not permitted"),
        ({**TURN, "from": [76.2, 50.0]}, "changes.0.turn.from.1: Value error, must lie on the 1.27 mm grid"),
        ({**TURN, "unit": 0}, "changes.0.turn.unit: Input should be greater than or equal to 1"),
        ({k: v for k, v in TURN.items() if k != "angle"}, "changes.0.turn.angle: Field required"),
        ({k: v for k, v in MOVE.items() if k != "kind"}, "changes.0: Unable to extract tag using discriminator"),
        ({**MOVE, "angle": 90}, "changes.0.move.angle: Extra inputs are not permitted"),
        ({**LABEL, "unit": 1}, "changes.0.label.unit: Extra inputs are not permitted"),
        (
            {**{k: v for k, v in MOVE.items() if k != "from"}, "from_": [76.2, 50.8]},
            "changes.0.move.from: Field required; changes.0.move.from_: Extra inputs are not permitted",
        ),
        ({**MOVE, "ref": ""}, "changes.0.move.ref: String should have at least 1 character"),
        ({**MOVE, "ref": "R" * (MAX_TEXT + 1)}, f"changes.0.move.ref: String should have at most {MAX_TEXT}"),
        ({**LABEL, "net": "MID\nforged"}, "changes.0.label.net: Value error, must hold no control character"),
        ({**LABEL, "net": "MID" + chr(0x85)}, "changes.0.label.net: Value error, must hold no control character"),
        ({**MOVE, "sheet": "sub/top.kicad_sch"}, "changes.0.move.sheet: Value error, must be a sheet's bare file"),
        ({**MOVE, "sheet": "C:\\top.kicad_sch"}, "changes.0.move.sheet: Value error, must be a sheet's bare file"),
        ({**MOVE, "sheet": ".kicad_sch"}, "changes.0.move.sheet: Value error, must be a sheet's bare file"),
        ({**MOVE, "sheet": ".hidden.kicad_sch"}, "changes.0.move.sheet: Value error, must be a sheet's bare file"),
        ({**MOVE, "sheet": "top.kicad_pcb"}, "changes.0.move.sheet: Value error, must be a sheet's bare file"),
        ({**MOVE, "sheet": "top\n.kicad_sch"}, "changes.0.move.sheet: Value error, must hold no control character"),
        ({**MOVE, "sheet": "s" * 246 + ".kicad_sch"}, "changes.0.move.sheet: String should have at most 255"),
        ({**BLOCK, "parts": ["R7"]}, "changes.0.block: Value error, give exactly one of block and parts"),
        ({k: v for k, v in BLOCK.items() if k != "block"}, "changes.0.block: Value error, give exactly one of block"),
        ({**PARTS, "parts": ["R7", "R7"]}, "changes.0.block: Value error, parts lists a reference twice"),
        (
            {**PARTS, "parts": [f"R{i}" for i in range(MAX_BLOCK_PARTS + 1)]},
            "changes.0.block.parts: Tuple should have at most 64",
        ),
        ({**PARTS, "parts": ["R7", ""]}, "changes.0.block.parts.1: String should have at least 1 character"),
        ({**BLOCK, "block": ""}, "changes.0.block.block: String should have at least 1 character"),
        ({**BLOCK, "angle": 45}, "changes.0.block.angle: Input should be 0, 90, 180 or 270"),
        ({**BLOCK, "from": [114.3, 88.0]}, "changes.0.block.from.1: Value error, must lie on the 1.27 mm grid"),
        ({**BLOCK, "ref": "U2"}, "changes.0.block.ref: Extra inputs are not permitted"),
    ],
    ids=[
        "shift-off-grid",
        "from-off-grid",
        "label-shift-off-grid",
        "out-of-range",
        "boolean",
        "number-as-text",
        "unit-0",
        "unit-not-an-integer",
        "unknown-kind",
        "turn-by-45",
        "turn-angle-as-text",
        "turn-with-a-shift",
        "turn-from-off-grid",
        "turn-unit-0",
        "turn-without-angle",
        "no-kind",
        "extra-key",
        "label-extra-key",
        "from-spelled-from_",
        "empty-ref",
        "long-ref",
        "line-break-in-net",
        "c1-control-in-net",
        "sheet-with-folder",
        "sheet-with-drive",
        "sheet-without-stem",
        "sheet-hidden",
        "sheet-not-a-schematic",
        "sheet-with-line-break",
        "sheet-name-too-long",
        "block-and-parts",
        "block-nor-parts",
        "block-part-twice",
        "block-too-many-parts",
        "block-empty-part",
        "block-empty-name",
        "block-turn-by-45",
        "block-from-off-grid",
        "block-extra-key",
    ],
)
def test_an_entry_that_does_not_fit_the_file_is_refused_with_its_field_named(
    tmp_path: Path, entry: dict[str, object], problem: str
) -> None:
    path = _file(tmp_path, {"changes": [entry, MOVE]})
    assert str(_read(path)).startswith(f"{path}: {problem}"), _read(path)
    with pytest.raises(InputError):  # the reader's own type, which the CLI and the review report as an input error
        read_sheet_changes(path)


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (b'{"changes": [], "extra": 1}', "extra: Extra inputs are not permitted"),
        (b"[]", "Input should be a valid dictionary or instance of SheetChangesFile"),
        (b"{}", "changes: Field required"),
        (b'{"changes": [{"kind": "move", "sheet": "top.kicad_sch", "ref": "R2", "from": [NaN, 0], "dx": 0, "dy": 0}]}',
         "changes.0.move.from.0: Input should be"),
        (b"{not json", "is not JSON"),
    ],
    ids=["extra-top-key", "bare-list", "no-changes", "nan", "not-json"],
)  # fmt: skip
def test_a_file_that_is_not_a_change_list_is_refused(tmp_path: Path, raw: bytes, problem: str) -> None:
    path = (tmp_path / SHEET_CHANGES).resolve()
    path.write_bytes(raw)
    assert problem in str(_read(path)), _read(path)


def test_a_missing_file_or_one_that_is_not_json_by_name_is_refused(tmp_path: Path) -> None:
    assert _read(tmp_path / SHEET_CHANGES) == f"change list {tmp_path.resolve() / SHEET_CHANGES} does not exist"
    other = tmp_path / "changes.txt"
    other.write_text('{"changes": []}', encoding="utf-8")
    assert _read(other) == "change list must be a .json file, got changes.txt"


def test_a_list_one_entry_over_the_cap_is_refused_by_its_length_before_any_entry_is_looked_at(tmp_path: Path) -> None:
    path = _file(tmp_path, {"changes": [{"bad": 1}] * (MAX_SHEET_CHANGES + 1)})
    assert _read(path) == f"{path}: changes: Value error, at most 256 entries, got {MAX_SHEET_CHANGES + 1}"
    assert MAX_SHEET_CHANGES == 256


def test_an_over_long_list_built_from_another_iterable_is_refused_by_the_models_bound() -> None:
    """The length check sees lists and tuples; a deque passes it, and the field's own bound refuses it."""
    with pytest.raises(ValidationError) as refused:
        SheetChangesFile.model_validate({"changes": deque([LABEL] * (MAX_SHEET_CHANGES + 1))})
    assert [e["type"] for e in refused.value.errors()] == ["too_long"]


def test_a_list_at_the_cap_is_read(tmp_path: Path) -> None:
    path = _file(tmp_path, {"changes": [MOVE] * MAX_SHEET_CHANGES})
    assert _read(path) == (SymbolMove(TOP, "R2", 1, (76.2, 50.8), 2.54, 0.0),) * MAX_SHEET_CHANGES


def test_a_file_one_byte_over_the_byte_cap_is_refused_without_being_parsed(tmp_path: Path) -> None:
    path = (tmp_path / SHEET_CHANGES).resolve()
    path.write_bytes(b"x" * (MAX_SHEET_CHANGES_BYTES + 1))  # not JSON: a parse would say so instead
    assert _read(path) == f"{path} is larger than {MAX_SHEET_CHANGES_BYTES} bytes"
    path.write_bytes(b"x" * MAX_SHEET_CHANGES_BYTES)
    assert str(_read(path)).startswith(f"{path} is not JSON"), _read(path)


def test_a_huge_file_is_refused_having_read_no_more_than_the_cap(tmp_path: Path) -> None:
    path = (tmp_path / SHEET_CHANGES).resolve()
    path.write_bytes(b" " * (8 * MAX_SHEET_CHANGES_BYTES))
    tracemalloc.start()
    try:
        refusal = _read(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert refusal == f"{path} is larger than {MAX_SHEET_CHANGES_BYTES} bytes"
    assert peak < 2 * MAX_SHEET_CHANGES_BYTES, peak  # the file is 8 times the cap


def test_more_json_values_than_the_shared_cap_are_refused_before_parsing(tmp_path: Path) -> None:
    path = (tmp_path / SHEET_CHANGES).resolve()
    path.write_bytes(b'{"changes": ' + b"[" * (MAX_JSON_VALUES + 1))
    assert _read(path) == f"{path} holds more than {MAX_JSON_VALUES} JSON values"


def test_the_longest_list_fits_under_the_byte_cap(tmp_path: Path) -> None:
    """Every name at its longest, every character escaped as a surrogate pair, every number at its longest repr."""
    number = -501.65000000000003  # -395 grid steps: the longest repr of a grid value within +-1000 mm
    assert len(json.dumps(number)) == 19
    entry = {
        "kind": "field",  # the longest kind: a move's keys and a field
        "sheet": WIDE * 245 + ".kicad_sch",
        "ref": WIDE * MAX_TEXT,
        "unit": MAX_TEXT,
        "field": "reference",
        "from": [number, number],
        "dx": number,
        "dy": number,
    }
    raw = json.dumps({"changes": [entry] * MAX_SHEET_CHANGES}, indent=2, ensure_ascii=True).encode("ascii")
    assert len(raw) < MAX_SHEET_CHANGES_BYTES, len(raw)
    path = (tmp_path / SHEET_CHANGES).resolve()
    path.write_bytes(raw)
    sheet, ref, at = WIDE * 245 + ".kicad_sch", WIDE * MAX_TEXT, (-501.65, -501.65)
    longest = FieldMove(sheet, ref, MAX_TEXT, FieldName.REFERENCE, at, -501.65, -501.65)
    assert _read(path) == (longest,) * MAX_SHEET_CHANGES


def test_a_list_of_the_longest_block_entries_is_held_to_ten_by_the_byte_cap(tmp_path: Path) -> None:
    """A block entry listing MAX_BLOCK_PARTS references at their longest, every character a surrogate pair."""
    parts = [WIDE * (MAX_TEXT - 3) + f"{i:03}" for i in range(MAX_BLOCK_PARTS)]
    entry = {"kind": "block", "sheet": WIDE * 245 + ".kicad_sch", "parts": parts, "from": [0, 0]}
    path = (tmp_path / SHEET_CHANGES).resolve()
    for count, fits in ((10, True), (11, False)):
        raw = json.dumps({"changes": [entry] * count}, indent=2, ensure_ascii=True).encode("ascii")
        path.write_bytes(raw)
        assert (len(raw) < MAX_SHEET_CHANGES_BYTES) is fits, len(raw)
        read = _read(path)
        if fits:
            assert isinstance(read, tuple), read
            assert len(read) == count
        else:
            assert read == f"{path} is larger than {MAX_SHEET_CHANGES_BYTES} bytes"


def test_the_receipt_of_the_fullest_list_reads_back_under_its_cap(tmp_path: Path) -> None:
    """As many of the longest block entries as a list file holds written unescaped, every other entry a refused text
    move at its longest, every detail and written name at its longest: the generator's receipt still reads back."""
    sheet = WIDE * 245 + ".kicad_sch"
    parts = [WIDE * (MAX_TEXT - 3) + f"{i:03}" for i in range(MAX_BLOCK_PARTS)]
    block = {"kind": "block", "sheet": sheet, "parts": parts, "from": [0, 0]}
    blocks = 1
    while len(json.dumps({"changes": [block] * (blocks + 1)}, ensure_ascii=False).encode()) < MAX_SHEET_CHANGES_BYTES:
        blocks += 1
    assert blocks == 31, blocks
    text = {"ref": WIDE * MAX_TEXT, "unit": MAX_TEXT, "field": "reference", "from": [0, 0], "dx": 0, "dy": 0}
    move = {"kind": "field", "sheet": sheet, **text}
    detail = WIDE * MAX_DETAIL
    applied = [
        ReceiptEntry.model_validate({"index": i, "entry": block, "reason": None, "detail": detail})
        for i in range(blocks)
    ]
    refused = [
        ReceiptEntry.model_validate({"index": i, "entry": move, "reason": Refusal.BODY_OVERLAP, "detail": detail})
        for i in range(blocks, MAX_SHEET_CHANGES)
    ]
    lint = LintKeyData(errors=0, warnings=0, crossings=0)
    receipt = DragReceipt(
        protocol=RECEIPT_PROTOCOL,
        kicad_skill="0.0.0",
        applied=tuple(applied),
        stale=(),
        refused=tuple(refused),
        lint_before=lint,
        lint_after=lint,
        written=(sheet,) * MAX_WRITTEN,
    )
    path = write_receipt(tmp_path, receipt)
    assert path.stat().st_size < MAX_RECEIPT_BYTES, path.stat().st_size
    assert read_receipt(path) == receipt


def test_a_change_that_does_not_fit_the_file_is_refused_by_the_encoder() -> None:
    with pytest.raises(ValueError, match="at most 256 entries"):
        encode_sheet_changes([SymbolMove(TOP, "R2", 1, (76.2, 50.8), 0.0, 0.0)] * (MAX_SHEET_CHANGES + 1))
    with pytest.raises(ValueError, match="String should have at most"):
        encode_sheet_changes([SymbolMove(TOP, "R" * (MAX_TEXT + 1), 1, (76.2, 50.8), 0.0, 0.0)])


def _peak(tmp_path: Path, count: int) -> int:
    """Peak traced bytes of reading a list of ``count`` move entries."""
    path = _file(tmp_path, {"changes": [{**MOVE, "ref": f"R{i}"} for i in range(count)]}, name=f"c{count}.json")
    tracemalloc.start()
    try:
        changes = _read(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(changes) == count, changes
    return peak


def test_reading_holds_a_bounded_amount_per_entry(tmp_path: Path) -> None:
    _peak(tmp_path, 4)  # warm the validators' first-use caches
    small, large = _peak(tmp_path, 32), _peak(tmp_path, MAX_SHEET_CHANGES)
    assert (large - small) / (MAX_SHEET_CHANGES - 32) < 4096, (small, large)
