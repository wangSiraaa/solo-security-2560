"""The synthetic teaching artwork and its real segment framing.

The small teaching image is a 96x64 RGB drawing laid out as four 48x32 tiles
(2x2).  Each tile is carried through the anonymous cabinet as one ordered
segment whose body is a base64 ``TILEF1`` frame.  The frame self-identifies
the artwork, the tile index/count/revision and the exact pixel rectangle, so
the desk can reassemble the complete image from genuine cabinet segments and
map a replaced segment back to a precise change rectangle.

Geometry (row-major tile order matches cabinet segment indexes for v1):

    +-------------------------+-------------------------+
    | tile 0  R-PUBLIC-CORNER | tile 1  secret KEY-A    |
    | (0,0,48,32) 公开一角     | (48,0,48,32)           |
    +-------------------------+-------------------------+
    | tile 2  secret SEC-2     | tile 3  secret V1 -> V2 |
    | (0,32,48,32)            | (48,32,48,32) 变更范围  |
    +-------------------------+-------------------------+
"""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass
from typing import Dict, List, Sequence

from .codec import Canvas
from .pixels import Rect

ARTWORK_ID = "ART-TEACH-01"
CANVAS_W = 96
CANVAS_H = 64
TILE_W = 48
TILE_H = 32
TILE_COLS = 2
TILE_ROWS = 2
TILE_COUNT = TILE_COLS * TILE_ROWS

PUBLIC_RECT_ID = "R-PUBLIC-CORNER"
PUBLIC_RECT = Rect(0, 0, TILE_W, TILE_H)
FULL_RECT = Rect(0, 0, CANVAS_W, CANVAS_H)

TILE_RECTS: Dict[int, Rect] = {
    0: Rect(0, 0, TILE_W, TILE_H),
    1: Rect(TILE_W, 0, TILE_W, TILE_H),
    2: Rect(0, TILE_H, TILE_W, TILE_H),
    3: Rect(TILE_W, TILE_H, TILE_W, TILE_H),
}

# Distinct canary colors used only inside undisclosed tiles; the confidentiality
# audit decodes every public output and asserts none of them can appear.
SECRET_CANARIES = [
    (200, 0, 80),    # tile 1 crimson checker
    (180, 30, 30),   # tile 2 barcode red
    (15, 15, 20),    # tile 2 barcode ink
    (255, 0, 255),   # tile 3 v1 magenta bars
    (0, 255, 255),   # tile 3 v2 cyan checker
]

# Palette of the approved corner (tile 0); deliberately disjoint from canaries.
PUBLIC_PALETTE = {
    "paper": (247, 244, 236),
    "sky": (214, 232, 250),
    "sun": (255, 205, 60),
    "hill": (96, 168, 96),
    "navy": (25, 45, 95),
    "white": (255, 255, 255),
    "frame": (30, 120, 200),
}

TILE_MAGIC = b"TILE"
TILE_FORMAT_VERSION = 1


class TileFrameError(ValueError):
    pass


@dataclass(frozen=True)
class TileFrame:
    artwork_id: str
    tile_index: int
    tile_count: int
    revision: int
    rect: Rect
    pixels: bytes

    def to_canvas(self) -> Canvas:
        if len(self.pixels) != self.rect.w * self.rect.h * 3:
            raise TileFrameError("frame pixel length does not match rect")
        canvas = Canvas(self.rect.w, self.rect.h)
        canvas.pixels = bytearray(self.pixels)
        return canvas


def encode_tile_frame(
    *,
    artwork_id: str,
    tile_index: int,
    tile_count: int,
    revision: int,
    rect: Rect,
    pixels: bytes,
) -> bytes:
    art = artwork_id.encode("utf-8")
    if len(art) > 255:
        raise TileFrameError("artwork id too long for TILEF1")
    expected = rect.w * rect.h * 3
    if len(pixels) != expected:
        raise TileFrameError(f"pixels {len(pixels)} != rect payload {expected}")
    header = struct.pack(
        ">4sBB", TILE_MAGIC, TILE_FORMAT_VERSION, len(art)
    ) + art + struct.pack(
        ">BBBHHHHI",
        tile_index,
        tile_count,
        revision,
        rect.x,
        rect.y,
        rect.w,
        rect.h,
        len(pixels),
    )
    return header + pixels


