"""Unit tests for alloy_score_cal subpackage."""

from __future__ import annotations

import math
import unittest

from braze_alloy_query.alloy_score_cal import AlloyScoreCalService, CandidateLogits


class TestAlloyScoreCal(unittest.TestCase):
    def setUp(self) -> None:
        self.cal = AlloyScoreCalService(temperature=1.45, energy_threshold=-2.8)

    def test_extreme_logits_decimal_parity(self) -> None:
        extreme_pos = [500.0, 498.5, -500.0, 120.0]
        lse_float = self.cal.shifted_logsumexp(extreme_pos)
        probs_float = self.cal.shifted_softmax(extreme_pos, temperature=1.0)
        lse_dec, probs_dec = self.cal.decimal_reference_softmax(extreme_pos, temperature=1.0)

        self.assertTrue(math.isfinite(lse_float))
        self.assertLess(abs(lse_float - lse_dec), 1e-6)
        for pf, pd in zip(probs_float, probs_dec):
            self.assertTrue(math.isfinite(pf))
            self.assertLess(abs(pf - pd), 1e-6)

        extreme_neg = [-500.0, -502.0, -499.0]
        lse_neg = self.cal.shifted_logsumexp(extreme_neg)
        lse_neg_dec, _ = self.cal.decimal_reference_softmax(extreme_neg, temperature=1.0)
        self.assertLess(abs(lse_neg - lse_neg_dec), 1e-6)

    def test_temperature_scaling_lowers_ece_on_overconfident_logits(self) -> None:
        # Construct an overconfident validation set where logits=6.0 yields ~99% conf on 75% accuracy
        logits_list = [
            [4.5, 0.0, 0.0],
            [4.4, 0.2, 0.1],
            [4.6, 0.0, 0.2],
            [0.1, 4.3, 0.0],
            [0.0, 4.2, 0.1],
            [4.2, 0.5, 0.0],  # misclassified overconfident
            [0.2, 4.1, 0.0],  # misclassified overconfident
            [0.0, 0.1, 4.3],
        ]
        targets = [0, 0, 0, 1, 1, 1, 0, 2]
        metrics = self.cal.fit_temperature(logits_list, targets)
        self.assertGreater(metrics.temperature, 1.0)
        self.assertLess(metrics.nll_after, metrics.nll_before)
        self.assertLess(metrics.ece_after, metrics.ece_before)

    def test_helmholtz_free_energy_ood_rejection(self) -> None:
        in_dist = CandidateLogits(
            labels=("BAg-8", "BAg-8a", "BCuP-5"),
            logits=(7.2, 2.4, -1.0),
        )
        pred_in = self.cal.score_candidates(in_dist)
        self.assertFalse(pred_in.ood.is_ood)
        self.assertEqual(pred_in.top_label, "BAg-8")
        self.assertIsNone(pred_in.ood.reject_reason)

        ood_noise = CandidateLogits(
            labels=("BAg-8", "BAg-8a", "BCuP-5"),
            logits=(-1.3, -1.4, -1.35),
        )
        pred_ood = self.cal.score_candidates(ood_noise)
        self.assertTrue(pred_ood.ood.is_ood)
        self.assertIsNone(pred_ood.top_label)
        self.assertEqual(pred_ood.ood.reject_reason, "OOD_FREE_ENERGY_EXCEEDED")

    def test_softmax_sum_to_one_invariant(self) -> None:
        probs = self.cal.shifted_softmax([-300.0, 10.0, 20.0, 500.0], temperature=2.5)
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertTrue(all(0.0 <= p <= 1.0 for p in probs))

    def test_invalid_inputs_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            AlloyScoreCalService(temperature=0.0)
        with self.assertRaises(ValueError):
            self.cal.shifted_logsumexp([])
        with self.assertRaises(ValueError):
            self.cal.shifted_logsumexp([1.0, float("nan")])

    def test_candidate_logits_length_mismatch(self) -> None:
        bad = CandidateLogits(labels=("BAg-8", "BCuP-5"), logits=(1.0,))
        with self.assertRaises(ValueError):
            self.cal.score_candidates(bad)


if __name__ == "__main__":
    unittest.main()
