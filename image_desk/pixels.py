"""Geometry, guarded pixel transforms, approved-pixel packs and the
replacement-control primitives used by the confidentiality audit."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from .codec import Canvas, encode_png

RGB = Tuple[int, int, int]


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def contains_xy(self, x: int, y: int) -> bool:
        return self.x <= x < self.right and self.y <= y < self.bottom

    def contains_rect(self, other: "Rect") -> bool:
        return (
            other.x >= self.x
            and other.y >= self.y
            and other.right <= self.right
            and other.bottom <= self.bottom
        )

    def to_dict(self) -> Dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    @classmethod
    def from_dict(cls, data: Dict[str, int]) -> "Rect":
        return cls(int(data["x"]), int(data["y"]), int(data["w"]), int(data["h"]))

    def pixel_count(self) -> int:
        return self.w * self.h


@dataclass(frozen=True)
class Profile:
    profile_id: str
    width: int
    height: int
    resample: str = "nearest"  # "nearest" | "bilinear"

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("profile dimensions must be positive")
        if self.resample not in {"nearest", "bilinear"}:
            raise ValueError(f"unknown resample {self.resample}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "width": self.width,
            "height": self.height,
            "resample": self.resample,
            "color_mode": "rgb8",
        }


def sha256_bytes(raw: "bytes | str") -> str:
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def crop_canvas(canvas: Canvas, rect: Rect) -> Canvas:
    if rect.x < 0 or rect.y < 0 or rect.right > canvas.width or rect.bottom > canvas.height:
        raise ValueError(
            f"rect {rect} outside canvas {canvas.width}x{canvas.height}"
        )
    out = Canvas(rect.w, rect.h, (0, 0, 0))
    for y in range(rect.h):
        src_row = ((rect.y + y) * canvas.width + rect.x) * 3
        dst_row = y * rect.w * 3
        out.pixels[dst_row : dst_row + rect.w * 3] = canvas.pixels[
            src_row : src_row + rect.w * 3
        ]
    return out


def scale_nearest(source: Canvas, width: int, height: int) -> Canvas:
    out = Canvas(width, height)
    sw, sh = source.width, source.height
    for dy in range(height):
        sy = min(sh - 1, int((dy + 0.5) * sh / height))
        for dx in range(width):
            sx = min(sw - 1, int((dx + 0.5) * sw / width))
            out.set_px(dx, dy, source.get_px(sx, sy))
    return out


def scale_bilinear(source: Canvas, width: int, height: int) -> Canvas:
    out = Canvas(width, height)
    sw, sh = source.width, source.height

    def sample(fx: float, fy: float) -> RGB:
        fx = min(max(fx, 0.0), sw - 1.001)
        fy = min(max(fy, 0.0), sh - 1.001)
        x0, y0 = int(fx), int(fy)
        x1, y1 = min(x0 + 1, sw - 1), min(y0 + 1, sh - 1)
        tx, ty = fx - x0, fy - y0
        c00 = source.get_px(x0, y0)
        c10 = source.get_px(x1, y0)
        c01 = source.get_px(x0, y1)
        c11 = source.get_px(x1, y1)
        return tuple(
            int(
                c00[c] * (1 - tx) * (1 - ty)
                + c10[c] * tx * (1 - ty)
                + c01[c] * (1 - tx) * ty
                + c11[c] * tx * ty
            )
            for c in range(3)
        )  # type: ignore[return-value]

    for dy in range(height):
        fy = (dy + 0.5) * sh / height - 0.5
        for dx in range(width):
            fx = (dx + 0.5) * sw / width - 0.5
            out.set_px(dx, dy, sample(fx, fy))
    return out


def scale_canvas(source: Canvas, profile: Profile) -> Canvas:
    if profile.width == source.width and profile.height == source.height:
        return source.clone()
    if profile.resample == "nearest":
        return scale_nearest(source, profile.width, profile.height)
    return scale_bilinear(source, profile.width, profile.height)


def render_rect_png(source: Canvas, rect: Rect, profile: Profile) -> bytes:
    """The one guarded public render path: crop exactly ``rect`` then scale."""
    corner = crop_canvas(source, rect)
    scaled = scale_canvas(corner, profile)
    return scaled.encode_png()


def pixels_fingerprint(canvas: Canvas) -> str:
    return sha256_bytes(canvas.to_rgb())


def diff_pixels(a: Canvas, b: Canvas, rect: Rect | None = None) -> Dict[str, Any]:
    """Count differing pixels, optionally restricted to a rectangle."""
    if (a.width, a.height) != (b.width, b.height):
        raise ValueError("cannot diff canvases of different sizes")
    count = 0
    examples: List[Dict[str, Any]] = []
    for y in range(a.height):
        for x in range(a.width):
            if rect is not None and not rect.contains_xy(x, y):
                continue
            if a.get_px(x, y) != b.get_px(x, y):
                count += 1
                if len(examples) < 8:
                    examples.append(
                        {"x": x, "y": y, "v1": a.get_px(x, y), "v2": b.get_px(x, y)}
                    )
    return {"differing_pixels": count, "examples": examples}


def diff_outside_rect(a: Canvas, b: Canvas, rect: Rect) -> int:
    """Number of differing pixels outside the approved rectangle (must be 0 for
    a change range that is confined to the undisclosed region)."""
    total = 0
    for y in range(a.height):
        for x in range(a.width):
            if rect.contains_xy(x, y):
                continue
            if a.get_px(x, y) != b.get_px(x, y):
                total += 1
    return total


def replace_outside_rect(canvas: Canvas, rect: Rect, seed: int = 20261208) -> Canvas:
    """Return a control copy whose pixels OUTSIDE ``rect`` are replaced by a
    deterministic high-entropy field.  Inside the rect everything is untouched.

    This is the “替换未公开像素” control input: any export that actually reads
    undisclosed pixels must change when this control is rendered.
    """
    out = canvas.clone()
    state = seed & 0xFFFFFFFF

    def next_byte() -> int:
        nonlocal state
        # xorshift32
        state ^= (state << 13) & 0xFFFFFFFF
        state ^= state >> 7
        state ^= (state << 17) & 0xFFFFFFFF
        state &= 0xFFFFFFFF
        return state & 0xFF

    for y in range(out.height):
        for x in range(out.width):
            if rect.contains_xy(x, y):
                continue
            out.set_px(x, y, (next_byte(), next_byte(), next_byte()))
    return out


# ---------------------------------------------------------------------------
# Approved-pixel pack: the only pixels allowed to leave the cabinet side for
# on-device rendering at the selection site.  It contains exactly one rect.
# ---------------------------------------------------------------------------

PACK_SCHEMA = "image-desk-approved-pack/1"


def encode_approved_pack(
    *,
    pack_id: str,
    artwork_id: str,
    rect_id: str,
    rect: Rect,
    corner: Canvas,
    source_plate_id: str,
    source_commit: str | None = None,
) -> Dict[str, Any]:
    if (corner.width, corner.height) != (rect.w, rect.h):
        raise ValueError("pack corner canvas does not match rect dimensions")
    raw = corner.to_rgb()
    return {
        "schema": PACK_SCHEMA,
        "pack_id": pack_id,
        "artwork_id": artwork_id,
        "rect_id": rect_id,
        "rect": rect.to_dict(),
        "source_plate_id": source_plate_id,
        "source_commit": source_commit,
        "width": corner.width,
        "height": corner.height,
        "color_mode": "rgb8",
        "pixels_sha256": sha256_bytes(raw),
        "pixels_b64": base64.b64encode(raw).decode("ascii"),
        "note": "Contains ONLY the approved rectangle pixels; no other region is encoded.",
    }


def parse_approved_pack(pack: Dict[str, Any]) -> Tuple[Rect, Canvas]:
    if pack.get("schema") != PACK_SCHEMA:
        raise ValueError(f"bad pack schema: {pack.get('schema')}")
    rect = Rect.from_dict(pack["rect"])
    raw = base64.b64decode(pack["pixels_b64"])
    expected = pack["width"] * pack["height"] * 3
    if len(raw) != expected:
        raise ValueError("pack pixel length mismatch")
    if sha256_bytes(raw) != pack.get("pixels_sha256"):
        raise ValueError("pack pixels sha256 mismatch")
    canvas = Canvas(pack["width"], pack["height"])
    canvas.pixels = bytearray(raw)
    if (canvas.width, canvas.height) != (rect.w, rect.h):
        raise ValueError("pack rect/dimensions mismatch")
    return rect, canvas


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray)):
        return {"__bytes_hex__": bytes(obj).hex()}
    if isinstance(obj, Path):
        return str(obj)
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    if isinstance(obj, tuple):
        return list(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def write_json_file(path: str | Path, payload: Dict[str, Any], mode: int = 0o600) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default) + "\n",
        encoding="utf-8",
    )
    try:
        path.chmod(mode)
    except OSError:
        pass
    return path


def read_json_file(path: str | Path) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Replacement-control comparison
# ---------------------------------------------------------------------------

RenderFn = Callable[[Canvas], bytes]


@dataclass
class ControlExperiment:
    name: str
    base_export_sha256: str
    variant_export_sha256: str
    bytes_identical: bool
    decoded_pixels_identical: bool
    detects_change: bool
    detail: Dict[str, Any]


def run_replacement_control(
    *,
    name: str,
    base: Canvas,
    variant: Canvas,
    render: RenderFn,
    profile: Profile,
) -> ControlExperiment:
    """Render the same guarded export from ``base`` and from ``variant`` and
    compare both the encoded bytes and the decoded pixel content."""
    from .codec import decode_png

    base_png = render(base)
    variant_png = render(variant)
    base_info, base_px = decode_png(base_png)
    variant_info, variant_px = decode_png(variant_png)
    pixels_identical = base_px == variant_px and (base_info.width, base_info.height) == (
        variant_info.width,
        variant_info.height,
    )
    bytes_identical = base_png == variant_png
    return ControlExperiment(
        name=name,
        base_export_sha256=sha256_bytes(base_png),
        variant_export_sha256=sha256_bytes(variant_png),
        bytes_identical=bytes_identical,
        decoded_pixels_identical=pixels_identical,
        detects_change=not (bytes_identical and pixels_identical),
        detail={
            "profile": profile.to_dict(),
            "base_png_bytes": len(base_png),
            "variant_png_bytes": len(variant_png),
        },
    )
