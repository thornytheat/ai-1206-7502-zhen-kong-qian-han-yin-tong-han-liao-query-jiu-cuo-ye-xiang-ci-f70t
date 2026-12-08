"""Data contracts for SQLite WAL lexicon edition hub and canary traffic routing."""

from __future__ import annotations

from dataclasses import dataclass, field


class EditionCommitError(RuntimeError):
    """Raised when optimistic version locking or edition validation rejects a commit."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CanaryRule:
    canary_percent: int
    salt: str = "aero-vac-braze-2026"

    def validate(self) -> None:
        if not (0 <= self.canary_percent <= 100):
            raise ValueError(f"canary_percent must be within [0, 100], got {self.canary_percent}")
        if not self.salt:
            raise ValueError("salt must not be empty")


@dataclass(frozen=True)
class LexiconEdition:
    edition_id: str
    version_num: int
    config_hash: str
    lexicon_data: dict[str, object]
    policy_data: dict[str, object]
    created_at: str
    notes: str = ""

    def to_summary(self) -> dict[str, object]:
        return {
            "edition_id": self.edition_id,
            "version_num": self.version_num,
            "config_hash": self.config_hash,
            "created_at": self.created_at,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class RolloutRouteDecision:
    operator_id: str
    lane: str
    bucket_0_to_99: int
    selected_version: int
    active_version: int
    canary_version: int | None
    canary_percent: int
    config_hash: str
    lexicon_data: dict[str, object]
    policy_data: dict[str, object]
    degraded_storage: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "operator_id": self.operator_id,
            "lane": self.lane,
            "bucket_0_to_99": self.bucket_0_to_99,
            "selected_version": self.selected_version,
            "active_version": self.active_version,
            "canary_version": self.canary_version,
            "canary_percent": self.canary_percent,
            "config_hash": self.config_hash,
            "degraded_storage": self.degraded_storage,
        }


@dataclass(frozen=True)
class EditionHistoryEntry:
    action: str
    active_version: int
    canary_version: int | None
    canary_percent: int
    config_hash: str
    invalidated_modules: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "active_version": self.active_version,
            "canary_version": self.canary_version,
            "canary_percent": self.canary_percent,
            "config_hash": self.config_hash,
            "invalidated_modules": list(self.invalidated_modules),
        }
