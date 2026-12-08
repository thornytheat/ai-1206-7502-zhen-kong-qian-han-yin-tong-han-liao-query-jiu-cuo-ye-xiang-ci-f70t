"""Shifted LogSumExp/Softmax, Decimal parity check, temperature scaling, and Helmholtz OOD gate."""

from __future__ import annotations

import math
from decimal import Decimal, getcontext

from .contracts import (
    CalibratedPrediction,
    CalibrationMetrics,
    CandidateLogits,
    OodAssessment,
)


class AlloyScoreCalService:
    """Calibrates alloy candidate logits and rejects out-of-distribution queries."""

    def __init__(
        self,
        temperature: float = 1.45,
        energy_threshold: float = -1.85,
    ) -> None:
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        self._temperature = float(temperature)
        self._energy_threshold = float(energy_threshold)

    @property
    def temperature(self) -> float:
        return self._temperature

    @property
    def energy_threshold(self) -> float:
        return self._energy_threshold

    @staticmethod
    def shifted_logsumexp(logits: list[float] | tuple[float, ...]) -> float:
        if not logits:
            raise ValueError("logits must not be empty")
        if not all(math.isfinite(x) for x in logits):
            raise ValueError("logits must be finite")
        max_val = max(logits)
        exp_sum = sum(math.exp(x - max_val) for x in logits)
        return max_val + math.log(exp_sum)

    @staticmethod
    def shifted_softmax(logits: list[float] | tuple[float, ...], temperature: float = 1.0) -> list[float]:
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        scaled = [x / temperature for x in logits]
        lse = AlloyScoreCalService.shifted_logsumexp(scaled)
        probs = [math.exp(x - lse) for x in scaled]
        total = sum(probs)
        return [p / total for p in probs]

    @staticmethod
    def decimal_reference_softmax(
        logits: list[float] | tuple[float, ...],
        temperature: float = 1.0,
        precision: int = 60,
    ) -> tuple[float, list[float]]:
        """High-precision Decimal reference for verifying numerical stability on extreme logits."""
        if not logits:
            raise ValueError("logits must not be empty")
        old_prec = getcontext().prec
        try:
            getcontext().prec = precision
            t_dec = Decimal(str(temperature))
            scaled = [Decimal(str(x)) / t_dec for x in logits]
            m_dec = max(scaled)
            exps = [(x - m_dec).exp() for x in scaled]
            sum_exp = sum(exps)
            lse_dec = m_dec + sum_exp.ln()
            probs = [float(e / sum_exp) for e in exps]
            return float(lse_dec), probs
        finally:
            getcontext().prec = old_prec

    @staticmethod
    def helmholtz_free_energy(
        logits: list[float] | tuple[float, ...],
        temperature: float = 1.0,
    ) -> float:
        scaled = [x / temperature for x in logits]
        lse = AlloyScoreCalService.shifted_logsumexp(scaled)
        return -temperature * lse

    @staticmethod
    def compute_ece(
        probs_list: list[list[float]],
        target_indices: list[int],
        num_bins: int = 10,
    ) -> float:
        if not probs_list:
            return 0.0
        n = len(probs_list)
        ece = 0.0
        for b in range(num_bins):
            lo = b / num_bins
            hi = (b + 1) / num_bins
            in_bin: list[tuple[float, int]] = []
            for probs, target in zip(probs_list, target_indices):
                pred_idx = max(range(len(probs)), key=lambda i: probs[i])
                conf = probs[pred_idx]
                if (lo < conf <= hi) or (b == 0 and conf == 0.0):
                    in_bin.append((conf, 1 if pred_idx == target else 0))
            if in_bin:
                avg_conf = sum(c for c, _ in in_bin) / len(in_bin)
                avg_acc = sum(a for _, a in in_bin) / len(in_bin)
                ece += (len(in_bin) / n) * abs(avg_acc - avg_conf)
        return ece

    @staticmethod
    def compute_nll(
        logits_list: list[list[float]],
        target_indices: list[int],
        temperature: float,
    ) -> float:
        if not logits_list:
            return 0.0
        total_nll = 0.0
        for logits, target in zip(logits_list, target_indices):
            scaled = [x / temperature for x in logits]
            lse = AlloyScoreCalService.shifted_logsumexp(scaled)
            total_nll += lse - scaled[target]
        return total_nll / len(logits_list)

    def fit_temperature(
        self,
        logits_list: list[list[float]],
        target_indices: list[int],
        t_min: float = 0.25,
        t_max: float = 6.0,
        num_bins: int = 10,
    ) -> CalibrationMetrics:
        if not logits_list or len(logits_list) != len(target_indices):
            raise ValueError("logits_list and target_indices must be non-empty and aligned")

        probs_before = [self.shifted_softmax(lg, temperature=1.0) for lg in logits_list]
        ece_before = self.compute_ece(probs_before, target_indices, num_bins=num_bins)
        nll_before = self.compute_nll(logits_list, target_indices, temperature=1.0)

        best_t = 1.0
        best_nll = nll_before
        steps = 40
        for i in range(steps + 1):
            cand_t = t_min + (t_max - t_min) * (i / steps)
            nll = self.compute_nll(logits_list, target_indices, temperature=cand_t)
            if nll < best_nll:
                best_nll = nll
                best_t = cand_t

        # Golden-section local refinement around grid optimum
        span = (t_max - t_min) / steps
        left = max(t_min, best_t - span)
        right = min(t_max, best_t + span)
        phi = (math.sqrt(5.0) - 1.0) / 2.0
        c = right - phi * (right - left)
        d = left + phi * (right - left)
        fc = self.compute_nll(logits_list, target_indices, temperature=c)
        fd = self.compute_nll(logits_list, target_indices, temperature=d)
        for _ in range(25):
            if fc < fd:
                right = d
                d = c
                fd = fc
                c = right - phi * (right - left)
                fc = self.compute_nll(logits_list, target_indices, temperature=c)
            else:
                left = c
                c = d
                fc = fd
                d = left + phi * (right - left)
                fd = self.compute_nll(logits_list, target_indices, temperature=d)

        opt_t = (left + right) / 2.0
        self._temperature = opt_t
        probs_after = [self.shifted_softmax(lg, temperature=opt_t) for lg in logits_list]
        ece_after = self.compute_ece(probs_after, target_indices, num_bins=num_bins)
        nll_after = self.compute_nll(logits_list, target_indices, temperature=opt_t)

        return CalibrationMetrics(
            temperature=opt_t,
            ece_before=ece_before,
            ece_after=ece_after,
            nll_before=nll_before,
            nll_after=nll_after,
            sample_count=len(logits_list),
        )

    def score_candidates(
        self,
        candidates: CandidateLogits,
        temperature: float | None = None,
        energy_threshold: float | None = None,
    ) -> CalibratedPrediction:
        candidates.validate()
        t_val = self._temperature if temperature is None else float(temperature)
        thresh = self._energy_threshold if energy_threshold is None else float(energy_threshold)

        scaled = [x / t_val for x in candidates.logits]
        lse = self.shifted_logsumexp(scaled)
        probs = self.shifted_softmax(candidates.logits, temperature=t_val)
        free_energy = -t_val * lse
        is_ood = free_energy > thresh

        prob_map = dict(zip(candidates.labels, probs))
        best_label = max(prob_map, key=lambda k: prob_map[k])
        best_prob = prob_map[best_label]

        ood = OodAssessment(
            free_energy=free_energy,
            energy_threshold=thresh,
            is_ood=is_ood,
            reject_reason="OOD_FREE_ENERGY_EXCEEDED" if is_ood else None,
        )
        return CalibratedPrediction(
            temperature=t_val,
            log_sum_exp=lse,
            probabilities=prob_map,
            top_label=None if is_ood else best_label,
            top_probability=best_prob,
            ood=ood,
        )
