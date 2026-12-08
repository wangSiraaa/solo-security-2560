"""Approval batches, licenses, wall credentials and render grants.

The studio approval authority signs the batch that binds a concrete archived
plate (Git commit + cabinet delivery) to an approved rectangle, purposes,
output profiles and wall color/size envelope.  Licenses are narrower,
purpose/profile-bound grants handed to a wall or review vault.  The selection
side independently re-verifies every signature from files on disk.

This local simulation uses the same HMAC token style as ``anon_station``
(shared key material provisioned to each side); in a deployment these would be
asymmetric signatures with walls holding only public keys.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional

from anon_station.security import load_or_create_key, sign_token, verify_token
from anon_station.errors import TokenError

from . import clock
from .errors import ApprovalError, AuthorizationError, WallConstraintError
from .pixels import Profile, Rect

# ---------------------------------------------------------------------------
# Render profile catalog (purpose-limited qualified image sizes)
# ---------------------------------------------------------------------------

PROFILES: Dict[str, Profile] = {
    "native-r0": Profile("native-r0", 48, 32, "nearest"),
    "wall-public-v1": Profile("wall-public-v1", 144, 96, "nearest"),
    "wall-internal-standard": Profile("wall-internal-standard", 240, 160, "nearest"),
    # Last-hour ad-hoc internal wall size (non-integer scale, bilinear).
    "wall-internal-lastminute": Profile("wall-internal-lastminute", 300, 200, "bilinear"),
    "review-full-native": Profile("review-full-native", 96, 64, "nearest"),
    "review-full-192": Profile("review-full-192", 192, 128, "bilinear"),
}


def get_profile(profile_id: str) -> Profile:
    try:
        return PROFILES[profile_id]
    except KeyError as exc:
        raise AuthorizationError(
            "unknown output profile", code_override="UNKNOWN_PROFILE",
            profile_id=profile_id, known=sorted(PROFILES),
        ) from exc


# Wall color/size limits that the selection side checks independently.
WALL_SPECS: Dict[str, Dict[str, Any]] = {
    "WALL-PUBLIC-EXT": {
        "wall_id": "WALL-PUBLIC-EXT",
        "name": "外展机（断网公示展墙）",
        "online": False,
        "max_width": 160,
        "max_height": 120,
        "allowed_color_modes": ["rgb8"],
        "allowed_color_spaces": ["sRGB"],
        "allowed_carriers": ["offline-machine", "signed-bundle"],
        "required_profile": "wall-public-v1",
    },
    "WALL-INTERNAL": {
        "wall_id": "WALL-INTERNAL",
        "name": "内展墙（最后一小时可临时要新尺寸）",
        "online": True,
        "max_width": 512,
        "max_height": 512,
        "allowed_color_modes": ["rgb8"],
        "allowed_color_spaces": ["sRGB"],
        "allowed_carriers": ["signed-bundle"],
    },
    "REVIEW-VAULT": {
        "wall_id": "REVIEW-VAULT",
        "name": "评选内览金库（仅供内览）",
        "online": True,
        "max_width": 256,
        "max_height": 256,
        "allowed_color_modes": ["rgb8"],
        "allowed_color_spaces": ["sRGB"],
        "allowed_carriers": ["internal-vault"],
    },
}


def get_wall_spec(wall_id: str) -> Dict[str, Any]:
    try:
        return WALL_SPECS[wall_id]
    except KeyError as exc:
        raise WallConstraintError("unknown wall specification", wall_id=wall_id) from exc


# ---------------------------------------------------------------------------
# Key roots and canonical sealed documents (receipts / manifests)
# ---------------------------------------------------------------------------

def load_key(path: str | Path) -> bytes:
    return load_or_create_key(Path(path))


def canonical_bytes(doc: Dict[str, Any]) -> bytes:
    return json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def seal_document(key: bytes, doc: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of ``doc`` with an HMAC-SHA256 ``signature`` field."""
    body = {k: v for k, v in doc.items() if k != "signature"}
    signature = hmac.new(key, canonical_bytes(body), hashlib.sha256).hexdigest()
    sealed = dict(body)
    sealed["signature"] = signature
    return sealed


