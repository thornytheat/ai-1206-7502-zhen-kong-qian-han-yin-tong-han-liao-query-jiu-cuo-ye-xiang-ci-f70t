"""Offline IR evaluation service computing MRR, NDCG@k, and Recall@k safely."""

from __future__ import annotations

import math
from collections import defaultdict

from .contracts import (
    EvalStatus,
    EvalSummary,
    QueryEvalDetail,
    QueryEvalSample,
)


class BrazeBenchEvalService:
    """Evaluates alloy rewrite rankings without 0/0 crashes or empty-set inflation."""

    @staticmethod
    def _dedup_predictions(predicted_ids: tuple[str, ...], k: int) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in predicted_ids:
            if item not in seen:
                seen.add(item)
                out.append(item)
                if len(out) >= k:
                    break
        return out

    def score_single(self, sample: QueryEvalSample, k: int) -> QueryEvalDetail:
        if k <= 0:
            raise ValueError(f"Cutoff k must be positive, got {k}")

        rel_set = set(sample.relevant_ids)
        if not rel_set:
            return QueryEvalDetail(
                query_id=sample.query_id,
                bucket=sample.bucket,
                status=EvalStatus.EMPTY_RELEVANT_SET,
                mrr=0.0,
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                hit_count=0,
            )

        if not sample.predicted_ids:
            return QueryEvalDetail(
                query_id=sample.query_id,
                bucket=sample.bucket,
                status=EvalStatus.EMPTY_PREDICTIONS,
                mrr=0.0,
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                hit_count=0,
            )

        top_k = self._dedup_predictions(sample.predicted_ids, k)
        first_rank = 0
        dcg = 0.0
        hits = 0
        for idx, pred in enumerate(top_k, start=1):
            if pred in rel_set:
                hits += 1
                if first_rank == 0:
                    first_rank = idx
                dcg += 1.0 / math.log2(idx + 1.0)

        if hits == 0:
            return QueryEvalDetail(
                query_id=sample.query_id,
                bucket=sample.bucket,
                status=EvalStatus.ALL_NEGATIVE_BUCKET,
                mrr=0.0,
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                hit_count=0,
            )

        ideal_hits = min(len(rel_set), k)
        idcg = sum(1.0 / math.log2(idx + 1.0) for idx in range(1, ideal_hits + 1))
        mrr = 1.0 / first_rank
        ndcg = dcg / idcg if idcg > 0.0 else 0.0
        recall = hits / len(rel_set)

        return QueryEvalDetail(
            query_id=sample.query_id,
            bucket=sample.bucket,
            status=EvalStatus.OK,
            mrr=mrr,
            ndcg_at_k=ndcg,
            recall_at_k=recall,
            hit_count=hits,
        )

    def evaluate(
        self,
        samples: list[QueryEvalSample] | list[dict[str, object]],
        k: int = 5,
    ) -> EvalSummary:
        if k <= 0:
            raise ValueError(f"Cutoff k must be positive, got {k}")

        parsed = [
            s if isinstance(s, QueryEvalSample) else QueryEvalSample.from_dict(s)
            for s in samples
        ]
        if not parsed:
            return EvalSummary(
                k=k,
                total_queries=0,
                valid_query_count=0,
                empty_relevant_count=0,
                empty_prediction_count=0,
                all_negative_bucket_count=0,
                macro_mrr=0.0,
                macro_ndcg_at_k=0.0,
                macro_recall_at_k=0.0,
                bucket_metrics={},
                details=(),
            )

        details: list[QueryEvalDetail] = []
        valid_details: list[QueryEvalDetail] = []
        empty_rel = 0
        empty_pred = 0
        all_neg = 0
        by_bucket: dict[str, list[QueryEvalDetail]] = defaultdict(list)

        for sample in parsed:
            detail = self.score_single(sample, k=k)
            details.append(detail)
            by_bucket[detail.bucket].append(detail)
            if detail.status == EvalStatus.EMPTY_RELEVANT_SET:
                empty_rel += 1
            else:
                valid_details.append(detail)
                if detail.status == EvalStatus.EMPTY_PREDICTIONS:
                    empty_pred += 1
                elif detail.status == EvalStatus.ALL_NEGATIVE_BUCKET:
                    all_neg += 1

        if valid_details:
            macro_mrr = sum(d.mrr for d in valid_details) / len(valid_details)
            macro_ndcg = sum(d.ndcg_at_k for d in valid_details) / len(valid_details)
            macro_recall = sum(d.recall_at_k for d in valid_details) / len(valid_details)
        else:
            macro_mrr = 0.0
            macro_ndcg = 0.0
            macro_recall = 0.0

        bucket_summary: dict[str, dict[str, object]] = {}
        for bucket_name, items in sorted(by_bucket.items()):
            valid_items = [d for d in items if d.status != EvalStatus.EMPTY_RELEVANT_SET]
            has_any_hit = any(d.hit_count > 0 for d in items)
            bucket_status = (
                EvalStatus.EMPTY_RELEVANT_SET.value
                if not valid_items
                else (EvalStatus.ALL_NEGATIVE_BUCKET.value if not has_any_hit else EvalStatus.OK.value)
            )
            bucket_summary[bucket_name] = {
                "count": len(items),
                "valid_count": len(valid_items),
                "status": bucket_status,
                "mrr": round(sum(d.mrr for d in valid_items) / len(valid_items), 6) if valid_items else 0.0,
                "ndcg_at_k": round(sum(d.ndcg_at_k for d in valid_items) / len(valid_items), 6) if valid_items else 0.0,
                "recall_at_k": round(sum(d.recall_at_k for d in valid_items) / len(valid_items), 6) if valid_items else 0.0,
            }

        return EvalSummary(
            k=k,
            total_queries=len(parsed),
            valid_query_count=len(valid_details),
            empty_relevant_count=empty_rel,
            empty_prediction_count=empty_pred,
            all_negative_bucket_count=all_neg,
            macro_mrr=macro_mrr,
            macro_ndcg_at_k=macro_ndcg,
            macro_recall_at_k=macro_recall,
            bucket_metrics=bucket_summary,
            details=tuple(details),
        )
