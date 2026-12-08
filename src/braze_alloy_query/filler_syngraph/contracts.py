"""Data contracts for Tarjan SCC-folded brazing alloy synonym graph and beam rewrite."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SynEdge:
    src: str
    dst: str
    weight: float

    def validate(self) -> None:
        if not self.src or not self.dst:
            raise ValueError("Edge endpoints must be non-empty")
        if self.weight <= 0.0 or self.weight > 1.0:
            raise ValueError(f"Edge weight must be in (0, 1], got {self.weight}")


@dataclass(frozen=True)
class FoldedComponent:
    scc_id: str
    representative: str
    members: tuple[str, ...]
    had_cycle: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "scc_id": self.scc_id,
            "representative": self.representative,
            "members": list(self.members),
            "had_cycle": self.had_cycle,
        }


@dataclass(frozen=True)
class RewriteCandidate:
    target_term: str
    canonical_alloy: str
    raw_log_prob: float
    normalized_score: float
    hop_count: int
    path: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "target_term": self.target_term,
            "canonical_alloy": self.canonical_alloy,
            "raw_log_prob": round(self.raw_log_prob, 6),
            "normalized_score": round(self.normalized_score, 6),
            "hop_count": self.hop_count,
            "path": list(self.path),
        }


@dataclass(frozen=True)
class GraphExpansionResult:
    config_hash: str
    seed_terms: tuple[str, ...]
    folded_cycles: tuple[FoldedComponent, ...]
    candidates: tuple[RewriteCandidate, ...]
    equivalent_terms: tuple[str, ...]
    cache_hit: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "config_hash": self.config_hash,
            "seed_terms": list(self.seed_terms),
            "folded_cycles": [c.to_dict() for c in self.folded_cycles],
            "candidates": [c.to_dict() for c in self.candidates],
            "equivalent_terms": list(self.equivalent_terms),
            "cache_hit": self.cache_hit,
        }


@dataclass
class GraphCacheEntry:
    config_hash: str
    result: GraphExpansionResult
    hits: int = 0
