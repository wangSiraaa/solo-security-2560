"""Minimal, dependency-free PNG codec and a tiny raster canvas.

The desk only needs 8-bit RGB/RGBA PNGs that any ordinary viewer (and
ImageMagick/libpng) can open.  The encoder writes filter-0 scanlines and a
zlib stream; the decoder implements all five PNG filters so audit code can
decode arbitrary PNGs this desk produces (and the handful of fixtures the
negative tests build).
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import Dict, List, Tuple

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# 3x5 bitmap font used for labels inside the synthetic teaching drawings.
FONT3X5: Dict[str, Tuple[str, ...]] = {
    " ": ("000", "000", "000", "000", "000"),
    "A": ("111", "101", "111", "101", "101"),
    "B": ("110", "101", "110", "101", "110"),
    "C": ("111", "100", "100", "100", "111"),
    "D": ("110", "101", "101", "101", "110"),
    "E": ("111", "100", "110", "100", "111"),
    "F": ("111", "100", "110", "100", "100"),
    "G": ("111", "100", "101", "101", "111"),
    "H": ("101", "101", "111", "101", "101"),
    "I": ("111", "010", "010", "010", "111"),
    "J": ("001", "001", "001", "101", "111"),
    "K": ("101", "110", "100", "110", "101"),
    "L": ("100", "100", "100", "100", "111"),
    "M": ("101", "111", "111", "101", "101"),
    "N": ("101", "111", "111", "111", "101"),
    "O": ("111", "101", "101", "101", "111"),
    "P": ("111", "101", "111", "100", "100"),
    "Q": ("111", "101", "101", "111", "001"),
    "R": ("111", "101", "110", "101", "101"),
    "S": ("111", "100", "111", "001", "111"),
    "T": ("111", "010", "010", "010", "010"),
    "U": ("101", "101", "101", "101", "111"),
    "V": ("101", "101", "101", "010", "010"),
    "W": ("101", "101", "111", "111", "101"),
    "X": ("101", "101", "010", "101", "101"),
    "Y": ("101", "101", "010", "010", "010"),
    "Z": ("111", "001", "010", "100", "111"),
    "0": ("111", "101", "101", "101", "111"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"),
    "3": ("111", "001", "111", "001", "111"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "111", "001", "111"),
    "6": ("111", "100", "111", "101", "111"),
    "7": ("111", "001", "010", "010", "010"),
    "8": ("111", "101", "111", "101", "111"),
    "9": ("111", "101", "111", "001", "111"),
    "-": ("000", "000", "111", "000", "000"),
    "_": ("000", "000", "000", "000", "111"),
    ".": ("000", "000", "000", "000", "010"),
    ":": ("000", "010", "000", "010", "000"),
    "#": ("101", "111", "101", "111", "101"),
    "/": ("001", "001", "010", "100", "100"),
    "?": ("111", "001", "011", "000", "010"),
    "!": ("010", "010", "010", "000", "010"),
}

Color = Tuple[int, int, int]


def _chunk(chunk_type: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + chunk_type
        + data
        + struct.pack(">I", zlib.crc32(chunk_type + data) & 0xFFFFFFFF)
    )


def encode_png(pixels: bytes, width: int, height: int, *, color_type: int = 2) -> bytes:
    """Encode 8-bit RGB (color_type=2) or RGBA (color_type=6) pixels."""
    if color_type == 2:
        channels = 3
    elif color_type == 6:
        channels = 4
    else:
        raise ValueError(f"unsupported color_type {color_type} (only 2 and 6)")
    expected = width * height * channels
    if len(pixels) != expected:
        raise ValueError(f"pixel buffer length {len(pixels)} != {expected}")
    stride = width * channels
    raw = bytearray()
    for row in range(height):
        raw.append(0)  # filter type 0: None
        start = row * stride
        raw.extend(pixels[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b"")
    )


@dataclass(frozen=True)
class PngInfo:
    width: int
    height: int
    bit_depth: int
    color_type: int

    @property
    def channels(self) -> int:
        return {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[self.color_type]

    @property
    def color_mode(self) -> str:
        return {0: "gray8", 2: "rgb8", 3: "palette8", 4: "gray_alpha8", 6: "rgba8"}[
            self.color_type
        ]


def png_info(data: bytes) -> PngInfo:
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG: bad signature")
    offset = len(PNG_SIGNATURE)
    while offset + 8 <= len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        chunk_type = data[offset + 4 : offset + 8]
        if chunk_type == b"IHDR":
            body = data[offset + 8 : offset + 8 + length]
            width, height, bit_depth, color_type, *_ = struct.unpack(">IIBBBBB", body)
            return PngInfo(width, height, bit_depth, color_type)
        offset += 12 + length
    raise ValueError("PNG has no IHDR")


def _unfilter_scanline(ftype: int, line: bytearray, prev: bytes, bpp: int) -> bytes:
    out = bytearray(len(line))
    for i, value in enumerate(line):
        left = out[i - bpp] if i >= bpp else 0
        up = prev[i] if prev else 0
        up_left = prev[i - bpp] if prev and i >= bpp else 0
        if ftype == 0:
            cur = value
        elif ftype == 1:  # Sub
            cur = (value + left) & 0xFF
        elif ftype == 2:  # Up
            cur = (value + up) & 0xFF
        elif ftype == 3:  # Average
            cur = (value + ((left + up) // 2)) & 0xFF
        elif ftype == 4:  # Paeth
            p = left + up - up_left
            pa, pb, pc = abs(p - left), abs(p - up), abs(p - up_left)
            predictor = left if pa <= pb and pa <= pc else up if pb <= pc else up_left
            cur = (value + predictor) & 0xFF
        else:
            raise ValueError(f"unsupported PNG filter type {ftype}")
        out[i] = cur
    return bytes(out)


def decode_png(data: bytes) -> Tuple[PngInfo, bytes]:
    """Decode an 8-bit non-interlaced PNG produced by this desk (filters 0-4)."""
    info = png_info(data)
    if info.bit_depth != 8:
        raise ValueError(f"only 8-bit PNG is supported, got depth {info.bit_depth}")
    if info.color_type == 3:
        raise ValueError("palette PNG decoding is not needed by the desk")
    offset = len(PNG_SIGNATURE)
    idat = bytearray()
    while offset + 8 <= len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        chunk_type = data[offset + 4 : offset + 8]
        body = data[offset + 8 : offset + 8 + length]
        if chunk_type == b"IDAT":
            idat.extend(body)
        elif chunk_type == b"IEND":
            break
        offset += 12 + length
    raw = zlib.decompress(bytes(idat))
    stride = info.width * info.channels
    bpp = info.channels
    pixels = bytearray()
    pos = 0
    prev = b""
    for _ in range(info.height):
        ftype = raw[pos]
        pos += 1
        line = raw[pos : pos + stride]
        pos += stride
        decoded = _unfilter_scanline(ftype, bytearray(line), prev, bpp)
        pixels.extend(decoded)
        prev = decoded
    if len(pixels) != info.width * info.height * info.channels:
        raise ValueError("decoded pixel buffer has unexpected length")
    return info, bytes(pixels)


class Canvas:
    """A small mutable RGB raster with primitive drawing helpers."""

    def __init__(self, width: int, height: int, background: Color = (255, 255, 255)):
        if width <= 0 or height <= 0:
            raise ValueError("canvas dimensions must be positive")
        self.width = width
        self.height = height
        self.pixels = bytearray(width * height * 3)
        self.pixels[0::3] = bytes([background[0]]) * (width * height)
        self.pixels[1::3] = bytes([background[1]]) * (width * height)
        self.pixels[2::3] = bytes([background[2]]) * (width * height)

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def set_px(self, x: int, y: int, color: Color) -> None:
        if not self.in_bounds(x, y):
            return
        i = (y * self.width + x) * 3
        self.pixels[i : i + 3] = bytes(color)

    def get_px(self, x: int, y: int) -> Color:
        i = (y * self.width + x) * 3
        return (self.pixels[i], self.pixels[i + 1], self.pixels[i + 2])

    def fill_rect(self, x: int, y: int, w: int, h: int, color: Color) -> None:
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                self.set_px(xx, yy, color)

    def rect_outline(
        self, x: int, y: int, w: int, h: int, color: Color, thickness: int = 1
    ) -> None:
        for t in range(thickness):
            self.fill_rect(x + t, y + t, w - 2 * t, 1, color)
            self.fill_rect(x + t, y + h - 1 - t, w - 2 * t, 1, color)
            self.fill_rect(x + t, y + t, 1, h - 2 * t, color)
            self.fill_rect(x + w - 1 - t, y + t, 1, h - 2 * t, color)

    def line(self, x0: int, y0: int, x1: int, y1: int, color: Color) -> None:
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        while True:
            self.set_px(x0, y0, color)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def circle(self, cx: int, cy: int, radius: int, color: Color, fill: bool = True) -> None:
        if fill:
            for yy in range(cy - radius, cy + radius + 1):
                for xx in range(cx - radius, cx + radius + 1):
                    if (xx - cx) ** 2 + (yy - cy) ** 2 <= radius**2:
                        self.set_px(xx, yy, color)
        else:
            for angle in range(0, 360, 2):
                import math

                rad = math.radians(angle)
                self.set_px(int(round(cx + radius * math.cos(rad))),
                            int(round(cy + radius * math.sin(rad))), color)

    def text(self, x: int, y: int, text: str, color: Color, scale: int = 1) -> int:
        """Draw text with the 3x5 font; return the width consumed."""
        cursor = x
        for char in text.upper():
            glyph = FONT3X5.get(char, FONT3X5["?"])
            for row, pattern in enumerate(glyph):
                for col, bit in enumerate(pattern):
                    if bit == "1":
                        self.fill_rect(
                            cursor + col * scale, y + row * scale, scale, scale, color
                        )
            cursor += 4 * scale
        return cursor - x

    def to_rgb(self) -> bytes:
        return bytes(self.pixels)

    def clone(self) -> "Canvas":
        other = Canvas(self.width, self.height)
        other.pixels = bytearray(self.pixels)
        return other

    def encode_png(self, *, color_type: int = 2) -> bytes:
        return encode_png(self.to_rgb(), self.width, self.height, color_type=color_type)
