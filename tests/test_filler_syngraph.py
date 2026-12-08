"""Unit tests for filler_syngraph subpackage."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from braze_alloy_query.filler_syngraph import FillerSynGraphService

ROOT = Path(__file__).resolve().parents[1]


class TestFillerSynGraph(unittest.TestCase):
    def setUp(self) -> None:
        catalog = json.loads((ROOT / "configs" / "alloy_catalog.json").read_text(encoding="utf-8"))
        self.alloys = catalog["alloys"]
        self.edges = catalog["synonym_edges"]
        self.graph = FillerSynGraphService(self.alloys, self.edges, config_hash="cfg-v1")

    def test_tarjan_scc_cycle_folding(self) -> None:
        res = self.graph.expand(["银铜磷15"], config_hash="cfg-v1", beam_width=5, max_hops=3)
        self.assertTrue(len(res.folded_cycles) >= 1)
        cycle_members = {m for c in res.folded_cycles for m in c.members}
        self.assertIn("BCuP-5", cycle_members)
        self.assertIn("HL204", cycle_members)
        self.assertIn("Ag15Cu80P5", cycle_members)
        self.assertIn("BCuP-5", res.equivalent_terms)

    def test_length_normalized_beam_expansion_terminates_on_cycles(self) -> None:
        cyclic_edges = list(self.edges) + [
            {"src": "BAg-8", "dst": "BAg-8", "weight": 0.99},
            {"src": "BAg-8a", "dst": "BAg-8", "weight": 0.80},
        ]
        cyclic_graph = FillerSynGraphService(self.alloys, cyclic_edges, config_hash="cfg-cyc")
        res = cyclic_graph.expand(["银铜72"], config_hash="cfg-cyc", beam_width=4, max_hops=4)
        self.assertIn("BAg-8", res.equivalent_terms)
        self.assertIn("HL308", res.equivalent_terms)
        self.assertTrue(all(c.normalized_score <= 0.0 for c in res.candidates))

    def test_config_hash_cache_hit_and_invalidation(self) -> None:
        first = self.graph.expand(["银铜72"], config_hash="cfg-v1")
        self.assertFalse(first.cache_hit)
        second = self.graph.expand(["银铜72"], config_hash="cfg-v1")
        self.assertTrue(second.cache_hit)
        self.assertEqual(self.graph.cache_size, 1)

        evicted = self.graph.invalidate_by_config("cfg-v2")
        self.assertEqual(evicted, 1)
        self.assertEqual(self.graph.invalidation_count, 1)

        after = self.graph.expand(["银铜72"], config_hash="cfg-v2")
        self.assertFalse(after.cache_hit)

    def test_stale_config_hash_auto_rejected_without_explicit_call(self) -> None:
        self.graph.expand(["HL204"], config_hash="cfg-v1")
        self.assertEqual(self.graph.cache_size, 1)
        res = self.graph.expand(["HL204"], config_hash="cfg-v99")
        self.assertFalse(res.cache_hit)
        self.assertEqual(res.config_hash, "cfg-v99")

    def test_deterministic_representative_regardless_of_edge_order(self) -> None:
        reversed_edges = list(reversed(self.edges))
        g_rev = FillerSynGraphService(self.alloys, reversed_edges, config_hash="cfg-v1")
        r1 = self.graph.expand(["45银低熔"], config_hash="cfg-v1")
        r2 = g_rev.expand(["45银低熔"], config_hash="cfg-v1")
        self.assertEqual(r1.equivalent_terms, r2.equivalent_terms)
        self.assertEqual(
            [c.representative for c in r1.folded_cycles],
            [c.representative for c in r2.folded_cycles],
        )

    def test_unknown_seed_returns_empty_expansion(self) -> None:
        res = self.graph.expand(["NON_EXISTENT_ALLOY"], config_hash="cfg-v1")
        self.assertEqual(res.candidates, ())
        self.assertEqual(res.equivalent_terms, ())


if __name__ == "__main__":
    unittest.main()
