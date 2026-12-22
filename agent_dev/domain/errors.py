"""Stable public error codes returned by commands and APIs."""

from enum import StrEnum
from typing import NoReturn


class ErrorCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    STALE_VERSION = "STALE_VERSION"
    LEASE_CONFLICT = "LEASE_CONFLICT"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    CAPACITY_EXHAUSTED = "CAPACITY_EXHAUSTED"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    EXTERNAL_TRANSIENT = "EXTERNAL_TRANSIENT"


class DomainError(Exception):
    """A normalized error. Messages must be safe public descriptions, not raw output.

    Retryable describes eligibility, not permission for an immediate retry.
    Capacity requires scheduling; capability and verification need remediation.
    """

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code

    @property
    def retryable(self) -> bool:
        return self.code in {
            ErrorCode.STALE_VERSION,
            ErrorCode.LEASE_CONFLICT,
            ErrorCode.CAPACITY_EXHAUSTED,
            ErrorCode.EXTERNAL_TRANSIENT,
        }


def swallowed(exc: DomainError, value: object = None) -> object:
    """``value`` for an error a caller may pass over (another step reports it); a decoy detection
    (kind "honeytoken", T-143) is raised again: it stops the step wherever it is found."""
    if getattr(exc, "kind", None) == "honeytoken":
        raise exc
    return value


def settings_changed_elsewhere() -> NoReturn:
    raise DomainError(ErrorCode.STALE_VERSION, "다른 화면에서 설정이 바뀌었습니다. 다시 불러온 뒤 저장해주세요.")
