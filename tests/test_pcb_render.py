"""Cropping a board page SVG to a window in board millimetres, and refusing a page whose frame is not the board's."""

from __future__ import annotations

import re

import pytest

from kicad_skill.domain.pcb.render import RenderError, crop_svg

#: The head of a kicad-cli 10 board page (``pcb export svg --page-size-mode 0``, A4), with one path.
PAGE = (
    '<?xml version="1.0"?>\n<svg\n  xmlns="http://www.w3.org/2000/svg"\n'
    '  width="297.0022mm" height="210.0072mm" viewBox="0.0000 0.0000 297.0022 210.0072">\n'
    '<path d="M10 10"/>\n</svg>\n'
)


def _root(svg: str) -> str:
    found = re.search(r"<svg\b[^>]*>", svg)
    assert found is not None
    return found.group(0)


def test_the_viewbox_becomes_the_window_and_the_height_follows_its_shape() -> None:
    root = _root(crop_svg(PAGE, (30.0, 20.0, 50.0, 30.0), pixels=800))
    assert 'width="800"' in root
    assert 'height="400"' in root
    assert 'viewBox="30 20 20 10"' in root


def test_a_cross_is_drawn_last_at_the_window_centre() -> None:
    cropped = crop_svg(PAGE, (30.0, 20.0, 50.0, 30.0), pixels=800)
    cross = cropped[cropped.rindex("<g ") : cropped.rindex("</svg>")]
    assert '<line x1="39.6" y1="25" x2="40.4" y2="25"/>' in cross
    assert '<line x1="40" y1="24.6" x2="40" y2="25.4"/>' in cross
    assert cropped.index('<path d="M10 10"/>') < cropped.index(cross)


def test_a_window_asked_for_no_mark_is_the_same_crop_without_the_cross() -> None:
    marked = crop_svg(PAGE, (30.0, 20.0, 50.0, 30.0), pixels=800)
    bare = crop_svg(PAGE, (30.0, 20.0, 50.0, 30.0), pixels=800, mark_centre=False)
    assert "#ff00ff" not in bare
    assert bare == marked[: marked.rindex("<g ")] + marked[marked.rindex("</svg>") :]


def test_everything_but_the_root_and_the_cross_is_kept() -> None:
    cropped = crop_svg(PAGE, (0.0, 0.0, 10.0, 10.0), pixels=100)
    assert cropped.startswith('<?xml version="1.0"?>\n<svg\n  xmlns="http://www.w3.org/2000/svg"\n')
    assert cropped.endswith("</svg>\n")


@pytest.mark.parametrize(
    ("page", "problem"),
    [
        ("<html></html>", "no <svg> root"),
        ('<svg viewBox="0 0 10 10"></svg>', "not a board page"),
        ('<svg width="10mm" height="10mm" viewBox="5 0 10 10"></svg>', "not at the page origin"),
        ('<svg width="20mm" height="10mm" viewBox="0 0 10 10"></svg>', "scaled"),
        ('<svg width="10in" height="10in" viewBox="0 0 10 10"></svg>', "not a board page"),
        ('<svg width="10in" height="10mm" viewBox="0 0 10 10"></svg>', "not a board page"),
    ],
)
def test_a_page_not_in_board_millimetres_is_refused(page: str, problem: str) -> None:
    with pytest.raises(RenderError, match=problem):
        crop_svg(page, (0.0, 0.0, 1.0, 1.0), pixels=100)


def test_a_window_without_area_is_refused() -> None:
    with pytest.raises(RenderError, match="no area"):
        crop_svg(PAGE, (5.0, 5.0, 5.0, 9.0), pixels=100)