def verify_sealed_document(key: bytes, doc: Dict[str, Any]) -> bool:
    supplied = doc.get("signature")
    if not isinstance(supplied, str):
        return False
    body = {k: v for k, v in doc.items() if k != "signature"}
    expected = hmac.new(key, canonical_bytes(body), hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied, expected)


def verify_desk_token(key: bytes, token: Optional[str], expected_type: str) -> Dict[str, Any]:
    try:
        return verify_token(token, key, expected_type=expected_type)
    except TokenError as exc:
        raise ApprovalError(
            f"signed credential failed verification: {exc.message}",
            code_override=exc.code,
            expected_type=expected_type,
        ) from exc


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(5).upper()}"


# ---------------------------------------------------------------------------
# Approval batches
# ---------------------------------------------------------------------------

BATCH_SCHEMA = "image-desk-approval-batch/1"
LICENSE_SCHEMA = "image-desk-license/1"
WALL_CRED_SCHEMA = "image-desk-wall-credential/1"
GRANT_SCHEMA = "image-desk-render-grant/1"


def issue_approval_batch(
    key: bytes,
    *,
    batch_id: str,
    authority: str,
    plate_id: str,
    git_repo: str,
    git_commit: str,
    git_branch: str,
    artwork_id: str,
    canvas_width: int,
    canvas_height: int,
    delivery_rids: List[str],
    approvals: List[Dict[str, Any]],
    ttl_seconds: int = 30 * 24 * 3600,
) -> Dict[str, Any]:
    ts = clock.now()
    claims = {
        "typ": "desk-approval-batch",
        "batch_id": batch_id,
        "authority": authority,
        "plate_id": plate_id,
        "git_repo": git_repo,
        "git_commit": git_commit,
        "git_branch": git_branch,
        "artwork_id": artwork_id,
        "canvas": {"width": canvas_width, "height": canvas_height},
        "delivery_rids": delivery_rids,
        "approvals": approvals,
        "iat": ts,
        "exp": ts + ttl_seconds,
    }
    return {
        "schema": BATCH_SCHEMA,
        "batch_id": batch_id,
        "issued_at_iso": clock.iso(ts),
        "token": sign_token(claims, key),
    }


def verify_approval_batch(key: bytes, batch: Dict[str, Any]) -> Dict[str, Any]:
    if batch.get("schema") != BATCH_SCHEMA:
        raise ApprovalError("not an approval batch document")
    claims = verify_desk_token(key, batch.get("token"), "desk-approval-batch")
    if batch.get("batch_id") != claims.get("batch_id"):
        raise ApprovalError(
            "approval batch outer id does not match signed claims",
            code_override="CREDENTIAL_DOC_MISMATCH",
            outer_batch_id=batch.get("batch_id"), signed_batch_id=claims.get("batch_id"),
        )
    return claims


def make_approval_entry(
    *,
    grant_id: str,
    rect_id: str,
    rect: Rect,
    purposes: List[str],
    profiles: List[str],
    envelope_max: int = 512,
    carriers: List[str],
    on_demand_render: bool,
    public_hang_revocable: bool,
) -> Dict[str, Any]:
    return {
        "grant_id": grant_id,
        "rect_id": rect_id,
        "rect": rect.to_dict(),
        "purposes": purposes,
        "profiles": profiles,
        "envelope": {
            "max_width": envelope_max,
            "max_height": envelope_max,
            "allowed_color_modes": ["rgb8"],
            "allowed_color_spaces": ["sRGB"],
            "resample": ["nearest", "bilinear"],
        },
        "allowed_carriers": carriers,
        "on_demand_render": on_demand_render,
        "public_hang_revocable": public_hang_revocable,
    }


def find_approval(batch_claims: Dict[str, Any], rect_id: str) -> Dict[str, Any]:
    for approval in batch_claims.get("approvals", []):
        if approval.get("rect_id") == rect_id:
            return approval
    raise ApprovalError(
        "approval batch contains no grant for rect", rect_id=rect_id,
        batch_id=batch_claims.get("batch_id"),
    )


# ---------------------------------------------------------------------------
# Licenses (narrow grants handed to walls / review vault)
# ---------------------------------------------------------------------------

