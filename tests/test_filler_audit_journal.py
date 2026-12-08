"""Unit tests for filler_audit_journal subpackage."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from braze_alloy_query.alloy_sqlite_db import AlloyLedgerStorage
from braze_alloy_query.filler_audit_journal import FillerAuditJournalService, GENESIS_HASH


class TestFillerAuditJournal(unittest.TestCase):
    def test_hash_chain_append_and_verify(self) -> None:
        storage = AlloyLedgerStorage(":memory:")
        try:
            journal = FillerAuditJournalService(storage, config_hash="cfg-1")
            r1 = journal.record_decision("cfg-1", "OP-1", "BAg-8", "BAg-8", "ALLOW", None, {"lane": "stable"})
            r2 = journal.record_decision("cfg-1", "OP-2", "BAg-1", "BAg-1", "BLOCK", "BLK-BAg-1-AAA", {"lane": "stable"})
            self.assertEqual(r1.prev_hash, GENESIS_HASH)
            self.assertEqual(r2.prev_hash, r1.entry_hash)

            verify = journal.verify_chain()
            self.assertTrue(verify.valid)
            self.assertEqual(verify.total_entries, 2)
            self.assertEqual(verify.head_hash, r2.entry_hash)
        finally:
            storage.close()

    def test_tamper_detection_on_modified_payload(self) -> None:
        storage = AlloyLedgerStorage(":memory:")
        try:
            journal = FillerAuditJournalService(storage, config_hash="cfg-1")
            journal.record_decision("cfg-1", "OP-1", "BAg-8", "BAg-8", "ALLOW", None, {"lane": "stable"})
            journal.record_decision("cfg-1", "OP-2", "BAg-1", "BAg-1", "BLOCK", "BLK-01", {"lane": "stable"})

            with storage.immediate_write() as conn:
                conn.execute(
                    "UPDATE decision_journal SET payload_json = ? WHERE seq_no = 1",
                    (json.dumps({"tampered": True}),),
                )
            verify = journal.verify_chain()
            self.assertFalse(verify.valid)
            self.assertEqual(verify.broken_seq_no, 1)
            self.assertEqual(verify.reason, "ENTRY_HASH_TAMPERED")
        finally:
            storage.close()

    def test_atomic_json_export_succeeds_and_leaves_no_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = AlloyLedgerStorage(":memory:")
            try:
                journal = FillerAuditJournalService(storage, config_hash="cfg-1")
                journal.record_decision("cfg-1", "OP-1", "HL204", "BCuP-5", "ALLOW", None, {})
                export_file = Path(tmpdir) / "exports" / "receipts.json"
                report = journal.export_atomic_json(export_file, config_hash="cfg-1")
                self.assertTrue(report.success)
                self.assertEqual(report.status_code, "EXPORT_ATOMIC_OK")
                self.assertEqual(report.exported_count, 1)
                self.assertTrue(export_file.is_file())
                leftovers = [p for p in export_file.parent.iterdir() if p.name.startswith(".audit_export_")]
                self.assertEqual(leftovers, [])
                parsed = json.loads(export_file.read_text(encoding="utf-8"))
                self.assertTrue(parsed["chain_verification"]["valid"])
            finally:
                storage.close()

    def test_unwritable_export_blocker_file_returns_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            blocker = Path(tmpdir) / "blocker_file"
            blocker.write_text("file-blocking-dir", encoding="utf-8")
            bad_target = blocker / "nested_export.json"

            storage = AlloyLedgerStorage(":memory:")
            try:
                journal = FillerAuditJournalService(storage, config_hash="cfg-1")
                journal.record_decision("cfg-1", "OP-1", "BAg-8", "BAg-8", "ALLOW", None, {})
                report = journal.export_atomic_json(bad_target, config_hash="cfg-1")
                self.assertFalse(report.success)
                self.assertEqual(report.status_code, "EXPORT_PATH_UNWRITABLE")
                self.assertIsNotNone(report.error_detail)
            finally:
                storage.close()

    def test_config_hash_summary_cache_and_invalidation(self) -> None:
        storage = AlloyLedgerStorage(":memory:")
        try:
            journal = FillerAuditJournalService(storage, config_hash="cfg-1")
            journal.record_decision("cfg-1", "OP-1", "BAg-8", "BAg-8", "ALLOW", None, {})
            rows1 = journal.list_receipts(config_hash="cfg-1")
            self.assertEqual(len(rows1), 1)
            self.assertEqual(journal.cache_size, 1)

            evicted = journal.invalidate_by_config("cfg-2")
            self.assertEqual(evicted, 1)
            self.assertEqual(journal.cache_size, 0)
            self.assertEqual(journal.invalidation_count, 1)
        finally:
            storage.close()

    def test_empty_journal_verification_is_valid(self) -> None:
        storage = AlloyLedgerStorage(":memory:")
        try:
            journal = FillerAuditJournalService(storage, config_hash="cfg-0")
            verify = journal.verify_chain()
            self.assertTrue(verify.valid)
            self.assertEqual(verify.total_entries, 0)
            self.assertEqual(verify.head_hash, GENESIS_HASH)
        finally:
            storage.close()


if __name__ == "__main__":
    unittest.main()
