"""Unit tests for braze_bench_eval subpackage."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from braze_alloy_query.braze_bench_eval import (
    BrazeBenchEvalService,
    EvalStatus,
    QueryEvalSample,
)

ROOT = Path(__file__).resolve().parents[1]


class TestBrazeBenchEval(unittest.TestCase):
    def setUp(self) -> None:
        self.evaluator = BrazeBenchEvalService()

    def test_empty_and_all_negative_safety(self) -> None:
        samples = [
            QueryEvalSample("Q1", "empty_rel", ("BAg-8",), ()),
            QueryEvalSample("Q2", "empty_pred", (), ("BAg-8",)),
            QueryEvalSample("Q3", "all_neg", ("BAg-1", "BAg-7"), ("BAg-8",)),
        ]
        summary = self.evaluator.evaluate(samples, k=5)
        self.assertEqual(summary.empty_relevant_count, 1)
        self.assertEqual(summary.empty_prediction_count, 1)
        self.assertEqual(summary.all_negative_bucket_count, 1)
        self.assertEqual(summary.valid_query_count, 2)
        self.assertEqual(summary.macro_mrr, 0.0)
        self.assertEqual(summary.macro_ndcg_at_k, 0.0)
        self.assertEqual(summary.macro_recall_at_k, 0.0)
        self.assertEqual(summary.bucket_metrics["all_neg"]["status"], EvalStatus.ALL_NEGATIVE_BUCKET.value)

    def test_mrr_ndcg_recall_exact_values(self) -> None:
        samples = [
            QueryEvalSample("Q-HIT-1", "silver", ("BAg-8", "BAg-8a"), ("BAg-8",)),
            QueryEvalSample("Q-HIT-2", "silver", ("BCuP-3", "BCuP-5"), ("BCuP-5",)),
        ]
        summary = self.evaluator.evaluate(samples, k=5)
        self.assertEqual(summary.valid_query_count, 2)
        self.assertAlmostEqual(summary.macro_mrr, 0.75, places=6)
        self.assertAlmostEqual(summary.macro_recall_at_k, 1.0, places=6)
        self.assertGreater(summary.macro_ndcg_at_k, 0.8)

    def test_duplicate_predictions_do_not_inflate_recall(self) -> None:
        sample = QueryEvalSample("Q-DUP", "dup", ("BAg-8", "BAg-8", "BAg-8"), ("BAg-8", "BAg-8a"))
        detail = self.evaluator.score_single(sample, k=3)
        self.assertEqual(detail.hit_count, 1)
        self.assertAlmostEqual(detail.recall_at_k, 0.5, places=6)

    def test_empty_batch_returns_zeroed_summary(self) -> None:
        summary = self.evaluator.evaluate([], k=5)
        self.assertEqual(summary.total_queries, 0)
        self.assertEqual(summary.macro_mrr, 0.0)

    def test_sample_data_benchmark_file(self) -> None:
        raw = json.loads((ROOT / "sample_data" / "canary_eval_benchmark.json").read_text(encoding="utf-8"))
        summary = self.evaluator.evaluate(raw, k=5)
        self.assertEqual(summary.total_queries, 5)
        self.assertEqual(summary.empty_relevant_count, 1)
        self.assertEqual(summary.empty_prediction_count, 1)
        self.assertEqual(summary.all_negative_bucket_count, 1)

    def test_invalid_cutoff_k_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.evaluator.evaluate([], k=0)


if __name__ == "__main__":
    unittest.main()
