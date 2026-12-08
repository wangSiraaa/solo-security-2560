"""Attached drill for the confidentiality control: replace undisclosed pixels
in a control copy and compare the bytes/decoded content of the approved corner
export.  A deliberately leaky full-frame exporter is used as the negative
control to prove the comparison has teeth.

Run:  python3 baseline_checks/desk_confidentiality_control.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from image_desk.approval import PROFILES  # noqa: E402
from image_desk.artwork import FULL_RECT, PUBLIC_RECT, draw_artwork  # noqa: E402
from image_desk.pixels import render_rect_png, replace_outside_rect, run_replacement_control  # noqa: E402

profile = PROFILES["wall-public-v1"]
v1 = draw_artwork(1)
v2 = draw_artwork(2)
replaced = replace_outside_rect(v1, PUBLIC_RECT)

guarded = lambda canvas: render_rect_png(canvas, PUBLIC_RECT, profile)  # noqa: E731
version_swap = run_replacement_control(
    name="tile3-version-swap", base=v1, variant=v2, render=guarded, profile=profile)
pixel_replace = run_replacement_control(
    name="undisclosed-pixels-replaced", base=v1, variant=replaced,
    render=guarded, profile=profile)
leaky = run_replacement_control(
    name="leaky-full-frame-negative", base=v1, variant=replaced,
    render=lambda canvas: render_rect_png(canvas, FULL_RECT, profile),
    profile=profile)

assert version_swap.bytes_identical and version_swap.decoded_pixels_identical
assert pixel_replace.bytes_identical and pixel_replace.decoded_pixels_identical
assert leaky.detects_change, "the control must catch a real full-frame leak"

print(
    "Replacement control passes: swapping the changed segment or replacing all "
    "undisclosed pixels leaves the approved 144x96 corner export byte-identical "
    f"(sha {version_swap.base_export_sha256[:12]}); the leaky full-frame export is "
    f"detected by the same comparison ({leaky.base_export_sha256[:12]} vs "
    f"{leaky.variant_export_sha256[:12]})."
)