def issue_license(
    key: bytes,
    *,
    license_id: str,
    license_version: int,
    batch_id: str,
    plate_id: str,
    git_commit: str,
    rect_id: str,
    rect: Rect,
    purposes: List[str],
    profiles: List[str],
    allowed_carriers: List[str],
    holder_wall_id: Optional[str] = None,
    on_demand: bool = False,
    revocable: bool = True,
    ttl_seconds: int = 30 * 24 * 3600,
) -> Dict[str, Any]:
    ts = clock.now()
    claims = {
        "typ": "desk-license",
        "license_id": license_id,
        "license_version": license_version,
        "batch_id": batch_id,
        "plate_id": plate_id,
        "git_commit": git_commit,
        "rect_id": rect_id,
        "rect": rect.to_dict(),
        "purposes": purposes,
        "profiles": profiles,
        "allowed_carriers": allowed_carriers,
        "holder_wall_id": holder_wall_id,
        "on_demand": on_demand,
        "revocable": revocable,
        "iat": ts,
        "exp": ts + ttl_seconds,
    }
    return {
        "schema": LICENSE_SCHEMA,
        "license_id": license_id,
        "license_version": license_version,
        "issued_at_iso": clock.iso(ts),
        "token": sign_token(claims, key),
    }


def verify_license(key: bytes, license_doc: Dict[str, Any]) -> Dict[str, Any]:
    if license_doc.get("schema") != LICENSE_SCHEMA:
        raise ApprovalError("not a license document")
    claims = verify_desk_token(key, license_doc.get("token"), "desk-license")
    if license_doc.get("license_id") != claims.get("license_id"):
        raise ApprovalError(
            "license outer id does not match signed claims",
            code_override="CREDENTIAL_DOC_MISMATCH",
            outer_license_id=license_doc.get("license_id"),
            signed_license_id=claims.get("license_id"),
        )
    if int(license_doc.get("license_version", -1)) != int(claims.get("license_version", -2)):
        raise ApprovalError(
            "license outer version does not match signed claims",
            code_override="CREDENTIAL_DOC_MISMATCH",
        )
    return claims


# ---------------------------------------------------------------------------
# Wall device credentials and one-shot render grants
# ---------------------------------------------------------------------------

def issue_wall_credential(
    key: bytes, *, wall_id: str, kind: str, online: bool, ttl_seconds: int = 30 * 24 * 3600
) -> Dict[str, Any]:
    ts = clock.now()
    claims = {
        "typ": "desk-wall-credential",
        "wall_id": wall_id,
        "kind": kind,
        "online": online,
        "iat": ts,
        "exp": ts + ttl_seconds,
    }
    return {
        "schema": WALL_CRED_SCHEMA,
        "wall_id": wall_id,
        "token": sign_token(claims, key),
    }


def verify_wall_credential(key: bytes, credential_doc: Dict[str, Any]) -> Dict[str, Any]:
    if credential_doc.get("schema") != WALL_CRED_SCHEMA:
        raise ApprovalError("not a wall credential document")
    claims = verify_desk_token(key, credential_doc.get("token"), "desk-wall-credential")
    if credential_doc.get("wall_id") != claims.get("wall_id"):
        raise ApprovalError(
            "wall credential outer wall_id does not match signed claims",
            code_override="CREDENTIAL_DOC_MISMATCH",
        )
    return claims


def issue_render_grant(
    selection_key: bytes,
    *,
    grant_id: str,
    wall_id: str,
    license_id: str,
    batch_id: str,
    rect_id: str,
    pack_id: str,
    pack_sha256: str,
    profile: Profile,
    ttl_seconds: int = 900,
) -> Dict[str, Any]:
    ts = clock.now()
    claims = {
        "typ": "desk-render-grant",
        "grant_id": grant_id,
        "wall_id": wall_id,
        "license_id": license_id,
        "batch_id": batch_id,
        "rect_id": rect_id,
        "pack_id": pack_id,
        "pack_sha256": pack_sha256,
        "profile_id": profile.profile_id,
        "width": profile.width,
        "height": profile.height,
        "resample": profile.resample,
        "nonce": secrets.token_hex(8),
        "iat": ts,
        "exp": ts + ttl_seconds,
    }
    return {
        "schema": GRANT_SCHEMA,
        "grant_id": grant_id,
        "issued_at_iso": clock.iso(ts),
        "ttl_seconds": ttl_seconds,
        "token": sign_token(claims, selection_key),
    }


