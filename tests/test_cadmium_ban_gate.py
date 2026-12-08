"""Unit tests for cadmium_ban_gate subpackage."""

from __future__ import annotations

import json
import random
import unittest
from pathlib import Path

from braze_alloy_query.cadmium_ban_gate import (
    BrazingContext,
    CadmiumBanGateService,
    GateOutcome,
)

ROOT = Path(__file__).resolve().parents[1]


class TestCadmiumBanGate(unittest.TestCase):
    def setUp(self) -> None:
        catalog = json.loads((ROOT / "configs" / "alloy_catalog.json").read_text(encoding="utf-8"))
        policy = json.loads((ROOT / "configs" / "braze_policy.json").read_text(encoding="utf-8"))
        self.alloys = {a["alloy_id"]: a for a in catalog["alloys"]}
        self.rules = policy["rules"]
        self.gate = CadmiumBanGateService(self.rules, config_hash="pol-v1")

    def test_rule_order_invariance_and_conflicts(self) -> None:
        ctx = BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=True, base_metal="stainless_steel", joint_gap_mm=0.06)
        base_dec = self.gate.arbitrate(self.alloys["BAg-1"], ctx, config_hash="pol-v1")
        self.assertEqual(base_dec.outcome, GateOutcome.BLOCK)
        self.assertEqual(base_dec.primary_rule_id, "HARD_BLOCK_ROHS_CADMIUM")
        self.assertIsNotNone(base_dec.block_voucher_id)
        self.assertTrue(any(c.overridden_rule_id == "LEGACY_LOW_MELTING_ALLOW" for c in base_dec.conflicts))

        shuffled = list(self.rules)
        random.Random(42).shuffle(shuffled)
        shuffled_gate = CadmiumBanGateService(shuffled, config_hash="pol-v1")
        shuf_dec = shuffled_gate.arbitrate(self.alloys["BAg-1"], ctx, config_hash="pol-v1")
        self.assertEqual(base_dec.outcome, shuf_dec.outcome)
        self.assertEqual(base_dec.primary_rule_id, shuf_dec.primary_rule_id)
        self.assertEqual(base_dec.block_voucher_id, shuf_dec.block_voucher_id)
        self.assertEqual(base_dec.conflicts, shuf_dec.conflicts)

    def test_vacuum_zinc_volatilization_block_for_bag7(self) -> None:
        ctx = BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=False, base_metal="copper", joint_gap_mm=0.07)
        dec = self.gate.arbitrate(self.alloys["BAg-7"], ctx, config_hash="pol-v1")
        self.assertEqual(dec.outcome, GateOutcome.BLOCK)
        self.assertEqual(dec.primary_rule_id, "HARD_BLOCK_VACUUM_ZINC")
        self.assertEqual(dec.reason_code, "VACUUM_ZINC_VOLATILIZATION_RISK")

    def test_phosphide_brittle_block_on_stainless_vs_allow_on_copper(self) -> None:
        steel_ctx = BrazingContext(vacuum_brazing=False, rohs_required=True, aviation_spec=True, base_metal="stainless_steel", joint_gap_mm=0.08)
        dec_steel = self.gate.arbitrate(self.alloys["BCuP-5"], steel_ctx, config_hash="pol-v1")
        self.assertEqual(dec_steel.outcome, GateOutcome.BLOCK)
        self.assertEqual(dec_steel.reason_code, "BRITTLE_PHOSPHIDE_INTERFACE")

        copper_ctx = BrazingContext(vacuum_brazing=False, rohs_required=True, aviation_spec=True, base_metal="copper", joint_gap_mm=0.08)
        dec_copper = self.gate.arbitrate(self.alloys["BCuP-5"], copper_ctx, config_hash="pol-v1")
        self.assertEqual(dec_copper.outcome, GateOutcome.ALLOW)
        self.assertEqual(dec_copper.reason_code, "COPPER_PHOSPHORUS_QUALIFIED")

    def test_clearance_mismatch_triggers_conditional(self) -> None:
        ctx = BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=True, base_metal="titanium", joint_gap_mm=0.22)
        dec = self.gate.arbitrate(self.alloys["BAg-8"], ctx, config_hash="pol-v1")
        self.assertEqual(dec.outcome, GateOutcome.CONDITIONAL)
        self.assertEqual(dec.reason_code, "CLEARANCE_MISMATCH")

    def test_vacuum_eutectic_allow_for_bag8(self) -> None:
        ctx = BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=True, base_metal="titanium", joint_gap_mm=0.05)
        dec = self.gate.arbitrate(self.alloys["BAg-8"], ctx, config_hash="pol-v1")
        self.assertEqual(dec.outcome, GateOutcome.ALLOW)
        self.assertIsNone(dec.block_voucher_id)

    def test_config_hash_cache_and_invalidation(self) -> None:
        ctx = BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=True, base_metal="titanium", joint_gap_mm=0.05)
        d1 = self.gate.arbitrate(self.alloys["BAg-8"], ctx, config_hash="pol-v1")
        self.assertFalse(d1.cache_hit)
        d2 = self.gate.arbitrate(self.alloys["BAg-8"], ctx, config_hash="pol-v1")
        self.assertTrue(d2.cache_hit)

        evicted = self.gate.invalidate_by_config("pol-v2")
        self.assertEqual(evicted, 1)
        d3 = self.gate.arbitrate(self.alloys["BAg-8"], ctx, config_hash="pol-v2")
        self.assertFalse(d3.cache_hit)


if __name__ == "__main__":
    unittest.main()
