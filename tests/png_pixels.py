"""The pixels of an 8-bit RGBA PNG, decoded with the standard library (zlib and the PNG filters).

A test that reads these reads what a viewer would show, not the SVG that produced the picture. Only the shape
kicad-skill's renders have is read: 8 bits per channel, RGBA, no interlacing.
"""

from __future__ import annotations

import struct
import zlib

__all__ = ["PIXEL_BYTES", "RGBA", "count_pixels", "pixel", "png_rows"]

RGBA = tuple[int, int, int, int]

#: The bytes of one RGBA pixel.
PIXEL_BYTES = 4

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RGBA_COLOUR = 6
_SUB, _UP, _AVERAGE, _PAETH = 1, 2, 3, 4


def png_rows(png: bytes) -> list[bytes]:
    """The RGBA rows of an 8-bit RGBA PNG, unfiltered."""
    assert png[:8] == _SIGNATURE
    pos, width, data = 8, 0, b""
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos : pos + 8])
        body = png[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, _, depth, colour = struct.unpack(">IIBB", body[:10])
            assert (depth, colour) == (8, _RGBA_COLOUR)
        elif kind == b"IDAT":
            data += body
    raw = zlib.decompress(data)
    stride = width * PIXEL_BYTES
    rows: list[bytes] = []
    above = bytes(stride)
    for start in range(0, len(raw), stride + 1):
        above = _unfilter(raw[start], bytearray(raw[start + 1 : start + 1 + stride]), above)
        rows.append(above)
    return rows


def pixel(rows: list[bytes], x: int, y: int) -> RGBA:
    """The colour of the pixel at column ``x``, row ``y``."""
    red, green, blue, alpha = rows[y][x * PIXEL_BYTES : (x + 1) * PIXEL_BYTES]
    return (red, green, blue, alpha)


def count_pixels(rows: list[bytes], colour: RGBA) -> int:
    """How many pixels have exactly ``colour``."""
    wanted = bytes(colour)
    return sum([row[x : x + PIXEL_BYTES] for x in range(0, len(row), PIXEL_BYTES)].count(wanted) for row in rows)


def _unfilter(kind: int, line: bytearray, above: bytes) -> bytes:
    for x in range(len(line)):
        left = line[x - PIXEL_BYTES] if x >= PIXEL_BYTES else 0
        corner = above[x - PIXEL_BYTES] if x >= PIXEL_BYTES else 0
        line[x] = (line[x] + _predict(kind, left, above[x], corner)) & 0xFF
    return bytes(line)


def _predict(kind: int, left: int, up: int, corner: int) -> int:
    if kind == _SUB:
        return left
    if kind == _UP:
        return up
    if kind == _AVERAGE:
        return (left + up) // 2
    if kind == _PAETH:
        guess = left + up - corner
        near = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))
        return near[2]
    return 0
