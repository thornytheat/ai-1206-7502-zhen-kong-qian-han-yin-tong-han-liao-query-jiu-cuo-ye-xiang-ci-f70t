"""Data contracts for numerically stable softmax, temperature scaling, and OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CandidateLogits:
    labels: tuple[str, ...]
    logits: tuple[float, ...]

    def validate(self) -> None:
        if not self.labels:
            raise ValueError("CandidateLogits must contain at least one label")
        if len(self.labels) != len(self.logits):
            raise ValueError("labels and logits must have equal length")


@dataclass(frozen=True)
class OodAssessment:
    free_energy: float
    energy_threshold: float
    is_ood: bool
    reject_reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "free_energy": round(self.free_energy, 6),
            "energy_threshold": round(self.energy_threshold, 6),
            "is_ood": self.is_ood,
            "reject_reason": self.reject_reason,
        }


@dataclass(frozen=True)
class CalibratedPrediction:
    temperature: float
    log_sum_exp: float
    probabilities: dict[str, float]
    top_label: str | None
    top_probability: float
    ood: OodAssessment

    def to_dict(self) -> dict[str, object]:
        return {
            "temperature": round(self.temperature, 6),
            "log_sum_exp": round(self.log_sum_exp, 6),
            "probabilities": {k: round(v, 6) for k, v in self.probabilities.items()},
            "top_label": self.top_label,
            "top_probability": round(self.top_probability, 6),
            "ood": self.ood.to_dict(),
        }


@dataclass(frozen=True)
class CalibrationMetrics:
    temperature: float
    ece_before: float
    ece_after: float
    nll_before: float
    nll_after: float
    sample_count: int
    bin_details: tuple[dict[str, float], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "temperature": round(self.temperature, 6),
            "ece_before": round(self.ece_before, 6),
            "ece_after": round(self.ece_after, 6),
            "nll_before": round(self.nll_before, 6),
            "nll_after": round(self.nll_after, 6),
            "sample_count": self.sample_count,
        }
