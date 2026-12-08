"""Data contracts for SHA-256 hash-chained decision receipts and atomic JSON export."""

from __future__ import annotations

from dataclasses import dataclass, field

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class AuditReceipt:
    seq_no: int
    receipt_id: str
    prev_hash: str
    entry_hash: str
    config_hash: str
    operator_id: str
    raw_query: str
    selected_alloy: str | None
    gate_outcome: str
    block_voucher_id: str | None
    created_at: str
    payload: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "seq_no": self.seq_no,
            "receipt_id": self.receipt_id,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "config_hash": self.config_hash,
            "operator_id": self.operator_id,
            "raw_query": self.raw_query,
            "selected_alloy": self.selected_alloy,
            "gate_outcome": self.gate_outcome,
            "block_voucher_id": self.block_voucher_id,
            "created_at": self.created_at,
            "payload": dict(self.payload),
        }


@dataclass(frozen=True)
class ChainVerificationResult:
    valid: bool
    total_entries: int
    head_hash: str
    broken_seq_no: int | None = None
    reason: str = "CHAIN_INTACT"

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "total_entries": self.total_entries,
            "head_hash": self.head_hash,
            "broken_seq_no": self.broken_seq_no,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class JournalExportReport:
    success: bool
    target_path: str
    exported_count: int
    config_hash: str
    status_code: str
    error_detail: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "success": self.success,
            "target_path": self.target_path,
            "exported_count": self.exported_count,
            "config_hash": self.config_hash,
            "status_code": self.status_code,
            "error_detail": self.error_detail,
        }
