"""Data contracts for IR ranking evaluation with explicit empty-set and all-negative safety."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class EvalStatus(str, Enum):
    OK = "OK"
    EMPTY_RELEVANT_SET = "EMPTY_RELEVANT_SET"
    EMPTY_PREDICTIONS = "EMPTY_PREDICTIONS"
    ALL_NEGATIVE_BUCKET = "ALL_NEGATIVE_BUCKET"


@dataclass(frozen=True)
class QueryEvalSample:
    query_id: str
    bucket: str
    predicted_ids: tuple[str, ...]
    relevant_ids: tuple[str, ...]

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "QueryEvalSample":
        return cls(
            query_id=str(raw["query_id"]),
            bucket=str(raw.get("bucket", "default")),
            predicted_ids=tuple(str(x) for x in raw.get("predicted_ids", [])),
            relevant_ids=tuple(str(x) for x in raw.get("relevant_ids", [])),
        )


@dataclass(frozen=True)
class QueryEvalDetail:
    query_id: str
    bucket: str
    status: EvalStatus
    mrr: float
    ndcg_at_k: float
    recall_at_k: float
    hit_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "query_id": self.query_id,
            "bucket": self.bucket,
            "status": self.status.value,
            "mrr": round(self.mrr, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "recall_at_k": round(self.recall_at_k, 6),
            "hit_count": self.hit_count,
        }


@dataclass(frozen=True)
class EvalSummary:
    k: int
    total_queries: int
    valid_query_count: int
    empty_relevant_count: int
    empty_prediction_count: int
    all_negative_bucket_count: int
    macro_mrr: float
    macro_ndcg_at_k: float
    macro_recall_at_k: float
    bucket_metrics: dict[str, dict[str, object]] = field(default_factory=dict)
    details: tuple[QueryEvalDetail, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "k": self.k,
            "total_queries": self.total_queries,
            "valid_query_count": self.valid_query_count,
            "empty_relevant_count": self.empty_relevant_count,
            "empty_prediction_count": self.empty_prediction_count,
            "all_negative_bucket_count": self.all_negative_bucket_count,
            "macro_mrr": round(self.macro_mrr, 6),
            "macro_ndcg_at_k": round(self.macro_ndcg_at_k, 6),
            "macro_recall_at_k": round(self.macro_recall_at_k, 6),
            "bucket_metrics": dict(self.bucket_metrics),
            "details": [d.to_dict() for d in self.details],
        }
