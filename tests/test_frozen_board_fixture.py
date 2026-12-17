"""The frozen real board in ``tests/fixtures/pwm_attiny_tht`` is complete, so its tests run rather than skip.

The real-board tests skip when their board folder does not hold one ``.kicad_pcb`` with its ``.net``. With
the frozen copy as the default, a missing or damaged copy would turn them back into silent skips; these
tests fail instead.
"""

from __future__ import annotations

import os
import re

from board_fixtures import FROZEN_BOARD_DIR, HAVE_REAL_BOARD, REAL_BOARD_DIR, REAL_BOARD_ENV, real_board_stem


def test_the_frozen_board_has_one_board_and_its_netlist() -> None:
    assert real_board_stem(FROZEN_BOARD_DIR) == "pwm_attiny_tht"


def test_the_frozen_board_has_its_schematics_project_and_rules() -> None:
    names = {path.name for path in FROZEN_BOARD_DIR.iterdir()}
    assert {"pwm_attiny_tht.kicad_sch", "pwm_attiny_tht.kicad_pro", "pwm_attiny_tht.kicad_dru"} <= names
    assert len([name for name in names if name.endswith(".kicad_sch")]) == 6


def test_the_project_footprint_library_lies_beside_the_board_and_its_parts_are_on_it() -> None:
    # The board names its footprints without a library nickname, so the library is matched by name.
    board = (FROZEN_BOARD_DIR / "pwm_attiny_tht.kicad_pcb").read_text(encoding="utf-8")
    on_board = set(re.findall(r'\(footprint "([^"]+)"', board))
    table = (FROZEN_BOARD_DIR / "fp-lib-table").read_text(encoding="utf-8")
    assert '(uri "${KIPRJMOD}/pwm_pump.pretty")' in table
    library = {path.stem for path in (FROZEN_BOARD_DIR / "pwm_pump.pretty").glob("*.kicad_mod")}
    assert library == {"Potentiometer_Alps_RK09K_or_RK163_Single_Horizontal", "TO-220-3_Horizontal_TabDown_Heatsink"}
    assert library <= on_board


def test_the_real_board_tests_use_the_frozen_copy_unless_a_folder_is_named() -> None:
    expected = os.environ.get(REAL_BOARD_ENV) or str(FROZEN_BOARD_DIR)
    assert str(REAL_BOARD_DIR) == expected
    assert HAVE_REAL_BOARD
