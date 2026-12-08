"""Tests for the image verification desk (image_desk) and its end-to-end drill.

Run from the workspace root:

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from image_desk.approval import (  # noqa: E402
    PROFILES,
    authorize_export,
    issue_approval_batch,
    issue_license,
    load_key,
    make_approval_entry,
    verify_approval_batch,
    verify_license,
)
from image_desk.artwork import (  # noqa: E402
    ARTWORK_ID,
    FULL_RECT,
    PUBLIC_RECT,
    TILE_COUNT,
    TILE_RECTS,
    assemble_frames,
    draw_artwork,
    draw_tile,
    encode_tile_frame,
    segment_text_to_frame,
    tile_segment_b64,
)
from image_desk.codec import Canvas, decode_png, encode_png, png_info  # noqa: E402
from image_desk.errors import AuthorizationError  # noqa: E402
from image_desk.gitarchive import GitArchive  # noqa: E402
from image_desk.pixels import (  # noqa: E402
    Rect,
    crop_canvas,
    render_rect_png,
    replace_outside_rect,
    run_replacement_control,
    scale_bilinear,
    scale_nearest,
    sha256_bytes,
)


class CodecTest(unittest.TestCase):
    def test_rgb_png_roundtrip_and_imagemagick_style_header(self) -> None:
        canvas = Canvas(3, 2, (10, 20, 30))
        canvas.set_px(0, 0, (255, 0, 255))
        png = canvas.encode_png()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        info = png_info(png)
        self.assertEqual((info.width, info.height), (3, 2))
        self.assertEqual(info.color_mode, "rgb8")
        _info, pixels = decode_png(png)
        self.assertEqual(len(pixels), 3 * 2 * 3)
        self.assertEqual(tuple(pixels[0:3]), (255, 0, 255))
        self.assertEqual(tuple(pixels[3:6]), (10, 20, 30))

    def test_rgba_png_info(self) -> None:
        raw = bytes([1, 2, 3, 255]) * (2 * 2)
        png = encode_png(raw, 2, 2, color_type=6)
        info = png_info(png)
        self.assertEqual(info.color_mode, "rgba8")
        _info, pixels = decode_png(png)
        self.assertEqual(len(pixels), 2 * 2 * 4)
        self.assertEqual(pixels[3], 255)

    def test_paeth_filter_decoder(self) -> None:
        # Build a PNG whose scanlines use filter 4 (Paeth) by hand.
        import struct
        import zlib

        width, height, channels = 4, 1, 3
        stride = width * channels
        row = bytes(range(stride))
        # Proper Paeth encoding for a single scanline with an all-zero previous row.
        encoded = bytearray()
        for i, value in enumerate(row):
            left = row[i - channels] if i >= channels else 0
            encoded.append((value - _paeth(left, 0, 0)) & 0xFF)
        filtered = b"\x04" + bytes(encoded)

        def chunk(kind: bytes, data: bytes) -> bytes:
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

        png = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(filtered))
            + chunk(b"IEND", b"")
        )
        _info, pixels = decode_png(png)
        self.assertEqual(pixels, row)

    def test_font_labels_are_distinct_pixels(self) -> None:
        c1 = Canvas(20, 8)
        c2 = Canvas(20, 8)
        w1 = c1.text(0, 0, "V1", (255, 0, 255))
        w2 = c2.text(0, 0, "V2", (0, 255, 255))
        self.assertGreater(w1, 0)
        self.assertNotEqual(c1.to_rgb(), c2.to_rgb())


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


class GeometryTest(unittest.TestCase):
    def test_nearest_integer_scale_repeats_pixels(self) -> None:
        source = Canvas(2, 1)
        source.set_px(0, 0, (1, 2, 3))
        source.set_px(1, 0, (4, 5, 6))
        scaled = scale_nearest(source, 4, 2)
        self.assertEqual(scaled.get_px(0, 0), (1, 2, 3))
        self.assertEqual(scaled.get_px(1, 1), (1, 2, 3))
        self.assertEqual(scaled.get_px(2, 0), (4, 5, 6))
        self.assertEqual(scaled.get_px(3, 1), (4, 5, 6))

    def test_bilinear_dimensions_and_bounds(self) -> None:
        source = draw_tile(0, 1)
        scaled = scale_bilinear(source, 300, 200)
        self.assertEqual((scaled.width, scaled.height), (300, 200))
        for y in range(200):
            for x in range(300):
                self.assertTrue(all(0 <= v <= 255 for v in scaled.get_px(x, y)))

    def test_crop_requires_inside(self) -> None:
        canvas = draw_artwork(1)
        corner = crop_canvas(canvas, PUBLIC_RECT)
        self.assertEqual((corner.width, corner.height), (48, 32))
        self.assertEqual(corner.get_px(0, 0), canvas.get_px(0, 0))
        with self.assertRaises(ValueError):
            crop_canvas(canvas, Rect(0, 0, 999, 1))


class TileFrameTest(unittest.TestCase):
    def _segment_texts(self, version: int = 1) -> list[str]:
        texts = []
        for index in range(TILE_COUNT):
            revision = version if index == 3 else 1
            raw = encode_tile_frame(
                artwork_id=ARTWORK_ID, tile_index=index, tile_count=TILE_COUNT,
                revision=revision, rect=TILE_RECTS[index],
                pixels=draw_tile(index, revision).to_rgb(),
            )
            texts.append(tile_segment_b64(raw))
        return texts

    def test_four_segments_assemble_full_artwork(self) -> None:
        frames = [segment_text_to_frame(t) for t in self._segment_texts(1)]
        result = assemble_frames(frames)
        self.assertEqual(result.artwork_id, ARTWORK_ID)
        self.assertEqual(result.canvas.to_rgb(), draw_artwork(1).to_rgb())

    def test_v2_changes_only_tile3(self) -> None:
        v1_frames = [segment_text_to_frame(t) for t in self._segment_texts(1)]
        v2_texts = self._segment_texts(2)
        v2_frames = [segment_text_to_frame(t) for t in v2_texts]
        v1 = assemble_frames(v1_frames).canvas
        v2 = assemble_frames(v2_frames).canvas
        # Tiles 0-2 identical.
        for index in (0, 1, 2):
            rect = TILE_RECTS[index]
            self.assertEqual(
                crop_canvas(v1, rect).to_rgb(), crop_canvas(v2, rect).to_rgb(),
                f"tile {index} must be unchanged",
            )
        self.assertNotEqual(crop_canvas(v1, TILE_RECTS[3]).to_rgb(),
                            crop_canvas(v2, TILE_RECTS[3]).to_rgb())

    def test_mixed_artwork_frames_are_rejected(self) -> None:
        frames = [segment_text_to_frame(t) for t in self._segment_texts(1)]
        raw = encode_tile_frame(
            artwork_id="ART-OTHER-99", tile_index=0, tile_count=4, revision=1,
            rect=TILE_RECTS[0], pixels=draw_tile(0).to_rgb(),
        )
        frames[0] = segment_text_to_frame(tile_segment_b64(raw))
        with self.assertRaises(Exception):
            assemble_frames(frames)

    def test_missing_tile_is_rejected(self) -> None:
        frames = [segment_text_to_frame(t) for t in self._segment_texts(1)][:3]
        with self.assertRaises(Exception):
            assemble_frames(frames)


class ApprovalPolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.key = load_key(Path(self.temp.name) / "approval.key")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _batch_and_license(self):
        entry = make_approval_entry(
            grant_id="G1", rect_id="R0", rect=PUBLIC_RECT,
            purposes=["public-wall"], profiles=["wall-public-v1"],
            carriers=["signed-bundle"], on_demand_render=False,
            public_hang_revocable=False,
        )
        batch = issue_approval_batch(
            self.key, batch_id="APB-1", authority="studio", plate_id="P1",
            git_repo=".", git_commit="abc", git_branch="main",
            artwork_id=ARTWORK_ID, canvas_width=96, canvas_height=64,
            delivery_rids=["R1"], approvals=[entry],
        )
        claims = verify_approval_batch(self.key, batch)
        lic = issue_license(
            self.key, license_id="LIC-1", license_version=1, batch_id="APB-1",
            plate_id="P1", git_commit="abc", rect_id="R0", rect=PUBLIC_RECT,
            purposes=["public-wall"], profiles=["wall-public-v1"],
            allowed_carriers=["signed-bundle"], holder_wall_id="W1",
            revocable=False,
        )
        return batch, claims, lic, verify_license(self.key, lic)

    def test_valid_credentials_verify(self) -> None:
        _batch, _claims, _lic, lic_claims = self._batch_and_license()
        self.assertEqual(lic_claims["license_id"], "LIC-1")

    def test_tampered_token_rejected(self) -> None:
        batch, *_ = self._batch_and_license()
        tampered = json.loads(json.dumps(batch))
        tampered["token"] = tampered["token"][:-5] + "XXXXX"
        with self.assertRaises(Exception):
            verify_approval_batch(self.key, tampered)

    def test_outer_id_mismatch_rejected(self) -> None:
        batch, *_ = self._batch_and_license()
        batch["batch_id"] = "APB-FORGED"
        with self.assertRaises(Exception):
            verify_approval_batch(self.key, batch)

    def test_purpose_profile_rect_carrier_enforcement(self) -> None:
        _b, _c, _l, claims = self._batch_and_license()
        profile = PROFILES["wall-public-v1"]
        authorize_export(claims, purpose="public-wall", profile=profile,
                          rect=PUBLIC_RECT, carrier="signed-bundle")  # ok
        with self.assertRaises(AuthorizationError) as ctx:
            authorize_export(claims, purpose="internal-review", profile=profile,
                             rect=PUBLIC_RECT, carrier="signed-bundle")
        self.assertEqual(ctx.exception.code, "PURPOSE_NOT_AUTHORIZED")
        with self.assertRaises(AuthorizationError) as ctx:
            authorize_export(claims, purpose="public-wall",
                             profile=PROFILES["native-r0"], rect=PUBLIC_RECT,
                             carrier="signed-bundle")
        self.assertEqual(ctx.exception.code, "PROFILE_NOT_IN_LICENSE")
        with self.assertRaises(AuthorizationError) as ctx:
            authorize_export(claims, purpose="public-wall", profile=profile,
                             rect=FULL_RECT, carrier="signed-bundle")
        self.assertEqual(ctx.exception.code, "RECT_NOT_APPROVED")
        with self.assertRaises(AuthorizationError) as ctx:
            authorize_export(claims, purpose="public-wall", profile=profile,
                             rect=PUBLIC_RECT, carrier="usb-stick")
        self.assertEqual(ctx.exception.code, "CARRIER_NOT_ALLOWED")


class ConfidentialityControlTest(unittest.TestCase):
    def test_replacement_control_is_byte_sensitive_to_leak(self) -> None:
        base = draw_artwork(1)
        variant = draw_artwork(2)  # only undisclosed tile3 changes
        profile = PROFILES["wall-public-v1"]
        real = run_replacement_control(
            name="real", base=base, variant=variant,
            render=lambda c: render_rect_png(c, PUBLIC_RECT, profile), profile=profile,
        )
        self.assertTrue(real.bytes_identical)
        self.assertTrue(real.decoded_pixels_identical)

        control = replace_outside_rect(base, PUBLIC_RECT)
        leaky = run_replacement_control(
            name="leaky", base=base, variant=control,
            render=lambda c: render_rect_png(c, FULL_RECT, profile), profile=profile,
        )
        self.assertFalse(leaky.bytes_identical)
        self.assertTrue(leaky.detects_change)

    def test_public_export_hash_is_stable_across_versions(self) -> None:
        p = PROFILES["wall-public-v1"]
        a = render_rect_png(draw_artwork(1), PUBLIC_RECT, p)
        b = render_rect_png(draw_artwork(2), PUBLIC_RECT, p)
        self.assertEqual(sha256_bytes(a), sha256_bytes(b))


class GitArchiveTest(unittest.TestCase):
    def test_branch_worktree_diff_and_tree_assembly(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        repo = GitArchive(root / "archive").init()
        texts = []
        for index in range(TILE_COUNT):
            raw = encode_tile_frame(
                artwork_id=ARTWORK_ID, tile_index=index, tile_count=TILE_COUNT,
                revision=1, rect=TILE_RECTS[index],
                pixels=draw_tile(index, 1).to_rgb())
            text = tile_segment_b64(raw)
            texts.append(text)
            repo.write_file(repo.tile_path(index), text)
        main_sha = repo.commit_all("original")
        repo.create_branch("compare", "main")
        wt = repo.add_worktree(root / "compare-wt", "compare")
        cw = GitArchive(wt)
        raw2 = encode_tile_frame(
            artwork_id=ARTWORK_ID, tile_index=3, tile_count=TILE_COUNT, revision=2,
            rect=TILE_RECTS[3], pixels=draw_tile(3, 2).to_rgb())
        cw.write_file(cw.tile_path(3), tile_segment_b64(raw2))
        cmp_sha = cw.commit_all("replace tile3")
        self.assertTrue(repo.is_ancestor(main_sha, cmp_sha))
        statuses = {s.path: s.status for s in repo.name_status("main", "compare")}
        self.assertEqual(statuses[repo.tile_path(3)], "M")
        for i in (0, 1, 2):
            self.assertEqual(repo.blob_sha("main", repo.tile_path(i)),
                             repo.blob_sha("compare", repo.tile_path(i)))
        self.assertNotEqual(repo.blob_sha("main", repo.tile_path(3)),
                            repo.blob_sha("compare", repo.tile_path(3)))
        tree = cw.assemble_tree("HEAD")
        self.assertEqual(tree.revisions[3], 2)
        self.assertEqual(tree.canvas.to_rgb(), draw_artwork(2).to_rgb())


class ScenarioIntegrationTest(unittest.TestCase):
    """Run the full desk scenario once in a temp root and audit the report."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name) / "desk-run"
        import desk_demo  # noqa: E402

        cls.report = desk_demo.DeskScenario(cls.root, verbose=False).run()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def test_report_all_checks_passed(self) -> None:
        self.assertTrue(self.report["ok"])
        self.assertGreaterEqual(self.report["checks_passed"], 50)

    def test_all_carrier_verdicts_ok(self) -> None:
        for key in ("public_bundle", "internal_vault", "external_offline_bundle"):
            verdict = self.report["verdicts"][key]
            self.assertTrue(verdict["ok"], (key, [c for c in verdict["checks"] if not c["ok"]]))

    def test_confidentiality_audit(self) -> None:
        audit = self.report["confidentiality_audit"]
        self.assertTrue(audit["ok"])
        by_name = {e["name"]: e for e in audit["experiments"]}
        self.assertTrue(by_name["E1-version-swap-tile3-v1-to-v2"]["bytes_identical"])
        self.assertTrue(by_name["E2-replace-all-undisclosed-pixels"]["bytes_identical"])
        self.assertTrue(by_name["E3-leaky-fullframe-negative-control"]["detects_change"])
        self.assertTrue(audit["byte_identical_reexport_from_v2_compare_tree"])
        self.assertEqual(audit["delivered_png_sha256"],
                         audit["v2_reexport_png_sha256"])

    def test_git_comparison_lineage_and_change_range(self) -> None:
        git = self.report["git"]
        self.assertTrue(git["ancestor"])
        statuses = {item["path"]: item["status"] for item in git["name_status"]}
        self.assertEqual(statuses["tiles/tile-3.frame.b64"], "M")
        change = git["change_range"]
        self.assertEqual(change["rect"], {"x": 48, "y": 32, "w": 48, "h": 32})
        self.assertEqual(change["pixel_diff_outside_change_rect"], 0)
        self.assertGreater(change["pixel_diff_inside_change_rect"]["differing_pixels"], 0)

    def test_final_hour_decisions_recorded(self) -> None:
        fh = self.report["final_hour"]
        self.assertFalse(fh["external_offline_attempt"]["accepted"])
        self.assertEqual(fh["external_offline_attempt"]["code"], "PROFILE_NOT_IN_LICENSE")
        self.assertFalse(fh["cancel_attempt"]["accepted"])
        self.assertEqual(fh["cancel_attempt"]["code"], "PUBLIC_HANG_IRREVOCABLE")
        codes = {n["code"] for n in self.report["negative_checks"]}
        self.assertIn("RENDER_GRANT_ALREADY_USED", codes)
        self.assertIn("PURPOSE_NOT_AUTHORIZED", codes)
        self.assertIn("RECT_NOT_APPROVED", codes)

    def test_publish_artifacts_real_pngs(self) -> None:
        pub = self.root / "carriers" / "public-hang" / "publish.png"
        info = png_info(pub.read_bytes())
        self.assertEqual((info.width, info.height), (144, 96))
        self.assertEqual(info.color_mode, "rgb8")
        lm = self.root / "last-hour" / "wall-internal-lastminute-300x200.png"
        info_lm = png_info(lm.read_bytes())
        self.assertEqual((info_lm.width, info_lm.height), (300, 200))
        report_file = self.root / "reports" / "scenario-report.json"
        self.assertTrue(report_file.exists())
        json.loads(report_file.read_text(encoding="utf-8"))

    def test_cli_verify_bundle_subprocess(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        proc = subprocess.run(
            [sys.executable, "-m", "image_desk", "verify-bundle",
             "--bundle", str(self.root / "carriers" / "public-hang")],
            cwd=ROOT, env=env, text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        verdict = json.loads(proc.stdout)
        self.assertTrue(verdict["ok"])


class DeskDemoSubprocessTest(unittest.TestCase):
    def test_desk_demo_script_passes(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "desk_demo.py"),
             "--root", str(Path(temp.name) / "desk-run")],
            cwd=ROOT, env=env, text=True, capture_output=True, timeout=240,
        )
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout[-2000:]}\nstderr={proc.stderr[-2000:]}")
        self.assertIn("DESK DEMO PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