def parse_tile_frame(raw: bytes) -> TileFrame:
    if len(raw) < 7 or raw[:4] != TILE_MAGIC:
        raise TileFrameError("bad tile frame magic")
    fmt_ver = raw[4]
    if fmt_ver != TILE_FORMAT_VERSION:
        raise TileFrameError(f"unsupported tile frame format {fmt_ver}")
    art_len = raw[5]
    pos = 6
    try:
        artwork_id = raw[pos : pos + art_len].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TileFrameError("bad artwork id encoding") from exc
    pos += art_len
    (
        tile_index,
        tile_count,
        revision,
        x,
        y,
        w,
        h,
        pix_len,
    ) = struct.unpack(">BBBHHHHI", raw[pos : pos + 15])
    pos += 15
    pixels = raw[pos : pos + pix_len]
    if len(pixels) != pix_len:
        raise TileFrameError("truncated tile frame pixels")
    return TileFrame(
        artwork_id=artwork_id,
        tile_index=tile_index,
        tile_count=tile_count,
        revision=revision,
        rect=Rect(x, y, w, h),
        pixels=pixels,
    )


def tile_segment_b64(frame: bytes) -> str:
    """The exact string handed to ``anon_station write --data-file``."""
    return base64.b64encode(frame).decode("ascii")


def segment_text_to_frame(segment_data: str) -> TileFrame:
    try:
        raw = base64.b64decode(segment_data, validate=True)
    except Exception as exc:  # binascii.Error
        raise TileFrameError("cabinet segment is not base64 tile frame") from exc
    return parse_tile_frame(raw)


# ---------------------------------------------------------------------------
# Synthetic drawings
# ---------------------------------------------------------------------------

def draw_public_corner() -> Canvas:
    """Tile 0: the one approved public corner — a small sun-and-hill picture
    with a ``PUB-1`` plaque and the blue approval boundary frame."""
    p = PUBLIC_PALETTE
    c = Canvas(TILE_W, TILE_H, p["paper"])
    c.fill_rect(0, 0, TILE_W, 20, p["sky"])
    c.circle(10, 9, 5, p["sun"], fill=True)
    c.circle(10, 9, 5, (214, 160, 30), fill=False)
    c.fill_rect(0, 22, TILE_W, 10, p["hill"])
    c.circle(16, 24, 9, p["hill"], fill=True)
    c.fill_rect(2, 25, 22, 6, p["white"])
    c.text(3, 25, "PUB-1", p["navy"], scale=1)
    # Approval rectangle boundary (included in the exported corner).
    c.rect_outline(0, 0, TILE_W, TILE_H, p["frame"], thickness=1)
    return c


def draw_secret_key_a() -> Canvas:
    """Tile 1: undisclosed answer-key checker with crimson canary."""
    c = Canvas(TILE_W, TILE_H, (38, 30, 46))
    cell = 4
    for iy in range(6):
        for ix in range(6):
            color = SECRET_CANARIES[0] if (ix + iy) % 2 == 0 else (70, 50, 80)
            c.fill_rect(2 + ix * cell, 2 + iy * cell, cell, cell, color)
    c.text(28, 4, "KEY-A", (255, 220, 120), scale=1)
    for i, width in enumerate((16, 12, 18)):
        c.fill_rect(28, 12 + i * 6, width, 3, SECRET_CANARIES[0])
    return c


def draw_secret_sec_2() -> Canvas:
    """Tile 2: undisclosed barcode-like stripes."""
    c = Canvas(TILE_W, TILE_H, (235, 235, 238))
    x = 3
    widths = (1, 2, 1, 3, 1, 1, 2, 1, 3, 2, 1, 2, 1)
    for i, width in enumerate(widths):
        color = SECRET_CANARIES[2] if i % 3 else SECRET_CANARIES[1]
        c.fill_rect(x, 4, width, 17, color)
        x += width + 1
    c.fill_rect(2, 24, 22, 6, (255, 255, 255))
    c.text(3, 25, "SEC-2", (20, 20, 30), scale=1)
    return c


def draw_tile3_v1() -> Canvas:
    """Tile 3 original version: magenta bars labelled V1."""
    c = Canvas(TILE_W, TILE_H, (24, 24, 32))
    for i, width in enumerate((30, 22, 14)):
        c.fill_rect(4, 6 + i * 7, width, 4, SECRET_CANARIES[3])
    c.text(36, 8, "V1", (255, 255, 255), scale=1)
    return c


