"""Stable machine-readable errors for the image verification desk."""

from __future__ import annotations

from typing import Any, Dict


class DeskError(Exception):
    code = "DESK_ERROR"
    exit_code = 10

    def __init__(
        self,
        message: str,
        *,
        code_override: str | None = None,
        exit_code_override: int | None = None,
        **details: Any,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code_override:
            self.code = code_override
        if exit_code_override is not None:
            self.exit_code = exit_code_override
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        body = {"ok": False, "code": self.code, "error": self.message}
        body.update(self.details)
        return body


class DeskValidationError(DeskError):
    code = "DESK_VALIDATION_ERROR"
    exit_code = 11


class ArtworkError(DeskError):
    code = "ARTWORK_ASSEMBLY_ERROR"
    exit_code = 12


class ApprovalError(DeskError):
    code = "APPROVAL_VERIFICATION_FAILED"
    exit_code = 13


class AuthorizationError(DeskError):
    code = "AUTHORIZATION_DENIED"
    exit_code = 14


class WallConstraintError(DeskError):
    code = "WALL_CONSTRAINT_VIOLATION"
    exit_code = 15


class CarrierError(DeskError):
    code = "CARRIER_MANIFEST_MISMATCH"
    exit_code = 16


class ConfidentialityError(DeskError):
    code = "CONFIDENTIALITY_CONTROL_FAILED"
    exit_code = 17


class OfflineCredentialError(DeskError):
    code = "OFFLINE_NEW_CREDENTIAL_UNAVAILABLE"
    exit_code = 18


class HangIrrevocableError(DeskError):
    code = "PUBLIC_HANG_IRREVOCABLE"
    exit_code = 19


class GrantReuseError(DeskError):
    code = "RENDER_GRANT_ALREADY_USED"
    exit_code = 20
