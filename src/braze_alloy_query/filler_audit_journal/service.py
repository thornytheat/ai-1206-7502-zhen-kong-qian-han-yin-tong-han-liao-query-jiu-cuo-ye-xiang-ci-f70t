"""SHA-256 hash-chained decision receipt journal with config-hash cache and atomic export."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from braze_alloy_query.alloy_sqlite_db import AlloyLedgerStorage

from .contracts import (
    AuditReceipt,
    ChainVerificationResult,
    GENESIS_HASH,
    JournalExportReport,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _compute_entry_hash(
    seq_no: int,
    prev_hash: str,
    config_hash: str,
    payload: dict[str, object],
) -> str:
    canonical = json.dumps(
        {
            "seq_no": seq_no,
            "prev_hash": prev_hash,
            "config_hash": config_hash,
            "payload": payload,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class FillerAuditJournalService:
    """Persists tamper-evident decision receipts and exports atomic JSON snapshots."""

    def __init__(self, storage: AlloyLedgerStorage, config_hash: str = "bootstrap") -> None:
        self._storage = storage
        self._config_hash = config_hash
        self._summary_cache: dict[str, list[dict[str, object]]] = {}
        self._invalidation_count = 0

    def invalidate_by_config(self, new_config_hash: str) -> int:
        evicted = len(self._summary_cache)
        self._summary_cache.clear()
        self._config_hash = new_config_hash
        self._invalidation_count += 1
        return evicted

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    @property
    def cache_size(self) -> int:
        return len(self._summary_cache)

    def record_decision(
        self,
        config_hash: str,
        operator_id: str,
        raw_query: str,
        selected_alloy: str | None,
        gate_outcome: str,
        block_voucher_id: str | None,
        detail: dict[str, object],
    ) -> AuditReceipt:
        if self._config_hash != config_hash:
            self._summary_cache.clear()
            self._config_hash = config_hash

        now = _utc_now()
        payload: dict[str, object] = {
            "operator_id": operator_id,
            "raw_query": raw_query,
            "selected_alloy": selected_alloy,
            "gate_outcome": gate_outcome,
            "block_voucher_id": block_voucher_id,
            "detail": detail,
        }

        with self._storage.immediate_write() as conn:
            last = conn.execute(
                "SELECT seq_no, entry_hash FROM decision_journal ORDER BY seq_no DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(last["entry_hash"]) if last else GENESIS_HASH
            next_seq = (int(last["seq_no"]) + 1) if last else 1
            entry_hash = _compute_entry_hash(next_seq, prev_hash, config_hash, payload)
            receipt_id = f"RCP-{next_seq:06d}-{entry_hash[:8].upper()}"

            conn.execute(
                """
                INSERT INTO decision_journal (
                    seq_no, receipt_id, prev_hash, entry_hash, config_hash, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    next_seq,
                    receipt_id,
                    prev_hash,
                    entry_hash,
                    config_hash,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )

        self._summary_cache.pop(config_hash, None)
        return AuditReceipt(
            seq_no=next_seq,
            receipt_id=receipt_id,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            config_hash=config_hash,
            operator_id=operator_id,
            raw_query=raw_query,
            selected_alloy=selected_alloy,
            gate_outcome=gate_outcome,
            block_voucher_id=block_voucher_id,
            created_at=now,
            payload=payload,
        )

    def list_receipts(self, config_hash: str | None = None) -> list[dict[str, object]]:
        if config_hash and config_hash in self._summary_cache and self._config_hash == config_hash:
            return list(self._summary_cache[config_hash])

        with self._storage.read_session() as conn:
            if config_hash:
                rows = conn.execute(
                    """
                    SELECT seq_no, receipt_id, prev_hash, entry_hash, config_hash, payload_json, created_at
                    FROM decision_journal WHERE config_hash = ? ORDER BY seq_no ASC
                    """,
                    (config_hash,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT seq_no, receipt_id, prev_hash, entry_hash, config_hash, payload_json, created_at
                    FROM decision_journal ORDER BY seq_no ASC
                    """
                ).fetchall()

        out: list[dict[str, object]] = []
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            out.append({
                "seq_no": int(row["seq_no"]),
                "receipt_id": str(row["receipt_id"]),
                "prev_hash": str(row["prev_hash"]),
                "entry_hash": str(row["entry_hash"]),
                "config_hash": str(row["config_hash"]),
                "created_at": str(row["created_at"]),
                "payload": payload,
            })

        if config_hash and self._config_hash == config_hash:
            self._summary_cache[config_hash] = list(out)
        return out

    def verify_chain(self) -> ChainVerificationResult:
        with self._storage.read_session() as conn:
            rows = conn.execute(
                """
                SELECT seq_no, prev_hash, entry_hash, config_hash, payload_json
                FROM decision_journal ORDER BY seq_no ASC
                """
            ).fetchall()

        expected_prev = GENESIS_HASH
        for row in rows:
            seq_no = int(row["seq_no"])
            prev_hash = str(row["prev_hash"])
            stored_hash = str(row["entry_hash"])
            cfg_hash = str(row["config_hash"])
            payload = json.loads(str(row["payload_json"]))

            if prev_hash != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(rows),
                    head_hash=expected_prev,
                    broken_seq_no=seq_no,
                    reason="PREV_HASH_MISMATCH",
                )
            recomputed = _compute_entry_hash(seq_no, prev_hash, cfg_hash, payload)
            if recomputed != stored_hash:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(rows),
                    head_hash=expected_prev,
                    broken_seq_no=seq_no,
                    reason="ENTRY_HASH_TAMPERED",
                )
            expected_prev = stored_hash

        return ChainVerificationResult(
            valid=True,
            total_entries=len(rows),
            head_hash=expected_prev,
            broken_seq_no=None,
            reason="CHAIN_INTACT",
        )

    def export_atomic_json(self, target_path: str | Path, config_hash: str | None = None) -> JournalExportReport:
        dest = Path(target_path)
        active_cfg = config_hash or self._config_hash
        records = self.list_receipts(config_hash=config_hash)
        chain_state = self.verify_chain()
        document = {
            "exported_at": _utc_now(),
            "config_hash": active_cfg,
            "chain_verification": chain_state.to_dict(),
            "receipts": records,
        }
        serialized = json.dumps(document, ensure_ascii=False, indent=2) + "\n"

        tmp_name: str | None = None
        try:
            parent = dest.parent
            if parent.exists() and not parent.is_dir():
                raise OSError(f"Export parent path is a regular file: {parent}")
            parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(parent),
                prefix=".audit_export_",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_name = tmp_file.name
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, str(dest))
            return JournalExportReport(
                success=True,
                target_path=str(dest),
                exported_count=len(records),
                config_hash=active_cfg,
                status_code="EXPORT_ATOMIC_OK",
            )
        except OSError as exc:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            return JournalExportReport(
                success=False,
                target_path=str(dest),
                exported_count=0,
                config_hash=active_cfg,
                status_code="EXPORT_PATH_UNWRITABLE",
                error_detail=f"{type(exc).__name__}: {exc}",
            )
