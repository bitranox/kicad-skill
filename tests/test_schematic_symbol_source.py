"""A symbol library reads whatever its source hands over: no KiCad installation needed."""

from __future__ import annotations

import pytest

from kicad_skill.domain.schematic.symbols import SymbolLibrary
from kicad_skill.schematic import SymbolDirs

LIBRARY = """(kicad_symbol_lib
	(version 20241209)
	(symbol "Tiny"
		(property "Reference" "U" (at 0 2.54 0))
		(property "Value" "Tiny" (at 0 -2.54 0))
		(symbol "Tiny_0_1"
			(circle (center 0 0) (radius 1.27))
			(arc (start -1 0) (mid 0 1) (end 1 0))
		)
		(symbol "Tiny_1_1"
			(pin passive line (at -3.81 0 0) (length 2.54) (name "A") (number "1"))
		)
	)
)
"""


class _Source:
    def __init__(self, libraries: dict[str, str]) -> None:
        self.libraries = libraries
        self.reads: list[str] = []

    def library_text(self, library: str) -> str:
        self.reads.append(library)
        if library not in self.libraries:
            raise LookupError(f"symbol library {library!r} not found")
        return self.libraries[library]


def test_a_symbol_comes_from_the_text_the_source_hands_over_read_once() -> None:
    source = _Source({"Mine": LIBRARY})
    library = SymbolLibrary(source)
    tiny = library.load("Mine:Tiny")
    assert [(p.number, p.name, p.at) for p in tiny.pins] == [("1", "A", (-3.81, 0.0))]
    assert tiny.body == pytest.approx((-3.81, -1.27, 1.27, 1.27))
    assert tiny.fields == {"Reference": (0.0, 2.54), "Value": (0.0, -2.54)}
    library.load("Mine:Tiny")
    assert source.reads == ["Mine"]


def test_text_that_is_not_a_symbol_library_is_refused_by_name() -> None:
    library = SymbolLibrary(_Source({"Odd": "(footprint x)"}))
    with pytest.raises(LookupError, match="'Odd' is not a KiCad symbol library"):
        library.load("Odd:R")


def test_symbol_dirs_name_where_they_looked_for_a_missing_library() -> None:
    with pytest.raises(LookupError, match="'Nope' not found in"):
        SymbolDirs([]).library_text("Nope")