def verify_render_grant(selection_key: bytes, grant_doc: Dict[str, Any]) -> Dict[str, Any]:
    if grant_doc.get("schema") != GRANT_SCHEMA:
        raise ApprovalError("not a render grant document")
    claims = verify_desk_token(selection_key, grant_doc.get("token"), "desk-render-grant")
    if grant_doc.get("grant_id") != claims.get("grant_id"):
        raise ApprovalError(
            "render grant outer id does not match signed claims",
            code_override="CREDENTIAL_DOC_MISMATCH",
        )
    return claims


# ---------------------------------------------------------------------------
# Policy checks used by the independent selection side
# ---------------------------------------------------------------------------

def authorize_export(
    license_claims: Dict[str, Any],
    *,
    purpose: str,
    profile: Profile,
    rect: Rect,
    carrier: str,
) -> None:
    """Raise ``AuthorizationError`` unless the license covers exactly this export."""
    if purpose not in license_claims.get("purposes", []):
        raise AuthorizationError(
            "license does not authorize this purpose",
            code_override="PURPOSE_NOT_AUTHORIZED",
            license_id=license_claims.get("license_id"),
            purpose=purpose,
            allowed_purposes=license_claims.get("purposes"),
        )
    if profile.profile_id not in license_claims.get("profiles", []):
        raise AuthorizationError(
            "license version does not cover this output profile; "
            "a new credential/license is required",
            code_override="PROFILE_NOT_IN_LICENSE",
            license_id=license_claims.get("license_id"),
            license_version=license_claims.get("license_version"),
            requested_profile=profile.profile_id,
            covered_profiles=license_claims.get("profiles"),
        )
    licensed_rect = Rect.from_dict(license_claims["rect"])
    if not licensed_rect.contains_rect(rect):
        raise AuthorizationError(
            "requested rectangle is outside the licensed approved rectangle",
            code_override="RECT_NOT_APPROVED",
            licensed_rect=licensed_rect.to_dict(),
            requested_rect=rect.to_dict(),
        )
    if carrier not in license_claims.get("allowed_carriers", []):
        raise AuthorizationError(
            "carrier is not allowed by this license",
            code_override="CARRIER_NOT_ALLOWED",
            carrier=carrier,
            allowed_carriers=license_claims.get("allowed_carriers"),
        )


def check_envelope(approval: Dict[str, Any], profile: Profile) -> List[str]:
    envelope = approval["envelope"]
    violations: List[str] = []
    if profile.width > int(envelope["max_width"]) or profile.height > int(
        envelope["max_height"]
    ):
        violations.append(
            f"profile {profile.profile_id} {profile.width}x{profile.height} exceeds "
            f"approval envelope {envelope['max_width']}x{envelope['max_height']}"
        )
    if "rgb8" not in envelope.get("allowed_color_modes", []):
        violations.append("approval envelope does not allow rgb8")
    if profile.resample not in envelope.get("resample", ["nearest", "bilinear"]):
        violations.append(f"resample {profile.resample} not in envelope")
    return violations


def check_wall_limits(
    png_info: Any, profile: Profile, wall_spec: Dict[str, Any]
) -> List[str]:
    violations: List[str] = []
    if png_info.width != profile.width or png_info.height != profile.height:
        violations.append(
            f"PNG dimensions {png_info.width}x{png_info.height} do not match "
            f"profile {profile.profile_id} {profile.width}x{profile.height}"
        )
    if png_info.width > int(wall_spec["max_width"]) or png_info.height > int(
        wall_spec["max_height"]
    ):
        violations.append(
            f"output {png_info.width}x{png_info.height} exceeds wall "
            f"{wall_spec['wall_id']} limit {wall_spec['max_width']}x"
            f"{wall_spec['max_height']}"
        )
    if png_info.color_mode not in wall_spec["allowed_color_modes"]:
        violations.append(
            f"color mode {png_info.color_mode} not allowed; wall accepts "
            f"{wall_spec['allowed_color_modes']}"
        )
    if png_info.bit_depth != 8:
        violations.append(f"bit depth {png_info.bit_depth} not allowed (need 8)")
    return violations
