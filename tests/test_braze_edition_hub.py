"""Unit tests for braze_edition_hub subpackage."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from braze_alloy_query.alloy_sqlite_db import AlloyLedgerStorage
from braze_alloy_query.braze_edition_hub import BrazeEditionHubService, EditionCommitError

ROOT = Path(__file__).resolve().parents[1]


class TestBrazeEditionHub(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = json.loads((ROOT / "configs" / "alloy_catalog.json").read_text(encoding="utf-8"))
        self.policy = json.loads((ROOT / "configs" / "braze_policy.json").read_text(encoding="utf-8"))

    def test_sqlite_wal_bootstrap_and_initial_edition(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "editions.sqlite"
            storage = AlloyLedgerStorage(db_path)
            try:
                hub = BrazeEditionHubService(storage, self.catalog, self.policy)
                status = hub.get_status()
                self.assertEqual(status["active_version"], 1)
                self.assertTrue(status["storage"]["wal_enabled"])
                self.assertFalse(status["storage"]["is_degraded"])
            finally:
                storage.close()

    def test_stale_version_lock_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = AlloyLedgerStorage(Path(tmpdir) / "editions.sqlite")
            try:
                hub = BrazeEditionHubService(storage, self.catalog, self.policy)
                hub.publish_edition(self.catalog, self.policy, expected_version=1, canary_percent=100, notes="v2")
                with self.assertRaises(EditionCommitError) as ctx:
                    hub.publish_edition(self.catalog, self.policy, expected_version=1, canary_percent=100, notes="stale")
                self.assertEqual(ctx.exception.code, "STALE_VERSION_CONFLICT")
            finally:
                storage.close()

    def test_canary_percentage_routing_determinism_and_split(self) -> None:
        storage = AlloyLedgerStorage(":memory:")
        try:
            hub = BrazeEditionHubService(storage, self.catalog, self.policy, canary_salt="unit-salt")
            hub.publish_edition(self.catalog, self.policy, expected_version=1, canary_percent=35, notes="canary-35")
            lanes = [hub.route_request(f"OP-{i:03d}").lane for i in range(100)]
            self.assertIn("canary", lanes)
            self.assertIn("stable", lanes)
            # Same operator always maps to same lane
            r1 = hub.route_request("OP-007")
            r2 = hub.route_request("OP-007")
            self.assertEqual(r1.lane, r2.lane)
            self.assertEqual(r1.bucket_0_to_99, r2.bucket_0_to_99)
        finally:
            storage.close()

    def test_publish_and_rollback_broadcast_invalidation(self) -> None:
        storage = AlloyLedgerStorage(":memory:")
        try:
            hub = BrazeEditionHubService(storage, self.catalog, self.policy)
            events: list[tuple[str, str]] = []
            hub.register_invalidation_listener("filler_syngraph", lambda h: (events.append(("filler_syngraph", h)) or 1))
            hub.register_invalidation_listener("cadmium_ban_gate", lambda h: (events.append(("cadmium_ban_gate", h)) or 1))
            hub.register_invalidation_listener("filler_audit_journal", lambda h: (events.append(("filler_audit_journal", h)) or 1))

            pub = hub.publish_edition(self.catalog, self.policy, expected_version=1, canary_percent=100, notes="promote")
            self.assertEqual(pub.active_version, 2)
            self.assertEqual(pub.invalidated_modules, ("filler_syngraph", "cadmium_ban_gate", "filler_audit_journal"))

            rb = hub.rollback_to_version(target_version=1, expected_version=2, notes="revert")
            self.assertEqual(rb.active_version, 1)
            self.assertEqual(len(events), 6)
        finally:
            storage.close()

    def test_unwritable_path_blocker_file_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            blocker = Path(tmpdir) / "blocker_regular_file"
            blocker.write_text("not-a-directory", encoding="utf-8")
            unwritable_db = blocker / "nested.sqlite"

            storage = AlloyLedgerStorage(unwritable_db)
            try:
                diag = storage.diagnostics()
                self.assertTrue(diag.is_degraded)
                self.assertIn("PATH_UNWRITABLE", diag.fallback_reason or "")
                hub = BrazeEditionHubService(storage, self.catalog, self.policy)
                status = hub.get_status()
                self.assertEqual(status["active_version"], 1)
                self.assertTrue(status["storage"]["is_degraded"])
            finally:
                storage.close()

    def test_invalid_canary_percent_and_missing_rollback_target(self) -> None:
        storage = AlloyLedgerStorage(":memory:")
        try:
            hub = BrazeEditionHubService(storage, self.catalog, self.policy)
            with self.assertRaises(ValueError):
                hub.publish_edition(self.catalog, self.policy, expected_version=1, canary_percent=105)
            with self.assertRaises(EditionCommitError) as ctx:
                hub.rollback_to_version(target_version=99, expected_version=1)
            self.assertEqual(ctx.exception.code, "EDITION_NOT_FOUND")
        finally:
            storage.close()


if __name__ == "__main__":
    unittest.main()
