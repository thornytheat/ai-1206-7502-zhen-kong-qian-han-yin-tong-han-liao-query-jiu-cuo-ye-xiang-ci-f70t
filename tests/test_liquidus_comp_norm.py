"""Unit tests for liquidus_comp_norm subpackage."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from pathlib import Path

from braze_alloy_query.liquidus_comp_norm import (
    ClearanceClass,
    LiquidusCompNormService,
)

ROOT = Path(__file__).resolve().parents[1]


class TestLiquidusCompNorm(unittest.TestCase):
    def setUp(self) -> None:
        catalog = json.loads((ROOT / "configs" / "alloy_catalog.json").read_text(encoding="utf-8"))
        self.service = LiquidusCompNormService(catalog["alloys"])

    def test_fahrenheit_to_celsius_decimal_conversion(self) -> None:
        win = self.service.parse_thermal_window("1434.2°F")
        self.assertEqual(win.source_unit, "F")
        self.assertTrue(win.is_eutectic)
        self.assertEqual(win.solidus_c, Decimal("779.00"))
        self.assertEqual(win.liquidus_c, Decimal("779.00"))

    def test_thermal_range_freezing_range_and_inverted_error(self) -> None:
        valid = self.service.parse_thermal_window("643-802°C")
        self.assertEqual(valid.solidus_c, Decimal("643.00"))
        self.assertEqual(valid.liquidus_c, Decimal("802.00"))
        self.assertEqual(valid.freezing_range_c, Decimal("159.00"))
        self.assertFalse(valid.is_eutectic)

        bad = self.service.parse_thermal_window("850-650°C")
        self.assertEqual(bad.parse_error, "SOLIDUS_EXCEEDS_LIQUIDUS")

    def test_composition_formula_and_balance_inference(self) -> None:
        comp = self.service.parse_composition("Ag 15%, P 5%, Cu bal")
        self.assertTrue(comp.is_complete)
        self.assertEqual(comp.inferred_balance_element, "Cu")
        self.assertAlmostEqual(comp.get_pct("Cu"), 80.0, places=3)
        self.assertAlmostEqual(comp.total_pct, 100.0, places=3)

    def test_composition_overflow_warning(self) -> None:
        comp = self.service.parse_composition("Ag72Cu35")
        self.assertFalse(comp.is_complete)
        self.assertIn("COMPOSITION_SUM_EXCEEDS_100", comp.parse_warnings)

    def test_clearance_half_open_boundary_intervals(self) -> None:
        b1 = self.service.normalize_clearance("", explicit_gap_mm=0.05)
        b2 = self.service.normalize_clearance("", explicit_gap_mm=0.13)
        b3 = self.service.normalize_clearance("间隙 2 mil")
        self.assertEqual(b1.clearance_class, ClearanceClass.STANDARD_VACUUM)
        self.assertEqual(b2.clearance_class, ClearanceClass.WIDE_BRIDGE)
        self.assertEqual(b3.clearance_class, ClearanceClass.STANDARD_VACUUM)
        self.assertAlmostEqual(b3.gap_mm or 0.0, 0.0508, places=4)

    def test_catalog_match_scoring_identifies_ag_cu_eutectic(self) -> None:
        spec = self.service.normalize_query("Ag72Cu28 779°C", explicit_gap_mm=0.05)
        self.assertIn("BAg-8", spec.matched_catalog_scores)
        top = max(spec.matched_catalog_scores, key=lambda k: spec.matched_catalog_scores[k])
        self.assertEqual(top, "BAg-8")


if __name__ == "__main__":
    unittest.main()
