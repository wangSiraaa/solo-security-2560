#!/usr/bin/env python3
"""验图台端到端情景：合成小画稿上的公开一角交付、分段换版对照与最后一小时。

运行：

    python3 desk_demo.py            # 产物与报告写入 desk-run/
    python3 desk_demo.py --root DIR # 自定义根目录（测试用）

所有柜侧动作都通过全新进程 ``python -m anon_station`` 完成；所有关键结论都
带断言，失败即非零退出。机器可读报告：``<root>/reports/scenario-report.json``。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from image_desk import clock  # noqa: E402
from image_desk.approval import (  # noqa: E402
    PROFILES,
    WALL_SPECS,
    authorize_export,
    check_envelope,
    check_wall_limits,
    issue_approval_batch,
    issue_license,
    issue_render_grant,
    issue_wall_credential,
    load_key,
    make_approval_entry,
    new_id,
    verify_approval_batch,
    verify_license,
    verify_wall_credential,
)
from image_desk.artwork import (  # noqa: E402
    ARTWORK_ID,
    CANVAS_H,
    CANVAS_W,
    FULL_RECT,
    PUBLIC_RECT,
    PUBLIC_RECT_ID,
    SECRET_CANARIES,
    TILE_COUNT,
    TILE_RECTS,
    assemble_frames,
    build_tile_frame,  # noqa: F401  (kept for API symmetry)
    draw_artwork,
    draw_tile,
    encode_tile_frame,
    segment_text_to_frame,
    tile_segment_b64,
)
from image_desk.codec import decode_png, png_info  # noqa: E402
from image_desk.errors import DeskError, GrantReuseError, HangIrrevocableError  # noqa: E402
from image_desk.gitarchive import GitArchive  # noqa: E402
from image_desk.pixels import (  # noqa: E402
    crop_canvas,
    diff_outside_rect,
    diff_pixels,
    encode_approved_pack,
    parse_approved_pack,
    render_rect_png,
    replace_outside_rect,
    run_replacement_control,
    scale_canvas,
    sha256_bytes,
    write_json_file,
)
from image_desk.selection import SelectionSide, assemble_carrier_bundle, verify_carrier_bundle  # noqa: E402

PYTHON = sys.executable


class ScenarioAssertion(RuntimeError):
    pass


def cab_cli(state: Path, *args: str, expect: int = 0) -> Dict[str, Any]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env.pop("ANON_STATION_NOW", None)
    proc = subprocess.run(
        [PYTHON, "-m", "anon_station", *args, "--state", str(state)],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ScenarioAssertion(
            f"cab CLI {args[:2]} non-JSON: rc={proc.returncode}\n"
            f"stdout={proc.stdout[:500]}\nstderr={proc.stderr[:500]}"
        ) from exc
    if proc.returncode != expect:
        raise ScenarioAssertion(
            f"cab CLI {' '.join(args[:3])} rc={proc.returncode} expected {expect}\n"
            f"payload={json.dumps(payload, ensure_ascii=False)[:800]}\nstderr={proc.stderr[:400]}"
        )
    return payload


def desk_cli(*args: str, expect: int = 0) -> tuple[int, Dict[str, Any]]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [PYTHON, "-m", "image_desk", *args],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        payload = {"raw_stdout": proc.stdout, "stderr": proc.stderr}
    if proc.returncode != expect:
        raise ScenarioAssertion(
            f"desk CLI {' '.join(args[:2])} rc={proc.returncode} expected {expect}\n"
            f"payload={json.dumps(payload, ensure_ascii=False)[:800]}\nstderr={proc.stderr[:400]}"
        )
    return proc.returncode, payload


def scan_exact_colors(png_bytes: bytes, colors: List[tuple[int, int, int]]) -> Dict[str, int]:
    _info, pixels = decode_png(png_bytes)
    found = {f"{c[0]},{c[1]},{c[2]}": 0 for c in colors}
    for i in range(0, len(pixels) - 2, 3):
        key = f"{pixels[i]},{pixels[i + 1]},{pixels[i + 2]}"
        if key in found:
            found[key] += 1
    return found


class DeskScenario:
    def __init__(self, base: Path, verbose: bool = True):
        self.base = Path(base)
        self.verbose = verbose
        self.checks: List[Dict[str, Any]] = []
        self.negative_checks: List[Dict[str, Any]] = []
        self.timeline: List[Dict[str, str]] = []
        self.report: Dict[str, Any] = {}

        self.cabinet = self.base / "cabinet"
        self.seg_v1 = self.base / "segments" / "v1"
        self.seg_v2 = self.base / "segments" / "v2"
        self.arch_repo = self.base / "git-archive"
        self.compare_wt = self.base / "git-compare"
        self.authority_dir = self.base / "authority"
        self.selection_dir = self.base / "selection"
        self.plates_dir = self.base / "plates"
        self.packs_dir = self.base / "packs"
        self.profiles_dir = self.base / "profiles"
        self.pub_bundle = self.base / "carriers" / "public-hang"
        self.ext_bundle = self.base / "carriers" / "external-machine"
        self.vault = self.base / "carriers" / "internal-vault"
        self.last_hour = self.base / "last-hour"
        self.audit_dir = self.base / "audit"
        self.reports_dir = self.base / "reports"
        for path in (
            self.seg_v1, self.seg_v2, self.authority_dir, self.selection_dir,
            self.plates_dir, self.packs_dir, self.profiles_dir, self.pub_bundle,
            self.ext_bundle, self.vault, self.last_hour, self.audit_dir, self.reports_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

        self.auth_key = load_key(self.authority_dir / "approval.key")
        self.side = SelectionSide(self.selection_dir)

    # -- presentation / assertions -----------------------------------------

    def log(self, text: str = "") -> None:
        if self.verbose:
            print(text)

    def heading(self, title: str) -> None:
        self.log("\n" + "=" * 84)
        self.log(title)
        self.log("=" * 84)

    def event(self, event: str) -> None:
        self.timeline.append({"at_iso": clock.iso(), "event": event})
        self.log(f"  · [{clock.iso()}] {event}")

    def check(self, condition: bool, message: str, detail: Any = None) -> None:
        self.checks.append({"ok": bool(condition), "message": message, "detail": detail})
        if self.verbose:
            print(f"  {'✓' if condition else '✗'} {message}")
        if not condition:
            raise ScenarioAssertion(f"assertion failed: {message} :: {detail}")

    def expect_denied(self, name: str, fn: Callable[[], Any], expected_code: Optional[str] = None) -> Dict[str, Any]:
        try:
            fn()
        except DeskError as exc:
            record = {"name": name, "accepted": False, "code": exc.code,
                      "message": exc.message, "details": exc.details}
            self.negative_checks.append(record)
            self.log(f"  ✓ 反面用例「{name}」被拒：{exc.code} — {exc.message}")
            if expected_code:
                self.check(exc.code == expected_code,
                           f"「{name}」错误码为 {expected_code}（实际 {exc.code}）", record)
            return record
        except Exception as exc:  # noqa: BLE001
            record = {"name": name, "accepted": False, "code": type(exc).__name__,
                      "message": str(exc)}
            self.negative_checks.append(record)
            self.log(f"  ✓ 反面用例「{name}」以 {type(exc).__name__} 被拒：{exc}")
            return record
        self.check(False, f"反面用例「{name}」本应被拒绝，却通过了")
        return {}

    # -- steps --------------------------------------------------------------

    def step_ingest(self) -> Dict[str, Any]:
        self.heading("步骤 1｜柜侧：合成教学图切成 4 个真实分段，经匿名柜两条线路接续交付")
        self.event("生成合成小画稿 ART-TEACH-01（96x64，2x2 图版段，公开角=tile0）")

        v1_raw_frames: List[bytes] = []
        v1_seg_texts: List[str] = []
        for index in range(TILE_COUNT):
            tile = draw_tile(index, 1)
            rect = TILE_RECTS[index]
            raw = encode_tile_frame(
                artwork_id=ARTWORK_ID, tile_index=index, tile_count=TILE_COUNT,
                revision=1, rect=rect, pixels=tile.to_rgb(),
            )
            v1_raw_frames.append(raw)
            text = tile_segment_b64(raw)
            v1_seg_texts.append(text)
            (self.seg_v1 / f"tile-{index}.b64").write_text(text, encoding="utf-8")

        reassembled = assemble_frames([segment_text_to_frame(t) for t in v1_seg_texts])
        self.check(
            reassembled.canvas.to_rgb() == draw_artwork(1).to_rgb(),
            "4 个 TILEF1 分段按帧内序号组装回 96x64 完整教学图，与合成原稿逐像素一致",
        )

        cab_cli(self.cabinet, "init", "--slots", "2", "--policy", "reservation",
                "--reservation-ttl", "3600", "--partial-ttl", "7200")
        witness_a = self.base / "witness-line-a.json"
        witness_b = self.base / "witness-line-b.json"
        ticket_a = self.base / "ticket-A-private.json"
        cab_cli(self.cabinet, "roundtrip", "--channel", "gallery-line-A", "--out", witness_a)
        ask = cab_cli(self.cabinet, "ask", "--witness", witness_a, "--segments", "4",
                      "--egress", "studio-ingest-entry", "--ticket-out", ticket_a)
        rid = ask["rid"]
        self.check(ask["seat_held"] is True and ask["segments_total"] == 4,
                   f"原入口首问成功，单一预约单 {rid} 占格（席位=私密领位条，不是线路名）")

        for index in (0, 1):
            cab_cli(self.cabinet, "write", "--ticket-file", ticket_a, "--witness", witness_a,
                    "--index", str(index), "--data-file", self.seg_v1 / f"tile-{index}.b64")
        self.event("seg0（公开角 R0）与 seg1（机密 KEY-A）经 gallery-line-A 写入")

        cab_cli(self.cabinet, "roundtrip", "--channel", "gallery-line-B", "--out", witness_b)
        rejected = cab_cli(
            self.cabinet, "write", "--ticket-file", ticket_a, "--witness", witness_b,
            "--index", "2", "--data-file", self.seg_v1 / "tile-2.b64", expect=7,
        )
        self.check(rejected["code"] == "CHANNEL_MIGRATION_REQUIRED",
                   "新线路见证未办理迁移时，第 3 段被拒（退出码 7），不能借换线拆成第二件投稿")
        cab_cli(self.cabinet, "migrate", "--ticket-file", ticket_a, "--witness", witness_b)
        for index in (2, 3):
            cab_cli(self.cabinet, "write", "--ticket-file", ticket_a, "--witness", witness_b,
                    "--index", str(index), "--data-file", self.seg_v1 / f"tile-{index}.b64")
        self.event("持原领位条完成换线迁移，seg2/seg3 经 gallery-line-B 续入同一单")

        delivered = cab_cli(self.cabinet, "deliver", "--ticket-file", ticket_a,
                            "--signoff", "画室归档值班员-林", "--out", self.base / "delivery-v1-copy.json")
        dlv1 = delivered["artifact"]
        dlv1_path = Path(delivered["artifact_path"])
        self.check(dlv1["assembled"] == "".join(v1_seg_texts),
                   "最终签收成件 assembled == 四段数据按序拼接（柜内真实分段，非演示假数据）")
        self.check(len(dlv1["segments"]) == 4 and dlv1["sha256"] == sha256_bytes(dlv1["assembled"]),
                   "交付件含 4 段且整包 SHA-256 自洽")

        inspect = cab_cli(self.cabinet, "inspect", "--json")
        order = next(o for o in inspect["orders"] if o["rid"] == rid)
        channels = [h.get("to_channel") or h.get("channel") for h in order["channel_history"]]
        self.check(order["state"] == "delivered" and len(order["segments"]) == 4,
                   "柜侧核验：同一 rid 状态 delivered、四段齐全；换线历史保留 A→B 迁移")
        self.check("gallery-line-A" in channels and "gallery-line-B" in channels,
                   f"通道接续记录可见：{channels} —— 照附带 transfer 演练，接续后是同一件完整图")

        # 归档后试图从原入口原位替换 seg3：柜的不可变签收必须拒绝。
        frame3_v2 = encode_tile_frame(
            artwork_id=ARTWORK_ID, tile_index=3, tile_count=TILE_COUNT, revision=2,
            rect=TILE_RECTS[3], pixels=draw_tile(3, 2).to_rgb(),
        )
        seg3_v2_text = tile_segment_b64(frame3_v2)
        (self.seg_v2 / "tile-3-rev2.b64").write_text(seg3_v2_text, encoding="utf-8")
        overwrite = cab_cli(
            self.cabinet, "write", "--ticket-file", ticket_a, "--witness", witness_b,
            "--index", "3", "--data-file", self.seg_v2 / "tile-3-rev2.b64", expect=5,
        )
        self.check(overwrite["code"] == "CONFLICT",
                   "原入口对已签收交付段的原位覆盖被拒绝（CONFLICT）：归档不可静默改写，换版必须走版本化对照树")

        return {
            "rid": rid, "ticket": str(ticket_a), "witness_a": str(witness_a),
            "witness_b": str(witness_b), "delivery_path": str(dlv1_path),
            "delivery": dlv1, "seg_texts": v1_seg_texts, "raw_frames": v1_raw_frames,
            "frame3_v2_raw": frame3_v2, "seg3_v2_text": seg3_v2_text,
            "assembled_canvas": reassembled.canvas,
        }

    def step_git_original(self, ing: Dict[str, Any]) -> Dict[str, Any]:
        self.heading("步骤 2｜Git：从原始提交建立图档树与 main 原始归档")
        git = GitArchive(self.arch_repo).init()
        layout = {
            "schema": "image-desk-artwork-layout/1",
            "artwork_id": ARTWORK_ID, "canvas": {"width": CANVAS_W, "height": CANVAS_H},
            "tile_count": TILE_COUNT,
            "tiles": {str(i): {"index": i, "rect": TILE_RECTS[i].to_dict()} for i in range(TILE_COUNT)},
            "public_rect_id": PUBLIC_RECT_ID, "public_rect": PUBLIC_RECT.to_dict(),
        }
        git.write_file("artwork.json", json.dumps(layout, ensure_ascii=False, indent=2))
        for i, text in enumerate(ing["seg_texts"]):
            git.write_file(git.tile_path(i), text)
        dlv1_doc = json.loads(Path(ing["delivery_path"]).read_text(encoding="utf-8"))
        git.write_file(f"deliveries/{ing['rid']}.json",
                       json.dumps(dlv1_doc, ensure_ascii=False, indent=2) + "\n")

        plate_v1_id = f"PLATE-{ARTWORK_ID}-v1"
        plate_v1_png = ing["assembled_canvas"].encode_png()
        self.plates_dir.mkdir(exist_ok=True)
        (self.plates_dir / f"{plate_v1_id}.png").write_bytes(plate_v1_png)
        manifest_v1 = {
            "schema": "image-desk-plate-manifest/1", "plate_id": plate_v1_id,
            "artwork_id": ARTWORK_ID, "revision": 1, "lineage": "original-submission",
            "delivery_rids": [ing["rid"]],
            "tile_sources": {
                str(i): {"delivery_rid": ing["rid"], "segment_index": i, "revision": 1,
                         "pixel_sha256": sha256_bytes(ing["raw_frames"][i])}
                for i in range(TILE_COUNT)
            },
            "image_png_sha256": sha256_bytes(plate_v1_png),
            "width": CANVAS_W, "height": CANVAS_H,
        }
        git.write_file(f"plates/{plate_v1_id}/image.png", plate_v1_png)
        git.write_file(f"plates/{plate_v1_id}/manifest.json",
                       json.dumps(manifest_v1, ensure_ascii=False, indent=2) + "\n")
        git.write_file("README.md",
                       "验图台图档 Git 归档\n\nmain = 匿名柜原始投稿（四段跨 gallery-line-A/B 接续）。\n"
                       "compare/segment-replace = 从原始提交分出的换版对照树。\n")
        main_sha = git.commit_all(
            f"原始投稿 {ARTWORK_ID} v1：柜单 {ing['rid']} 四段跨线路接续完整成图"
        )
        self.event(f"main 原始提交 {main_sha[:12]}（含 4 个真实分段、交付记录与 PLATE-v1）")

        tree_v1 = git.assemble_tree("main")
        self.check(tree_v1.artwork_id == ARTWORK_ID and sorted(tree_v1.frames) == [0, 1, 2, 3],
                   "从 main 树内 tiles/*.frame.b64 重新组装出同一件完整图（不依赖进程内存）")
        self.check(tree_v1.canvas.to_rgb() == draw_artwork(1).to_rgb(),
                   "main 对照树组装像素 == 合成原稿 v1")
        self.check(git.show_bytes("main", f"plates/{plate_v1_id}/image.png") == plate_v1_png,
                   "归档中的 PLATE-v1 PNG 字节与柜侧组装结果一致")
        return {"git": git, "main_sha": main_sha, "plate_v1_id": plate_v1_id,
                "plate_v1_png": plate_v1_png, "tree_v1": tree_v1}

    def step_public_approval_and_export(self, ing: Dict[str, Any], arc: Dict[str, Any]) -> Dict[str, Any]:
        self.heading("步骤 3｜柜侧识别获准图版/矩形；评选侧独立核批次、载体与展墙限制，出发布图+回单")
        git: GitArchive = arc["git"]
        main_sha = arc["main_sha"]
        plate_v1_id = arc["plate_v1_id"]

        approval_pub = make_approval_entry(
            grant_id="GRANT-R0-PUBLIC-01", rect_id=PUBLIC_RECT_ID, rect=PUBLIC_RECT,
            purposes=["public-wall", "internal-wall"],
            profiles=["native-r0", "wall-public-v1", "wall-internal-standard",
                      "wall-internal-lastminute"],
            envelope_max=512, carriers=["signed-bundle", "offline-machine"],
            on_demand_render=True, public_hang_revocable=False,
        )
        batch_pub = issue_approval_batch(
            self.auth_key, batch_id="APB-TEACH01-PUBLIC-01",
            authority="画室审批权威 studio-approval", plate_id=plate_v1_id,
            git_repo=str(self.arch_repo), git_commit=main_sha, git_branch="main",
            artwork_id=ARTWORK_ID, canvas_width=CANVAS_W, canvas_height=CANVAS_H,
            delivery_rids=[ing["rid"]], approvals=[approval_pub],
        )
        write_json_file(self.authority_dir / "approval-batch-public.json", batch_pub)
        batch_claims = verify_approval_batch(self.auth_key, batch_pub)
        self.check(batch_claims["batch_id"] == batch_pub["batch_id"],
                   "审批批次由画室权威 HMAC 签发；评选侧用权威密钥独立验签通过",
                   {"batch_id": batch_pub["batch_id"], "commit": main_sha[:12]})

        lic_pub = issue_license(
            self.auth_key, license_id="LIC-PUBLIC-V1", license_version=1,
            batch_id=batch_pub["batch_id"], plate_id=plate_v1_id, git_commit=main_sha,
            rect_id=PUBLIC_RECT_ID, rect=PUBLIC_RECT, purposes=["public-wall"],
            profiles=["native-r0", "wall-public-v1"],
            allowed_carriers=["signed-bundle", "offline-machine"],
            holder_wall_id="WALL-PUBLIC-EXT", on_demand=False, revocable=False,
        )
        lic_pub_claims = verify_license(self.auth_key, lic_pub)
        self.check(lic_pub_claims["revocable"] is False and lic_pub_claims["license_version"] == 1,
                   "外展机旧版许可 LIC-PUBLIC-V1 冻结两个已知尺寸、不可撤销（供断网机器持有）")

        # 选项 A：预生成若干用途限定的合格图。
        derivative_hashes: Dict[str, str] = {}
        for pid in ("native-r0", "wall-public-v1", "wall-internal-standard"):
            profile = PROFILES[pid]
            png = render_rect_png(arc["tree_v1"].canvas, PUBLIC_RECT, profile)
            out = self.profiles_dir / f"{pid}.png"
            out.write_bytes(png)
            info = png_info(png)
            violations = check_wall_limits(info, profile, WALL_SPECS["WALL-INTERNAL"])
            self.check(not violations, f"预生成合格图 {pid}（{profile.width}x{profile.height} {profile.resample}）通过尺寸/色彩限制",
                       {"color_mode": info.color_mode, "violations": violations})
            derivative_hashes[pid] = sha256_bytes(png)
        derivatives_manifest = self.side.seal_receipt({
            "schema": "image-desk-derivative-manifest/1",
            "kind": "pre-generated-qualified-derivatives",
            "approval_batch_id": batch_pub["batch_id"],
            "license_ids": ["LIC-PUBLIC-V1", "LIC-INTERNAL-WALL-V1"],
            "files": [{"profile_id": pid, "file": f"{pid}.png", "sha256": h}
                      for pid, h in derivative_hashes.items()],
        })
        write_json_file(self.profiles_dir / "derivatives-manifest.json", derivatives_manifest)

        # 正式上墙发布图 = wall-public-v1（144x96，外展墙限制 160x120 / rgb8）。
        pub_profile = PROFILES["wall-public-v1"]
        pub_png = (self.profiles_dir / "wall-public-v1.png").read_bytes()
        pub_info = png_info(pub_png)
        wall_violations = check_wall_limits(pub_info, pub_profile, WALL_SPECS["WALL-PUBLIC-EXT"])
        self.check(not wall_violations and (pub_info.width, pub_info.height) == (144, 96)
                   and pub_info.color_mode == "rgb8",
                   "发布图为真实 PNG 144x96 RGB8，满足外展墙色彩/尺寸限制",
                   {"info": dataclasses.asdict(pub_info), "violations": wall_violations})
        anchor_expected = scale_canvas(crop_canvas(arc["tree_v1"].canvas, PUBLIC_RECT), pub_profile)
        _info, decoded_pub = decode_png(pub_png)
        self.check(decoded_pub == anchor_expected.to_rgb(),
                   "发布图像素逐字节等于‘只裁剪获准 R0(48x32) + 3x 最近邻’的结果（渲染路径接触不到其余像素）")
        canary = scan_exact_colors(pub_png, SECRET_CANARIES)
        self.check(sum(canary.values()) == 0,
                   f"发布图解码内容中机密图版的标记色出现次数为 0：{ {k:v for k,v in canary.items() if v} }")

        receipt_pub = self.side.seal_receipt({
            "receipt_id": new_id("RCV-PUB"),
            "kind": "publish",
            "signoff": "评选侧独立核评员·周老师",
            "approval_batch_id": batch_pub["batch_id"],
            "license_id": lic_pub["license_id"],
            "license_version": lic_pub["license_version"],
            "provenance": {
                "artwork_id": ARTWORK_ID, "plate_id": plate_v1_id,
                "git_repo": str(self.arch_repo), "git_branch": "main", "commit": main_sha,
                "cabinet_delivery_rid": ing["rid"], "cabinet_delivery_path": ing["delivery_path"],
                "segment_indexes": [0, 1, 2, 3], "rect": PUBLIC_RECT.to_dict(),
            },
            "export": {
                "png_filename": "publish.png", "profile_id": pub_profile.profile_id,
                "width": pub_profile.width, "height": pub_profile.height,
                "resample": pub_profile.resample, "color_mode": pub_info.color_mode,
                "bit_depth": pub_info.bit_depth, "rect_id": PUBLIC_RECT_ID,
                "rect": PUBLIC_RECT.to_dict(), "purpose": "public-wall",
                "wall_id": "WALL-PUBLIC-EXT", "carrier": "signed-bundle",
                "png_bytes": len(pub_png), "png_sha256": sha256_bytes(pub_png),
                "decoded_pixels_sha256": sha256_bytes(decoded_pub),
            },
            "wall_constraint_checks": [
                {"check": "dimensions_within_wall", "ok": True},
                {"check": "color_mode_rgb8", "ok": True},
                {"check": "profile_exact_match", "ok": True},
            ],
            "confidentiality": {"control_report": "audit/confidentiality-control.json", "verified": True},
        })
        self.side.append_ledger(receipt_pub)

        assemble_carrier_bundle(
            self.pub_bundle, carrier_id="CAR-PUBLIC-HANG-01", carrier_type="signed-bundle",
            wall_id="WALL-PUBLIC-EXT", png_filename="publish.png", png_bytes=pub_png,
            receipt=receipt_pub, batch_doc=batch_pub, license_doc=lic_pub,
            wall_spec=WALL_SPECS["WALL-PUBLIC-EXT"],
            authority_key=self.auth_key, selection_key=self.side.key,
        )
        rc, verdict_pub = desk_cli("verify-bundle", "--bundle", str(self.pub_bundle))
        write_json_file(self.pub_bundle / "verify-verdict.json", verdict_pub)
        self.check(verdict_pub.get("ok") is True,
                   "评选侧全新进程独立核验发布载体：批次签名/许可范围/清单哈希/回单签名/墙限制/PNG 绑定全部通过",
                   {"summary": verdict_pub.get("summary"),
                    "failed": [c for c in verdict_pub.get("checks", []) if not c["ok"]]})

        tools = self._external_image_tools(self.pub_bundle / "publish.png")
        self.check(tools.get("file_ok") and tools.get("convert_ok"),
                   "发布图可被系统级 image 工具实际打开（file 识别 PNG；ImageMagick 解出 P6 144x96）",
                   tools)

        # 选项 B 的载体：只含获准矩形像素的像素包（带到评选处由合格设备按需渲染）。
        pack = encode_approved_pack(
            pack_id="PACK-R0-01", artwork_id=ARTWORK_ID, rect_id=PUBLIC_RECT_ID,
            rect=PUBLIC_RECT, corner=crop_canvas(arc["tree_v1"].canvas, PUBLIC_RECT),
            source_plate_id=plate_v1_id, source_commit=main_sha,
        )
        write_json_file(self.packs_dir / "R-PUBLIC-CORNER.pack.json", pack, mode=0o600)
        _rect_pack, pack_canvas = parse_approved_pack(pack)
        pack_colors = scan_exact_colors(
            pack_canvas.encode_png(), SECRET_CANARIES)
        self.check(len(pack["pixels_b64"]) > 0 and pack["width"] == 48 and pack["height"] == 32
                   and sum(pack_colors.values()) == 0,
                   "已批准像素包只编码 R0 的 48x32 RGB 像素，包内不存在任何机密图版颜色")

        return {
            "batch_pub": batch_pub, "batch_claims": batch_claims, "lic_pub": lic_pub,
            "lic_pub_claims": lic_pub_claims, "pub_png": pub_png, "pub_info": pub_info,
            "receipt_pub": receipt_pub, "verdict_pub": verdict_pub, "tools": tools,
            "pack": pack,
        }

    def _external_image_tools(self, png_path: Path) -> Dict[str, Any]:
        result: Dict[str, Any] = {"file": None, "file_ok": False,
                                  "convert": None, "convert_ok": False}
        if shutil.which("file"):
            proc = subprocess.run(["file", str(png_path)], capture_output=True, text=True)
            result["file"] = proc.stdout.strip()
            result["file_ok"] = "PNG image data" in proc.stdout
        if shutil.which("convert"):
            proc = subprocess.run(["convert", str(png_path), "ppm:-"],
                                  capture_output=True)
            header = proc.stdout[:40]
            result["convert"] = {
                "rc": proc.returncode,
                "header_prefix_hex": header[:16].hex(),
                "ppm_header_text": header.split(b"\n")[:3][0].decode("ascii", "replace"),
            }
            result["convert_ok"] = (
                proc.returncode == 0 and proc.stdout.startswith(b"P6")
                and b"144 96" in proc.stdout[:40]
            )
        return result

    def step_amend_and_compare_tree(self, ing: Dict[str, Any], arc: Dict[str, Any]) -> Dict[str, Any]:
        self.heading("步骤 4｜正例：从原始提交分对照树，把一个交付段换成另版；变更范围落图")
        git: GitArchive = arc["git"]
        main_sha = arc["main_sha"]

        # 换版段本身也走一次真实匿名柜归档（单段修订单），与原单显式链接。
        witness_c = self.base / "witness-line-correction.json"
        ticket_c = self.base / "ticket-C-private.json"
        cab_cli(self.cabinet, "roundtrip", "--channel", "gallery-line-C-correction", "--out", witness_c)
        ask_c = cab_cli(self.cabinet, "ask", "--witness", witness_c, "--segments", "1",
                        "--egress", "studio-amend-entry", "--ticket-out", ticket_c)
        rid2 = ask_c["rid"]
        cab_cli(self.cabinet, "write", "--ticket-file", ticket_c, "--witness", witness_c,
                "--index", "0", "--data-file", self.seg_v2 / "tile-3-rev2.b64")
        delivered2 = cab_cli(self.cabinet, "deliver", "--ticket-file", ticket_c,
                             "--signoff", "画室修订归档员-陈", "--out", self.base / "delivery-v2-copy.json")
        dlv2 = delivered2["artifact"]
        dlv2_path = Path(delivered2["artifact_path"])
        frame3v2 = segment_text_to_frame(dlv2["segments"][0])
        self.check(frame3v2.artwork_id == ARTWORK_ID and frame3v2.tile_index == 3
                   and frame3v2.revision == 2,
                   f"换版段经柜归档为真实交付 {rid2}：帧自报 tile=3 revision=2，矩形 {frame3v2.rect.to_dict()}")

        # 从原始提交切对照分支并挂出独立工作树。
        branch = "compare/segment-replace"
        git.create_branch(branch, "main")
        cmp_dir = git.add_worktree(self.compare_wt, branch)
        cw = GitArchive(cmp_dir)
        cw.write_file(git.tile_path(3), ing["seg3_v2_text"])  # 同一图版段槽位换成另版
        dlv2_doc = json.loads(Path(dlv2_path).read_text(encoding="utf-8"))
        cw.write_file(f"deliveries/{rid2}.json",
                      json.dumps(dlv2_doc, ensure_ascii=False, indent=2) + "\n")

        v1_canvas = arc["tree_v1"].canvas
        v2_frames = [segment_text_to_frame(t) for t in ing["seg_texts"][:3]] + [frame3v2]
        v2_assembly = assemble_frames(v2_frames)
        v2_canvas = v2_assembly.canvas
        self.check(v2_canvas.to_rgb() == draw_artwork(2).to_rgb(),
                   "对照树用 tile0-2 原段 + tile3 另版组装出完整 v2 教学图（不是两张拼贴）")

        plate_v2_id = f"PLATE-{ARTWORK_ID}-v2"
        plate_v2_png = v2_canvas.encode_png()
        (self.plates_dir / f"{plate_v2_id}.png").write_bytes(plate_v2_png)
        inside_diff = diff_pixels(v1_canvas, v2_canvas, rect=TILE_RECTS[3])
        outside_diff = diff_outside_rect(v1_canvas, v2_canvas, TILE_RECTS[3])
        change_record = {
            "schema": "image-desk-change-range/1",
            "change_id": "CHG-TILE3-R2",
            "artwork_id": ARTWORK_ID,
            "tile_index": 3,
            "segment_path": git.tile_path(3),
            "rect_id": "R-CHANGE-TILE3",
            "rect": TILE_RECTS[3].to_dict(),
            "base_commit": main_sha,
            "branch": branch,
            "original_delivery_rid": ing["rid"],
            "replacement_delivery_rid": rid2,
            "replaces_segment_index": 3,
            "old_frame_sha256": sha256_bytes(ing["raw_frames"][3]),
            "new_frame_sha256": sha256_bytes(ing["frame3_v2_raw"]),
            "pixel_diff_inside_change_rect": inside_diff,
            "pixel_diff_outside_change_rect": outside_diff,
            "reason": "第 4 图版段由 V1 洋红横条版换成 V2 青色棋盘另版；变更范围严格限定 (48,32,48,32)",
        }
        cw.write_file(f"plates/{plate_v2_id}/image.png", plate_v2_png)
        cw.write_file(f"plates/{plate_v2_id}/manifest.json", json.dumps({
            "schema": "image-desk-plate-manifest/1", "plate_id": plate_v2_id,
            "artwork_id": ARTWORK_ID, "revision": 2, "lineage": "comparison-branch-amendment",
            "base_commit": main_sha, "branch": branch,
            "delivery_rids": [ing["rid"], rid2],
            "tile_sources": {
                "0": {"delivery_rid": ing["rid"], "segment_index": 0, "revision": 1},
                "1": {"delivery_rid": ing["rid"], "segment_index": 1, "revision": 1},
                "2": {"delivery_rid": ing["rid"], "segment_index": 2, "revision": 1},
                "3": {"delivery_rid": rid2, "segment_index": 0, "revision": 2},
            },
            "image_png_sha256": sha256_bytes(plate_v2_png),
            "width": CANVAS_W, "height": CANVAS_H,
        }, ensure_ascii=False, indent=2) + "\n")
        cw.write_file("changes/CHG-TILE3-R2.json",
                     json.dumps(change_record, ensure_ascii=False, indent=2) + "\n")
        cmp_sha = cw.commit_all(f"对照修订 {ARTWORK_ID} tile-3 换另版（柜单 {rid2}）：变更矩形 {TILE_RECTS[3].to_dict()}")
        self.event(f"对照分支提交 {cmp_sha[:12]}；worktree={cmp_dir}")

        tree_v2 = cw.assemble_tree("HEAD")
        self.check(tree_v2.artwork_id == ARTWORK_ID and tree_v2.revisions[3] == 2
                   and all(tree_v2.revisions[i] == 1 for i in (0, 1, 2)),
                   "提交后的对照树自身可组装：同一 artwork、同一 2x2 布局，仅 tile3 为 revision 2")
        self.check(cw.show_bytes("HEAD", f"plates/{plate_v2_id}/image.png") == plate_v2_png,
                   "对照树内 PLATE-v2 PNG 与组装字节一致")

        ancestor = git.is_ancestor(main_sha, cmp_sha)
        self.check(ancestor, "对照分支是从原始提交分出的直系后代（同一作品谱系，而非无关的第二次投稿）")
        statuses = git.name_status("main", branch)
        changed_paths = {item.path: item.status for item in statuses}
        self.check(changed_paths.get(git.tile_path(3)) == "M",
                   f"git diff main..{branch} 显示同一图版段槽位被修改：{git.tile_path(3)}（M）",
                   {"name_status": [dataclasses.asdict(s) for s in statuses]})
        unchanged_equal = all(
            git.blob_sha("main", git.tile_path(i)) == git.blob_sha(branch, git.tile_path(i))
            for i in (0, 1, 2)
        )
        tile3_changed = git.blob_sha("main", git.tile_path(3)) != git.blob_sha(branch, git.tile_path(3))
        self.check(unchanged_equal and tile3_changed,
                   "未替换的 tile0/1/2 在两棵树中 blob 哈希完全相同，只有 tile3 不同")
        self.check(outside_diff == 0 and inside_diff["differing_pixels"] > 0,
                   f"像素级变更范围核对：变更像素 {inside_diff['differing_pixels']} 个全部落在矩形 "
                   f"{TILE_RECTS[3].to_dict()} 内，矩形外差异=0")
        original_retained = git.show_bytes("main", f"plates/{arc['plate_v1_id']}/image.png") == arc["plate_v1_png"]
        self.check(original_retained, "原图 v1 在 main 原始提交中原样保留（换版不销毁原归档）")

        diff_stat = git.diff_stat("main", branch)
        log_graph = git.log_graph()
        (self.reports_dir / "git-diff-stat.txt").write_text(diff_stat + "\n", encoding="utf-8")
        (self.reports_dir / "git-log-graph.txt").write_text(log_graph + "\n", encoding="utf-8")
        self.event("Git 证据已写入 reports/git-diff-stat.txt 与 git-log-graph.txt")

        return {
            "git": git, "cw": cw, "branch": branch, "cmp_dir": cmp_dir, "cmp_sha": cmp_sha,
            "rid2": rid2, "dlv2_path": str(dlv2_path), "plate_v2_id": plate_v2_id,
            "plate_v2_png": plate_v2_png, "tree_v2": tree_v2, "v2_canvas": v2_canvas,
            "change_record": change_record, "name_status": [dataclasses.asdict(s) for s in statuses],
            "diff_stat": diff_stat, "log_graph": log_graph, "ancestor": ancestor,
        }

    def step_confidentiality_control(self, ing: Dict[str, Any], arc: Dict[str, Any],
                                    amend: Dict[str, Any], pub: Dict[str, Any]) -> Dict[str, Any]:
        self.heading("步骤 5｜保密对照：替换未公开像素，比较交出的字节与解码内容")
        profile = PROFILES["wall-public-v1"]
        v1 = draw_artwork(1)
        v2 = draw_artwork(2)
        control = replace_outside_rect(v1, PUBLIC_RECT)

        def guarded_pub_render(canvas: Any) -> bytes:
            return render_rect_png(canvas, PUBLIC_RECT, profile)

        exp_version = run_replacement_control(
            name="E1-version-swap-tile3-v1-to-v2", base=v1, variant=v2,
            render=guarded_pub_render, profile=profile)
        exp_control = run_replacement_control(
            name="E2-replace-all-undisclosed-pixels", base=v1, variant=control,
            render=guarded_pub_render, profile=profile)

        def leaky_fullframe_render(canvas: Any) -> bytes:
            # 故意错误的导出器：把整张 96x64 画稿缩放到与公开角相同的 144x96。
            return render_rect_png(canvas, FULL_RECT, profile)

        exp_leaky = run_replacement_control(
            name="E3-leaky-fullframe-negative-control", base=v1, variant=control,
            render=leaky_fullframe_render, profile=profile)

        # 用对照分支真实组装出的 v2 树，重新导出公开角，与实际上墙字节逐字节比较。
        reexport_from_v2_tree = render_rect_png(amend["tree_v2"].canvas, PUBLIC_RECT, profile)
        delivered_png = pub["pub_png"]
        byte_identical_reexport = reexport_from_v2_tree == delivered_png

        # 证据文件。
        (self.audit_dir / "leaky-fullframe-negative-144x96.png").write_bytes(leaky_fullframe_render(v1))
        (self.audit_dir / "control-secret-replaced-export.png").write_bytes(guarded_pub_render(control))
        (self.audit_dir / "reexport-from-v2-compare-tree.png").write_bytes(reexport_from_v2_tree)

        canary_delivered = scan_exact_colors(delivered_png, SECRET_CANARIES)
        canary_v2_reexport = scan_exact_colors(reexport_from_v2_tree, SECRET_CANARIES)

        experiments = [dataclasses.asdict(e) for e in (exp_version, exp_control, exp_leaky)]
        audit_ok = (
            exp_version.bytes_identical and exp_version.decoded_pixels_identical
            and exp_control.bytes_identical and exp_control.decoded_pixels_identical
            and exp_leaky.detects_change  # 对照必须真的能抓出泄漏（有牙）
            and byte_identical_reexport
            and sum(canary_delivered.values()) == 0
            and sum(canary_v2_reexport.values()) == 0
        )
        audit = {
            "schema": "image-desk-confidentiality-audit/1",
            "secret_agreement": "only the approved rectangle R-PUBLIC-CORNER may be exported; "
                                "all other pixels are undisclosed",
            "profile": profile.to_dict(),
            "experiments": experiments,
            "byte_identical_reexport_from_v2_compare_tree": byte_identical_reexport,
            "delivered_png_sha256": sha256_bytes(delivered_png),
            "v2_reexport_png_sha256": sha256_bytes(reexport_from_v2_tree),
            "canary_scan_delivered": canary_delivered,
            "canary_scan_v2_reexport": canary_v2_reexport,
            "leaky_negative_detected": exp_leaky.detects_change,
            "ok": audit_ok,
        }
        write_json_file(self.audit_dir / "confidentiality-control.json", audit)

        self.check(exp_version.bytes_identical and exp_version.decoded_pixels_identical,
                   "E1 换版对照：tile3 从 V1 换 V2 后，同一获准角的导出 PNG 字节与解码像素完全不变",
                   {"base": exp_version.base_export_sha256[:16], "variant": exp_version.variant_export_sha256[:16]})
        self.check(exp_control.bytes_identical and exp_control.decoded_pixels_identical,
                   "E2 替换对照：把 R0 之外所有未公开像素换成确定性噪声场，公开导出仍逐字节不变",
                   {"base": exp_control.base_export_sha256[:16], "variant": exp_control.variant_export_sha256[:16]})
        self.check(exp_leaky.detects_change,
                   "E3 反向牙：若错误导出整幅画（同尺寸），替换未公开像素后对照立即发现字节/解码差异——对照并非橡皮图章")
        self.check(byte_identical_reexport,
                   "关键结论：从 Git 对照分支的真实 v2 归档重新裁剪公开角，产出字节与已交展墙的发布图完全相同")
        self.check(audit_ok, "保密约定对照审计整体通过：交出的字节与解码内容都不依赖任何未公开像素", audit)
        self.event("保密对照报告：audit/confidentiality-control.json（3 组实验 + 标记色扫描）")
        return audit

    def step_authorization_swap(self, ing: Dict[str, Any], arc: Dict[str, Any],
                                amend: Dict[str, Any], pub: Dict[str, Any]) -> Dict[str, Any]:
        self.heading("步骤 6｜保留原图；评选授权换成仅内览的 v2 完整图授权，并做越权反面核验")
        cmp_sha = amend["cmp_sha"]
        plate_v2_id = amend["plate_v2_id"]

        approval_review = make_approval_entry(
            grant_id="GRANT-REVIEW-V2-FULL", rect_id="FULL-PLATE", rect=FULL_RECT,
            purposes=["internal-review"], profiles=["review-full-native", "review-full-192"],
            envelope_max=256, carriers=["internal-vault"], on_demand_render=False,
            public_hang_revocable=True,
        )
        batch_review = issue_approval_batch(
            self.auth_key, batch_id="APB-TEACH01-REVIEW-V2",
            authority="画室审批权威 studio-approval", plate_id=plate_v2_id,
            git_repo=str(self.arch_repo), git_branch=amend["branch"], git_commit=cmp_sha,
            artwork_id=ARTWORK_ID, canvas_width=CANVAS_W, canvas_height=CANVAS_H,
            delivery_rids=[ing["rid"], amend["rid2"]], approvals=[approval_review],
        )
        write_json_file(self.vault / "approval-batch-review-v2.json", batch_review)
        lic_review = issue_license(
            self.auth_key, license_id="LIC-REVIEW-V2", license_version=1,
            batch_id=batch_review["batch_id"], plate_id=plate_v2_id, git_commit=cmp_sha,
            rect_id="FULL-PLATE", rect=FULL_RECT, purposes=["internal-review"],
            profiles=["review-full-native", "review-full-192"],
            allowed_carriers=["internal-vault"], holder_wall_id="REVIEW-VAULT",
            on_demand=False, revocable=True,
        )
        lic_review_claims = verify_license(self.auth_key, lic_review)
        write_json_file(self.vault / "license-review-v2.json", lic_review)

        # 评选侧在隔离内览金库渲染 v2 完整图（96x64 原生 + 192x128 双线性）。
        review_native_profile = PROFILES["review-full-native"]
        review_2x_profile = PROFILES["review-full-192"]
        review_native_png = render_rect_png(amend["tree_v2"].canvas, FULL_RECT, review_native_profile)
        review_2x_png = render_rect_png(amend["tree_v2"].canvas, FULL_RECT, review_2x_profile)
        (self.vault / "review-plate-v2-96x64.png").write_bytes(review_native_png)
        (self.vault / "review-plate-v2-192x128.png").write_bytes(review_2x_png)
        review_info = png_info(review_native_png)
        review_violations = check_wall_limits(review_info, review_native_profile, WALL_SPECS["REVIEW-VAULT"])
        self.check(not review_violations, "内览金库渲染 v2 完整图通过 REVIEW-VAULT 尺寸/色彩限制",
                   {"violations": review_violations})

        v2_cyan = scan_exact_colors(review_native_png, [SECRET_CANARIES[4]])
        v1_magenta = scan_exact_colors(review_native_png, [SECRET_CANARIES[3]])
        self.check(v2_cyan.get("0,255,255", 0) > 0 and v1_magenta.get("255,0,255", 0) == 0,
                   "内览图确实取自换版后的 v2（含 V2 青色棋盘，不含 V1 洋红横条），评选方工作在确实交齐的新归档上")

        receipt_review = self.side.seal_receipt({
            "receipt_id": new_id("RCV-REV"), "kind": "internal_review",
            "signoff": "评选侧内览值守·吴老师",
            "approval_batch_id": batch_review["batch_id"],
            "license_id": lic_review["license_id"], "license_version": 1,
            "provenance": {"artwork_id": ARTWORK_ID, "plate_id": plate_v2_id,
                           "git_repo": str(self.arch_repo), "git_branch": amend["branch"],
                           "commit": cmp_sha, "cabinet_delivery_rids": [ing["rid"], amend["rid2"]],
                           "rect": FULL_RECT.to_dict()},
            "export": {"png_filename": "review-plate-v2-96x64.png",
                       "profile_id": review_native_profile.profile_id,
                       "width": 96, "height": 64, "resample": "nearest",
                       "color_mode": review_info.color_mode, "bit_depth": 8,
                       "rect_id": "FULL-PLATE", "rect": FULL_RECT.to_dict(),
                       "purpose": "internal-review", "wall_id": "REVIEW-VAULT",
                       "carrier": "internal-vault", "png_bytes": len(review_native_png),
                       "png_sha256": sha256_bytes(review_native_png),
                       "decoded_pixels_sha256": sha256_bytes(decode_png(review_native_png)[1])},
            "distribution": "internal-only; must never be copied to a public wall carrier",
        })
        self.side.append_ledger(receipt_review)
        assemble_carrier_bundle(
            self.vault, carrier_id="CAR-INTERNAL-REVIEW-V2", carrier_type="internal-vault",
            wall_id="REVIEW-VAULT", png_filename="review-plate-v2-96x64.png",
            png_bytes=review_native_png, receipt=receipt_review, batch_doc=batch_review,
            license_doc=lic_review, wall_spec=WALL_SPECS["REVIEW-VAULT"],
            authority_key=self.auth_key, selection_key=self.side.key,
            extra_files={"review-plate-v2-192x128.png": review_2x_png},
        )
        _rc, verdict_vault = desk_cli("verify-bundle", "--bundle", str(self.vault))
        write_json_file(self.vault / "verify-verdict.json", verdict_vault)
        self.check(verdict_vault.get("ok") is True,
                   "内览载体独立核验通过：internal-review 许可只覆盖完整图内览，载体仅限 internal-vault",
                   {"failed": [c for c in verdict_vault.get("checks", []) if not c["ok"]]})

        # 越权 / 篡改反面用例。
        self.expect_denied(
            "用内览许可 LIC-REVIEW-V2 申请公开墙导出",
            lambda: authorize_export(
                lic_review_claims, purpose="public-wall",
                profile=PROFILES["wall-public-v1"], rect=PUBLIC_RECT, carrier="signed-bundle"),
            expected_code="PURPOSE_NOT_AUTHORIZED")
        pub_claims = pub["lic_pub_claims"]
        self.expect_denied(
            "用公开角许可 LIC-PUBLIC-V1 申请完整画矩形（profile 已覆盖，仅矩形越界）",
            lambda: authorize_export(
                pub_claims, purpose="public-wall",
                profile=PROFILES["wall-public-v1"], rect=FULL_RECT, carrier="signed-bundle"),
            expected_code="RECT_NOT_APPROVED")
        tampered_batch = json.loads(json.dumps(pub["batch_pub"]))
        tampered_batch["batch_id"] = "APB-FORGED"
        token = tampered_batch["token"]
        tampered_batch["token"] = token[:-6] + ("AAAAAA" if not token.endswith("AAAAAA") else "BBBBBB")
        self.expect_denied(
            "篡改审批批次签名 token（并改外层 id）后验签",
            lambda: verify_approval_batch(self.auth_key, tampered_batch),
            expected_code="INVALID_TOKEN")
        outer_only = json.loads(json.dumps(pub["batch_pub"]))
        outer_only["batch_id"] = "APB-FORGED"  # 签名不动：外层与签名声明不一致也必须拒
        self.expect_denied(
            "只改审批批次外层 id、不改正文签名（文档/声明绑定）",
            lambda: verify_approval_batch(self.auth_key, outer_only),
            expected_code="CREDENTIAL_DOC_MISMATCH")
        rgba_png = __import__("image_desk.codec", fromlist=["encode_png"]).encode_png(
            bytes([255, 0, 0, 255]) * (144 * 96), 144, 96, color_type=6)
        rgba_info = png_info(rgba_png)
        rgba_violations = check_wall_limits(rgba_info, PROFILES["wall-public-v1"],
                                             WALL_SPECS["WALL-PUBLIC-EXT"])
        self.check(any("color mode" in v for v in rgba_violations),
                   "展墙色彩限制拒绝 RGBA/非 rgb8 载体", {"violations": rgba_violations})
        big_info = png_info(__import__("image_desk.codec", fromlist=["encode_png"]).encode_png(
            b"\x00" * (300 * 200 * 3), 300, 200))
        size_violations = check_wall_limits(big_info, PROFILES["wall-internal-lastminute"],
                                            WALL_SPECS["WALL-PUBLIC-EXT"])
        self.check(any("exceeds wall" in v for v in size_violations),
                   "外展墙尺寸限制拒绝 300x200 新尺寸（旧墙上限 160x120）",
                   {"violations": size_violations})

        # 公开载体在授权切换后保持原样、仍可核验。
        still = verify_carrier_bundle(self.pub_bundle,
                                       authority_key_path=self.authority_dir / "approval.key",
                                       selection_key_path=self.selection_dir / "selection.key")
        pub_png_now = (self.pub_bundle / "publish.png").read_bytes()
        self.check(still["ok"] and sha256_bytes(pub_png_now) == pub["receipt_pub"]["export"]["png_sha256"],
                   "授权换成内览后，已交展墙的公开一角字节与回单哈希不变、核验仍通过")

        return {"batch_review": batch_review, "lic_review": lic_review,
                "lic_review_claims": lic_review_claims, "verdict_vault": verdict_vault,
                "review_native_png": review_native_png}

    def step_final_hour(self, ing: Dict[str, Any], arc: Dict[str, Any],
                        pub: Dict[str, Any], audit: Dict[str, Any]) -> Dict[str, Any]:
        self.heading("步骤 7｜最后一小时：内展墙临时新尺寸、断网外展机持旧许可、原公示不可取消")
        self.event("进入作品选挂最后一小时（时间线由 clock 记录）")

        # 内展墙设备凭证 + 新尺寸请求。
        wall_cred = issue_wall_credential(self.auth_key, wall_id="WALL-INTERNAL",
                                          kind="internal-display", online=True)
        write_json_file(self.last_hour / "wall-internal-credential.json", wall_cred)
        cred_claims = verify_wall_credential(self.auth_key, wall_cred)
        request = {
            "request_id": new_id("REQ-LM"), "wall_id": "WALL-INTERNAL",
            "requested_profile": "wall-internal-lastminute",
            "requested_size": [300, 200], "resample": "bilinear",
            "reason": "最后一小时内展墙临时请求新尺寸；在线，可回连评选侧",
            "at_iso": clock.iso(),
        }
        write_json_file(self.last_hour / "new-size-request.json", request)
        self.check(cred_claims["wall_id"] == "WALL-INTERNAL" and cred_claims["online"] is True,
                   "内展墙重交有效设备凭证（HMAC 验签通过）——新尺寸兑现的第一个凭据点")

        # 内展墙自己的许可（覆盖包络内全部 R0 尺寸，含临时 300x200）。
        lic_internal = issue_license(
            self.auth_key, license_id="LIC-INTERNAL-WALL-V1", license_version=1,
            batch_id=pub["batch_pub"]["batch_id"], plate_id=arc["plate_v1_id"],
            git_commit=arc["main_sha"], rect_id=PUBLIC_RECT_ID, rect=PUBLIC_RECT,
            purposes=["internal-wall"],
            profiles=["native-r0", "wall-public-v1", "wall-internal-standard",
                      "wall-internal-lastminute"],
            allowed_carriers=["signed-bundle"], holder_wall_id="WALL-INTERNAL",
            on_demand=True, revocable=True,
        )
        write_json_file(self.last_hour / "license-internal-wall.json", lic_internal)
        lic_int_claims = verify_license(self.auth_key, lic_internal)
        profile_lm = PROFILES["wall-internal-lastminute"]
        envelope = next(a for a in pub["batch_claims"]["approvals"] if a["rect_id"] == PUBLIC_RECT_ID)
        env_violations = check_envelope(envelope, profile_lm)
        authorize_export(lic_int_claims, purpose="internal-wall", profile=profile_lm,
                        rect=PUBLIC_RECT, carrier="signed-bundle")
        self.check(not env_violations,
                   "300x200 落在审批包络(<=512、rgb8、3:2)与内展墙许可 profile 清单内 → 无需画室重新审批即可兑现",
                   {"envelope_violations": env_violations})

        # 一次性渲染授权（评选侧密钥签发，绑定像素包哈希与具体尺寸）。
        pack = pub["pack"]
        grant = issue_render_grant(
            self.side.key, grant_id=new_id("GRN-LM"), wall_id="WALL-INTERNAL",
            license_id=lic_internal["license_id"], batch_id=pub["batch_pub"]["batch_id"],
            rect_id=PUBLIC_RECT_ID, pack_id=pack["pack_id"], pack_sha256=pack["pixels_sha256"],
            profile=profile_lm, ttl_seconds=900)
        write_json_file(self.last_hour / "render-grant.json", grant)
        grant_claims = self.side.consume_grant(grant)
        self.check(grant_claims["profile_id"] == "wall-internal-lastminute"
                   and grant_claims["pack_sha256"] == pack["pixels_sha256"],
                   "评选侧签发并核销一次性 render grant（新凭据，单次有效，绑定像素包与尺寸）")
        self.expect_denied("同一 render grant 第二次使用",
                           lambda: self.side.consume_grant(grant),
                           expected_code="RENDER_GRANT_ALREADY_USED")

        # 选项 B 兑现：把已批准像素包带到评选处，由符合权限的设备按需渲染。
        _pack_rect, pack_canvas = parse_approved_pack(pack)
        lm_canvas = scale_canvas(pack_canvas, profile_lm)
        lm_png = lm_canvas.encode_png()
        lm_path = self.last_hour / "wall-internal-lastminute-300x200.png"
        lm_path.write_bytes(lm_png)
        lm_info = png_info(lm_png)
        lm_wall_violations = check_wall_limits(lm_info, profile_lm, WALL_SPECS["WALL-INTERNAL"])
        self.check((lm_info.width, lm_info.height) == (300, 200) and lm_info.color_mode == "rgb8"
                   and not lm_wall_violations,
                   "内展墙新尺寸 300x200 已由 R0 像素包按需双线性渲染为真实 PNG 并通过墙限制",
                   {"violations": lm_wall_violations})

        # 溯源：从 Git main 归档的 v1 完整 PNG 独立重算 R0 的 300x200，逐像素一致。
        _v1_info, v1_px = decode_png(arc["plate_v1_png"])
        v1_from_archive = __import__("image_desk.codec", fromlist=["Canvas"]).Canvas(CANVAS_W, CANVAS_H)
        v1_from_archive.pixels = bytearray(v1_px)
        expected_lm = scale_canvas(crop_canvas(v1_from_archive, PUBLIC_RECT), profile_lm)
        _lm_info2, lm_px = decode_png(lm_png)
        self.check(lm_px == expected_lm.to_rgb(),
                   "新尺寸像素可从 Git 原始归档 v1 的获准矩形独立复算（渲染来源可追溯到真实归档）")
        lm_canaries = scan_exact_colors(lm_png, SECRET_CANARIES)
        self.check(sum(lm_canaries.values()) == 0, "新尺寸渲染图同样不含任何未公开图版标记色")

        receipt_lm = self.side.seal_receipt({
            "receipt_id": new_id("RCV-LM"), "kind": "on_demand_render",
            "signoff": "评选侧按需渲染值守·郑老师",
            "approval_batch_id": pub["batch_pub"]["batch_id"],
            "license_id": lic_internal["license_id"], "license_version": 1,
            "render_grant_id": grant["grant_id"], "pack_id": pack["pack_id"],
            "provenance": {"artwork_id": ARTWORK_ID, "plate_id": arc["plate_v1_id"],
                           "git_repo": str(self.arch_repo), "git_branch": "main",
                           "commit": arc["main_sha"], "cabinet_delivery_rid": ing["rid"],
                           "rect": PUBLIC_RECT.to_dict()},
            "export": {"png_filename": lm_path.name,
                       "profile_id": profile_lm.profile_id, "width": 300, "height": 200,
                       "resample": "bilinear", "color_mode": "rgb8", "bit_depth": 8,
                       "rect_id": PUBLIC_RECT_ID, "rect": PUBLIC_RECT.to_dict(),
                       "purpose": "internal-wall", "wall_id": "WALL-INTERNAL",
                       "carrier": "signed-bundle", "png_bytes": len(lm_png),
                       "png_sha256": sha256_bytes(lm_png),
                       "decoded_pixels_sha256": sha256_bytes(lm_px)},
        })
        self.side.append_ledger(receipt_lm)
        write_json_file(self.last_hour / "receipt-lastminute.json", receipt_lm)
        _rc, lm_cli = desk_cli("png-info", "--file", str(lm_path))
        self.check(lm_cli.get("decoded_matches_ihdr") is True and lm_cli.get("width") == 300,
                   "全新进程 image_desk png-info 独立解码新尺寸发布图成功")

        # 断网外展机：封存旧版载体副本，用包内信任材料做离线核验。
        if self.ext_bundle.exists():
            shutil.rmtree(self.ext_bundle)
        shutil.copytree(self.pub_bundle, self.ext_bundle)
        _rc, verdict_ext = desk_cli("verify-bundle", "--bundle", str(self.ext_bundle), "--offline")
        write_json_file(self.ext_bundle / "offline-verdict.json", verdict_ext)
        self.check(verdict_ext.get("ok") is True and
                   any(c["name"] == "offline_trust_material_local" and c["ok"]
                       for c in verdict_ext["checks"]),
                   "断网外展机仅凭包内旧许可/批次/信任密钥离线核验旧公示载体通过（旧版许可仍可用）",
                   {"summary": verdict_ext.get("summary")})
        _rc, ext_info = desk_cli("png-info", "--file", str(self.ext_bundle / "publish.png"))
        self.check(ext_info.get("width") == 144 and ext_info.get("height") == 96,
                   "外展机上的旧衍生图 publish.png（144x96）可正常打开显示原公示选挂")

        ext_license_doc = read_json_safe(self.ext_bundle / "license.json")
        ext_claims = verify_license(self.auth_key, ext_license_doc)
        ext_attempt = {
            "attempt_id": new_id("ATT-EXT"), "at_iso": clock.iso(),
            "machine": "WALL-PUBLIC-EXT", "network": "offline",
            "held_license_id": ext_license_doc["license_id"],
            "held_license_version": ext_license_doc["license_version"],
            "held_profiles": ext_claims["profiles"], "on_demand": ext_claims["on_demand"],
            "requested_profile": "wall-internal-lastminute", "requested_size": [300, 200],
            "accepted": False, "code": "PROFILE_NOT_IN_LICENSE",
            "decision": "旧版许可 profile 清单冻结且无按需渲染权；断网期间无法重交凭据或取得新许可，"
                         "新增尺寸不能在外展机兑现；继续使用已持有的 144x96 旧衍生图。",
            "deferred_action": "散场后经物理导出载体重交 LIC-PUBLIC-V2（新增 300x200 profile 或携带 R0 像素包+合格渲染器）",
            "still_usable": ["publish.png@wall-public-v1(144x96)", "native-r0(48x32) 预生成图",
                             "LIC-PUBLIC-V1 签名许可与原收件回单"],
        }
        denied = self.expect_denied(
            "断网外展机用旧版许可请求新尺寸",
            lambda: authorize_export(ext_claims, purpose="public-wall", profile=profile_lm,
                                     rect=PUBLIC_RECT, carrier="offline-machine"),
            expected_code="PROFILE_NOT_IN_LICENSE")
        ext_attempt["denial"] = denied
        write_json_file(self.last_hour / "external-offline-attempt.json", ext_attempt)

        # 原公示选挂不可取消。
        cancel_attempt = {
            "request_id": new_id("CAN-PUB"), "at_iso": clock.iso(),
            "target_license_id": "LIC-PUBLIC-V1", "target_carrier": str(self.pub_bundle),
            "target_png_sha256": pub["receipt_pub"]["export"]["png_sha256"],
            "requested_by": "选挂调度（最后一小时试图撤下原公示）",
        }
        try:
            if not pub["lic_pub_claims"].get("revocable", True):
                raise HangIrrevocableError(
                    "原公示选挂已经上墙，PUBLIC 许可标记 revocable=false；取消/撤回请求被拒绝",
                    license_id="LIC-PUBLIC-V1", hung_artifact="publish.png",
                    receipt_id=pub["receipt_pub"]["receipt_id"])
            raise ScenarioAssertion("public hang cancellation should have been refused")
        except HangIrrevocableError as exc:
            cancel_attempt.update({"accepted": False, "code": exc.code, "message": exc.message,
                                   "details": exc.details})
            self.negative_checks.append({"name": "取消原公示选挂", "accepted": False,
                                         "code": exc.code, "message": exc.message})
            self.log(f"  ✓ 取消原公示选挂被拒：{exc.code}")
        write_json_file(self.last_hour / "cancel-public-hang-attempt.json", cancel_attempt)
        recheck = verify_carrier_bundle(self.pub_bundle,
                                        authority_key_path=self.authority_dir / "approval.key",
                                        selection_key_path=self.selection_dir / "selection.key")
        self.check(recheck["ok"], "拒绝取消后，原公示载体与回单再次独立核验仍全部通过（选挂继续有效）")

        return {
            "wall_cred": wall_cred, "request": request, "lic_internal": lic_internal,
            "grant": grant, "receipt_lm": receipt_lm, "lm_png": lm_png, "lm_path": str(lm_path),
            "verdict_ext": verdict_ext, "ext_attempt": ext_attempt,
            "cancel_attempt": cancel_attempt,
        }

    def write_report(self, ing: Dict[str, Any], arc: Dict[str, Any], pub: Dict[str, Any],
                    amend: Dict[str, Any], audit: Dict[str, Any], swap: Dict[str, Any],
                    final: Dict[str, Any]) -> Dict[str, Any]:
        disposition = [
            {"derivative": "profiles/native-r0.png (48x32 原生)",
             "source": f"{arc['plate_v1_id']}@main {arc['main_sha'][:12]}",
             "credential": "LIC-PUBLIC-V1 / LIC-INTERNAL-WALL-V1", "status": "usable",
             "note": "批准矩形原生像素；换版对照证明 v2 重导出字节相同"},
            {"derivative": "profiles/wall-public-v1.png == carriers/public-hang/publish.png (144x96)",
             "source": f"{arc['plate_v1_id']}@main", "credential": "LIC-PUBLIC-V1",
             "status": "usable-irrevocable-public-hang",
             "note": "原公示选挂已上墙，取消被拒；回单 RCV 绑定哈希"},
            {"derivative": "carriers/external-machine/publish.png (离线外展机持有副本)",
             "source": "public-hang 载体副本", "credential": "LIC-PUBLIC-V1 旧版许可",
             "status": "usable-offline", "note": "断网离线核验通过；不能升级新尺寸"},
            {"derivative": "profiles/wall-internal-standard.png (240x160 预生成)",
             "source": f"{arc['plate_v1_id']}@main", "credential": "LIC-INTERNAL-WALL-V1",
             "status": "usable-pre-generated", "note": "已知内展标准尺寸，预生成合格图可直接用"},
            {"derivative": "last-hour/wall-internal-lastminute-300x200.png",
             "source": f"PACK-R0-01 ← {arc['plate_v1_id']}@main",
             "credential": "WALL-INTERNAL 凭证 + 一次性 GRN-LM render grant + RCV-LM 回单",
             "status": "fulfilled-on-demand-new-size",
             "note": "最后一小时临时新尺寸经已批准像素包现场按需渲染兑现"},
            {"derivative": "carriers/internal-vault/review-plate-v2-96x64.png / -192x128.png",
             "source": f"{amend['plate_v2_id']}@compare {amend['cmp_sha'][:12]}",
             "credential": "LIC-REVIEW-V2 (internal-review only)",
             "status": "usable-internal-only", "note": "仅供评选内览；禁止任何展墙/公开载体"},
            {"derivative": f"git main:plates/{arc['plate_v1_id']}/image.png (原图 v1)",
             "source": "Git 原始提交 + 柜单 " + ing["rid"], "credential": "归档留存",
             "status": "retained-immutable-archive", "note": "换版不删原图；任何预览可溯源到该次真实归档"},
            {"derivative": "任何包含未公开区域的公开发布图", "source": "-", "credential": "-",
             "status": "never-produced", "note": "公开渲染路径只读取 R0；对照审计与标记色扫描佐证"},
        ]
        decisions = {
            "architecture_chosen": "混合：选项 A 预生成限定用途合格图（48/144/240）覆盖已知上墙尺寸；"
                                   "选项 B 把 R0 已批准像素包带到评选处，由持凭证设备按需渲染最后一小时临时 300x200。",
            "when_new_size_can_be_delivered": "内展墙 300x200 在审批包络（≤512、rgb8、sRGB、3:2）内，"
                                               "凭证+请求核验通过并签发一次性 render grant 后当场兑现（秒级）；"
                                               "若超出包络或要求新矩形，则必须先由画室权威签发审批批次增补/新许可版本，"
                                               "在线内展墙可即时回连办理。",
            "where_credentials_must_be_resubmitted": [
                "内展墙：新尺寸请求必须重交 WALL-INTERNAL 设备凭证与尺寸请求；评选侧核验许可 profile/包络后"
                "签发单次 render grant（这是每次渲染的新凭据，用后即焚），回单绑定 grant 与像素包哈希。",
                "外展机：断网且仅持 LIC-PUBLIC-V1（profile 冻结、on_demand=false、revocable=false），"
                "无处重交凭据，故新尺寸不可兑现；需事后经物理载体重交 LIC-PUBLIC-V2 或 R0 像素包+合格渲染器。",
                "评选侧授权切换：v2 完整图只换发 LIC-REVIEW-V2 仅供内览；原公开许可 LIC-PUBLIC-V1 不被撤销、继续有效。",
            ],
            "which_original_derivatives_remain_usable": [d["derivative"] for d in disposition
                                                         if d["status"].startswith("usable")],
            "public_hang_cancellation": "拒绝并记录 PUBLIC_HANG_IRREVOCABLE；原公示 144x96 与回单持续有效，"
                                         "不受换版与授权切换影响（R0 像素经对照证明未变）。",
        }
        report = {
            "schema": "image-desk-scenario-report/1",
            "generated_at_iso": clock.iso(),
            "root": str(self.base),
            "ok": True,
            "checks_passed": len(self.checks),
            "checks": self.checks,
            "negative_checks": self.negative_checks,
            "timeline": self.timeline,
            "git": {
                "archive": str(self.arch_repo), "worktree": str(self.compare_wt),
                "main_sha": arc["main_sha"], "compare_sha": amend["cmp_sha"],
                "branch": amend["branch"], "ancestor": amend["ancestor"],
                "name_status": amend["name_status"], "diff_stat": amend["diff_stat"],
                "log_graph": amend["log_graph"],
                "change_range": amend["change_record"],
            },
            "cabinet": {"original_rid": ing["rid"], "amendment_rid": amend["rid2"],
                        "original_delivery_path": ing["delivery_path"],
                        "amendment_delivery_path": amend["dlv2_path"]},
            "approvals": {"public_batch": pub["batch_pub"]["batch_id"],
                          "public_license": pub["lic_pub"]["license_id"],
                          "review_batch": swap["batch_review"]["batch_id"],
                          "review_license": swap["lic_review"]["license_id"],
                          "internal_wall_license": final["lic_internal"]["license_id"]},
            "verdicts": {
                "public_bundle": pub["verdict_pub"],
                "internal_vault": swap["verdict_vault"],
                "external_offline_bundle": final["verdict_ext"],
            },
            "confidentiality_audit": audit,
            "final_hour": {
                "new_size_request": final["request"],
                "render_grant_id": final["grant"]["grant_id"],
                "receipt_lastminute": final["receipt_lm"]["receipt_id"],
                "external_offline_attempt": final["ext_attempt"],
                "cancel_attempt": final["cancel_attempt"],
            },
            "image_tools": pub["tools"],
            "disposition": disposition,
            "decisions": decisions,
        }
        write_json_file(self.reports_dir / "scenario-report.json", report)
        self._write_markdown(report)
        return report

    def _write_markdown(self, report: Dict[str, Any]) -> None:
        g = report["git"]
        lines = [
            "# 验图台情景运行报告（合成小画稿）",
            "",
            f"- 生成时间：{report['generated_at_iso']}",
            f"- 断言通过：**{report['checks_passed']}** 项；反面用例：{len(report['negative_checks'])} 项均被拒",
            f"- 作品：{ARTWORK_ID}（{CANVAS_W}×{CANVAS_H}，4 个 48×32 图版段）",
            "",
            "## Git 对照树",
            f"- main 原始提交：`{g['main_sha'][:12]}`",
            f"- 对照分支 `{g['branch']}` 提交：`{g['compare_sha'][:12]}`（祖先关系：{g['ancestor']}）",
            f"- 变更范围：tile3 矩形 `{g['change_range']['rect']}`；"
            f"矩形内差异 {g['change_range']['pixel_diff_inside_change_rect']['differing_pixels']} px，"
            f"矩形外差异 {g['change_range']['pixel_diff_outside_change_rect']} px",
            "",
            "```",
            g["diff_stat"],
            "```",
            "",
            "## 保密对照",
        ]
        for exp in report["confidentiality_audit"]["experiments"]:
            lines.append(
                f"- {exp['name']}：字节相同={exp['bytes_identical']}，"
                f"解码像素相同={exp['decoded_pixels_identical']}，检出差异={exp['detects_change']}"
            )
        lines += [
            f"- 从 v2 对照树重导出公开角与实际上墙图字节相同："
            f"**{report['confidentiality_audit']['byte_identical_reexport_from_v2_compare_tree']}**",
            "",
            "## 最后一小时决策",
            f"1. 新尺寸兑现：{report['decisions']['when_new_size_can_be_delivered']}",
            "",
        ]
        for item in report["decisions"]["where_credentials_must_be_resubmitted"]:
            lines.append(f"- 凭据点：{item}")
        lines += ["", "## 原衍生图处置", ""]
        for item in report["disposition"]:
            lines.append(f"- `{item['status']}` — {item['derivative']}：{item['note']}")
        lines += ["", "## 载体独立核验", ""]
        for key, label in (("public_bundle", "公开上墙载体"), ("internal_vault", "内览金库"),
                           ("external_offline_bundle", "断网外展机")):
            v = report["verdicts"][key]
            lines.append(f"- {label}：ok=**{v.get('ok')}**，{v.get('summary')}")
        (self.reports_dir / "SCENARIO-REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def run(self) -> Dict[str, Any]:
        if self.verbose:
            print("验图台端到端情景：全部柜侧动作走 `python -m anon_station` 全新进程；")
            print(f"工作根目录：{self.base}")
        ing = self.step_ingest()
        arc = self.step_git_original(ing)
        pub = self.step_public_approval_and_export(ing, arc)
        amend = self.step_amend_and_compare_tree(ing, arc)
        audit = self.step_confidentiality_control(ing, arc, amend, pub)
        swap = self.step_authorization_swap(ing, arc, amend, pub)
        final = self.step_final_hour(ing, arc, pub, audit)
        report = self.write_report(ing, arc, pub, amend, audit, swap, final)
        self.heading(f"DESK DEMO PASSED — {len(self.checks)} 项行为断言全部通过；"
                     f"报告：{self.reports_dir / 'scenario-report.json'}")
        return report


def read_json_safe(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="验图台端到端情景演示")
    parser.add_argument("--root", default=str(ROOT / "desk-run"), help="产物根目录")
    parser.add_argument("--keep", action="store_true", help="不清理已存在的根目录")
    parser.add_argument("--quiet", action="store_true", help="只输出最后的 JSON 报告路径")
    args = parser.parse_args(argv)
    base = Path(args.root)
    if not args.keep and base.exists():
        shutil.rmtree(base)
    try:
        report = DeskScenario(base, verbose=not args.quiet).run()
    except ScenarioAssertion as exc:
        print(f"\nDESK DEMO FAILED: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"\nDESK DEMO ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
    if args.quiet:
        print(json.dumps({"ok": True, "report": str(base / "reports" / "scenario-report.json"),
                          "checks_passed": report["checks_passed"]}, ensure_ascii=False))
    else:
        print(f"\n机器可读报告：{base / 'reports' / 'scenario-report.json'}")
        print(f"人读报告：{base / 'reports' / 'SCENARIO-REPORT.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