def draw_tile3_v2() -> Canvas:
    """Tile 3 replacement version: cyan checker labelled V2 (same rectangle)."""
    c = Canvas(TILE_W, TILE_H, (24, 24, 32))
    cell = 4
    for iy in range(6):
        for ix in range(6):
            color = SECRET_CANARIES[4] if (ix + iy) % 2 == 1 else (60, 60, 78)
            c.fill_rect(4 + ix * cell, 4 + iy * cell, cell, cell, color)
    c.text(34, 8, "V2", (255, 230, 60), scale=1)
    c.rect_outline(2, 2, 26, 26, (255, 255, 255), thickness=1)
    return c


def draw_tile(index: int, revision: int = 1) -> Canvas:
    if index == 0:
        return draw_public_corner()
    if index == 1:
        return draw_secret_key_a()
    if index == 2:
        return draw_secret_sec_2()
    if index == 3:
        return draw_tile3_v2() if revision >= 2 else draw_tile3_v1()
    raise TileFrameError(f"no tile layout for index {index}")


def draw_artwork(version: int = 1) -> Canvas:
    """Compose the full 96x64 teaching image from its four tiles."""
    canvas = Canvas(CANVAS_W, CANVAS_H, (255, 255, 255))
    for index in range(TILE_COUNT):
        tile_version = version if index == 3 else 1
        tile = draw_tile(index, tile_version)
        rect = TILE_RECTS[index]
        for y in range(TILE_H):
            src = y * TILE_W * 3
            dst = ((rect.y + y) * CANVAS_W + rect.x) * 3
            canvas.pixels[dst : dst + TILE_W * 3] = tile.pixels[src : src + TILE_W * 3]
    return canvas


def build_tile_frame(index: int, revision: int = 1) -> TileFrame:
    tile = draw_tile(index, revision)
    rect = TILE_RECTS[index]
    raw = encode_tile_frame(
        artwork_id=ARTWORK_ID,
        tile_index=index,
        tile_count=TILE_COUNT,
        revision=revision,
        rect=rect,
        pixels=tile.to_rgb(),
    )
    return parse_tile_frame(raw)


@dataclass
class AssemblyResult:
    artwork_id: str
    canvas: Canvas
    frames: Dict[int, TileFrame]
    revisions: Dict[int, int]


def assemble_frames(frames: Sequence[TileFrame]) -> AssemblyResult:
    """Assemble one complete image from tile frames.

    Raises ``TileFrameError`` if the frames are not one consistent submission:
    different artwork ids, duplicate/missing tile indexes, or rectangles that
    do not match the declared 2x2 layout.  This is the desk-side check that a
    line continuation is ONE complete image rather than two submissions.
    """
    if not frames:
        raise TileFrameError("no tile frames to assemble")
    artwork_ids = {frame.artwork_id for frame in frames}
    if len(artwork_ids) != 1:
        raise TileFrameError(
            f"frames belong to different artworks: {sorted(artwork_ids)}; "
            "they cannot be assembled as one submission"
        )
    artwork_id = next(iter(artwork_ids))
    by_index: Dict[int, TileFrame] = {}
    for frame in frames:
        if frame.tile_count != TILE_COUNT:
            raise TileFrameError(
                f"tile count {frame.tile_count} does not match layout {TILE_COUNT}"
            )
        expected_rect = TILE_RECTS.get(frame.tile_index)
        if expected_rect is None or frame.rect != expected_rect:
            raise TileFrameError(
                f"tile {frame.tile_index} rectangle {frame.rect} does not match "
                f"layout {expected_rect}"
            )
        if frame.tile_index in by_index:
            raise TileFrameError(f"duplicate tile index {frame.tile_index}")
        by_index[frame.tile_index] = frame
    if sorted(by_index) != list(range(TILE_COUNT)):
        raise TileFrameError(
            f"incomplete tile set: have {sorted(by_index)}, need {list(range(TILE_COUNT))}"
        )
    canvas = Canvas(CANVAS_W, CANVAS_H)
    revisions: Dict[int, int] = {}
    for index, frame in by_index.items():
        tile = frame.to_canvas()
        rect = frame.rect
        for y in range(rect.h):
            src = y * rect.w * 3
            dst = ((rect.y + y) * CANVAS_W + rect.x) * 3
            canvas.pixels[dst : dst + rect.w * 3] = tile.pixels[src : src + rect.w * 3]
        revisions[index] = frame.revision
    return AssemblyResult(
        artwork_id=artwork_id, canvas=canvas, frames=by_index, revisions=revisions
    )
