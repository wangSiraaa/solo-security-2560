"""The selection side: independently verify, render, receipt and seal carriers.

Nothing here trusts in-memory claims from the cabinet side.  Every decision is
made from files on disk: signed approval batch, signed license, carrier
manifest, wall specification and the PNG bytes themselves.  The public render
path only ever touches the approved rectangle (or the R0-only approved pack),
so unauthorized pixels are not reachable through this code path.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from anon_station.store import write_json_atomic

from . import clock
from .approval import (
    WALL_SPECS,
    authorize_export,
    check_wall_limits,
    get_profile,
    load_key,
    seal_document,
    verify_approval_batch,
    verify_license,
    verify_render_grant,
    verify_sealed_document,
)
from .codec import decode_png, png_info
from .errors import CarrierError, DeskError, GrantReuseError
from .pixels import (
    Rect,
    read_json_file,
    sha256_bytes,
    sha256_file,
    write_json_file,
)

RECEIPT_SCHEMA = "image-desk-receipt/1"
MANIFEST_SCHEMA = "image-desk-carrier-manifest/1"


@dataclass
class RenderedImage:
    png: bytes
    width: int
    height: int
    color_mode: str
    png_sha256: str
    decoded_pixels_sha256: str


def inspect_render(png: bytes) -> RenderedImage:
    info, decoded = decode_png(png)
    return RenderedImage(
        png=png,
        width=info.width,
        height=info.height,
        color_mode=info.color_mode,
        png_sha256=sha256_bytes(png),
        decoded_pixels_sha256=sha256_bytes(decoded),
    )


class SelectionSide:
    def __init__(self, selection_dir: str | Path):
        self.dir = Path(selection_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.key_path = self.dir / "selection.key"
        self.key = load_key(self.key_path)
        self.ledger_path = self.dir / "receipts.jsonl"
        self.used_grants_path = self.dir / "used-grants.json"

    # -- receipts / ledger --------------------------------------------------

    def seal_receipt(self, receipt: Dict[str, Any]) -> Dict[str, Any]:
        receipt.setdefault("schema", RECEIPT_SCHEMA)
        receipt.setdefault("issued_at", clock.now())
        receipt.setdefault("issued_at_iso", clock.iso(receipt["issued_at"]))
        return seal_document(self.key, receipt)

    def append_ledger(self, receipt: Dict[str, Any]) -> Path:
        with self.ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n")
        return self.ledger_path

    def verify_receipt(self, receipt: Dict[str, Any]) -> bool:
        return verify_sealed_document(self.key, receipt)

    # -- one-shot render grants --------------------------------------------

    def consume_grant(self, grant_doc: Dict[str, Any]) -> Dict[str, Any]:
        claims = verify_render_grant(self.key, grant_doc)
        if int(claims.get("exp", 0)) < clock.now():
            raise GrantReuseError("render grant has expired", grant_id=claims.get("grant_id"))
        used: Dict[str, Any] = {"version": 1, "grants": {}}
        if self.used_grants_path.exists():
            used = read_json_file(self.used_grants_path)
        grants = used.setdefault("grants", {})
        grant_id = claims["grant_id"]
        if grant_id in grants:
            raise GrantReuseError(
                "render grant is one-shot and has already been consumed",
                grant_id=grant_id,
                consumed_at=grants[grant_id].get("consumed_at_iso"),
            )
        grants[grant_id] = {
            "consumed_at": clock.now(),
            "consumed_at_iso": clock.iso(),
            "wall_id": claims.get("wall_id"),
            "profile_id": claims.get("profile_id"),
        }
        write_json_atomic(self.used_grants_path, used)
        return claims


# ---------------------------------------------------------------------------
# Carrier assembly and independent verification
# ---------------------------------------------------------------------------

def _iter_files(root: Path) -> List[Path]:
    return sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: str(p))


def assemble_carrier_bundle(
    bundle_dir: str | Path,
    *,
    carrier_id: str,
    carrier_type: str,
    wall_id: str,
    png_filename: str,
    png_bytes: bytes,
    receipt: Dict[str, Any],
    batch_doc: Dict[str, Any],
    license_doc: Dict[str, Any],
    wall_spec: Dict[str, Any],
    authority_key: bytes,
    selection_key: bytes,
    include_trust_keys: bool = True,
    extra_files: Optional[Dict[str, bytes]] = None,
) -> Path:
    """Write a self-contained, manifest-sealed export carrier."""
    bundle = Path(bundle_dir)
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / png_filename).write_bytes(png_bytes)
    write_json_file(bundle / "receipt.json", receipt)
    write_json_file(bundle / "approval-batch.json", batch_doc)
    write_json_file(bundle / "license.json", license_doc)
    write_json_file(bundle / "wall-spec.json", wall_spec)
    if extra_files:
        for rel, data in extra_files.items():
            target = bundle / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    if include_trust_keys:
        trust = bundle / "trust"
        trust.mkdir(exist_ok=True)
        key_a = trust / "authority.key"
        key_s = trust / "selection.key"
        key_a.write_bytes(authority_key)
        key_s.write_bytes(selection_key)
        key_a.chmod(0o600)
        key_s.chmod(0o600)

    entries: List[Dict[str, Any]] = []
    for path in _iter_files(bundle):
        rel = path.relative_to(bundle).as_posix()
        if rel == "carrier-manifest.json":
            continue
        entries.append(
            {
                "path": rel,
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }
        )
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "carrier_id": carrier_id,
        "carrier_type": carrier_type,
        "wall_id": wall_id,
        "created_at": clock.now(),
        "created_at_iso": clock.iso(),
        "files": entries,
        "note": "Manifest is HMAC-sealed by the selection side; every listed file is hash-bound.",
    }
    sealed = seal_document(selection_key, manifest)
    write_json_file(bundle / "carrier-manifest.json", sealed)
    return bundle


def _check(checks: List[Dict[str, Any]], name: str, ok: bool, detail: Any = None) -> bool:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    return bool(ok)


def verify_carrier_bundle(
    bundle_dir: str | Path,
    *,
    authority_key_path: str | Path | None = None,
    selection_key_path: str | Path | None = None,
    offline: bool = False,
) -> Dict[str, Any]:
    """Independently verify a carrier bundle from disk.  Never raises for a
    bad bundle: returns a structured verdict with per-check results."""
    bundle = Path(bundle_dir)
    checks: List[Dict[str, Any]] = []
    try:
        manifest = read_json_file(bundle / "carrier-manifest.json")
    except Exception as exc:  # noqa: BLE001
        _check(checks, "manifest_present", False, f"cannot read manifest: {exc}")
        return {"ok": False, "bundle": str(bundle), "offline": offline,
                "checks": checks, "summary": {"checks": 1, "passed": 0}}

    auth_path = Path(authority_key_path) if authority_key_path else bundle / "trust" / "authority.key"
    sel_path = Path(selection_key_path) if selection_key_path else bundle / "trust" / "selection.key"
    authority_key = load_key(auth_path) if auth_path.exists() else None
    selection_key = load_key(sel_path) if sel_path.exists() else None

    if selection_key is not None:
        _check(checks, "manifest_signature",
               verify_sealed_document(selection_key, manifest),
               {"key": str(sel_path)})
    else:
        _check(checks, "manifest_signature", False, "no selection verification key available")

    hash_mismatches: List[str] = []
    for entry in manifest.get("files", []):
        path = bundle / entry["path"]
        ok = (
            path.exists()
            and path.stat().st_size == int(entry["bytes"])
            and sha256_file(path) == entry["sha256"]
        )
        if not ok:
            hash_mismatches.append(entry["path"])
    _check(checks, "manifest_file_hashes", not hash_mismatches,
           {"mismatches": hash_mismatches, "listed": len(manifest.get("files", []))})

    batch_doc = read_json_file(bundle / "approval-batch.json")
    license_doc = read_json_file(bundle / "license.json")
    receipt = read_json_file(bundle / "receipt.json")
    wall_spec = read_json_file(bundle / "wall-spec.json")

    batch_claims: Optional[Dict[str, Any]] = None
    try:
        if authority_key is None:
            raise CarrierError("authority key missing", code_override="NO_AUTHORITY_KEY")
        batch_claims = verify_approval_batch(authority_key, batch_doc)
        _check(checks, "approval_batch_signature", True,
               {"batch_id": batch_doc.get("batch_id"),
                "plate_id": batch_claims.get("plate_id"),
                "git_commit": batch_claims.get("git_commit")})
    except DeskError as exc:
        _check(checks, "approval_batch_signature", False, exc.to_dict())

    license_claims: Optional[Dict[str, Any]] = None
    try:
        if authority_key is None:
            raise CarrierError("authority key missing", code_override="NO_AUTHORITY_KEY")
        license_claims = verify_license(authority_key, license_doc)
        _check(checks, "license_signature", True,
               {"license_id": license_doc.get("license_id"),
                "version": license_claims.get("license_version")})
    except DeskError as exc:
        _check(checks, "license_signature", False, exc.to_dict())

    if selection_key is not None:
        _check(checks, "receipt_signature",
               verify_sealed_document(selection_key, receipt),
               {"receipt_id": receipt.get("receipt_id")})
    else:
        _check(checks, "receipt_signature", False, "no selection verification key")

    export = receipt.get("export", {})
    png_name = export.get("png_filename", "publish.png")
    png_path = bundle / png_name
    try:
        png = png_path.read_bytes()
        info = png_info(png)
        _check(checks, "publish_png_openable", True,
               {"file": png_name, "width": info.width, "height": info.height,
                "color_mode": info.color_mode, "bit_depth": info.bit_depth,
                "bytes": len(png)})
    except Exception as exc:  # noqa: BLE001
        _check(checks, "publish_png_openable", False, str(exc))
        png = b""
        info = None

    try:
        profile = get_profile(export["profile_id"])
    except DeskError:
        profile = None
    if info is not None and profile is not None:
        violations = check_wall_limits(info, profile, wall_spec or WALL_SPECS.get(export.get("wall_id"), {}))
        _check(checks, "wall_color_size_limits", not violations, {"violations": violations})
    else:
        _check(checks, "wall_color_size_limits", False, "profile or png unavailable")

    if license_claims is not None and profile is not None:
        try:
            rect = Rect.from_dict(export["rect"])
            authorize_export(
                license_claims,
                purpose=export["purpose"],
                profile=profile,
                rect=rect,
                carrier=manifest.get("carrier_type", export.get("carrier")),
            )
            _check(checks, "license_covers_export", True,
                   {"purpose": export["purpose"], "profile": profile.profile_id,
                    "rect": export["rect"], "carrier": manifest.get("carrier_type")})
        except DeskError as exc:
            _check(checks, "license_covers_export", False, exc.to_dict())

    if png:
        _check(checks, "receipt_png_hash_binding",
               sha256_bytes(png) == export.get("png_sha256"),
               {"receipt_png_sha256": export.get("png_sha256"),
                "actual_png_sha256": sha256_bytes(png)})

    _check(checks, "credential_ids_consistent",
           receipt.get("license_id") == license_doc.get("license_id")
           and receipt.get("approval_batch_id") == batch_doc.get("batch_id"),
           {"receipt_license": receipt.get("license_id"),
            "license_doc": license_doc.get("license_id"),
            "receipt_batch": receipt.get("approval_batch_id"),
            "batch_doc": batch_doc.get("batch_id")})

    if offline:
        local_trust = auth_path.exists() and sel_path.exists() and str(bundle) in str(auth_path)
        _check(checks, "offline_trust_material_local", local_trust,
               {"authority_key": str(auth_path), "selection_key": str(sel_path)})

    passed = sum(1 for item in checks if item["ok"])
    return {
        "ok": passed == len(checks),
        "bundle": str(bundle),
        "offline": offline,
        "checks": checks,
        "summary": {"checks": len(checks), "passed": passed,
                    "failed": len(checks) - passed},
        "receipt_id": receipt.get("receipt_id"),
        "export": export,
    }
