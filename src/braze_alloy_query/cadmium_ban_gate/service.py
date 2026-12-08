"""Explicit priority arbitration for RoHS/aviation cadmium ban and vacuum zinc blocks."""

from __future__ import annotations

import hashlib
from dataclasses import replace

from .contracts import (
    BrazingContext,
    GateDecision,
    GateOutcome,
    RuleConflictRecord,
    SafetyRule,
)


class CadmiumBanGateService:
    """Evaluates brazing filler compliance with order-invariant priority arbitration."""

    def __init__(
        self,
        rules: list[dict[str, object]] | list[SafetyRule],
        config_hash: str = "bootstrap",
    ) -> None:
        self._config_hash = config_hash
        self._rules: list[SafetyRule] = []
        self._cache: dict[tuple[str, str, str], GateDecision] = {}
        self._invalidation_count = 0
        self.reload_rules(rules, config_hash)

    def reload_rules(
        self,
        rules: list[dict[str, object]] | list[SafetyRule],
        config_hash: str,
    ) -> None:
        parsed = [
            r if isinstance(r, SafetyRule) else SafetyRule.from_dict(r)
            for r in rules
        ]
        self._rules = sorted(parsed, key=lambda r: (-r.priority, r.rule_id))
        self._config_hash = config_hash
        self._cache.clear()

    def invalidate_by_config(self, new_config_hash: str) -> int:
        evicted = len(self._cache)
        self._cache.clear()
        self._config_hash = new_config_hash
        self._invalidation_count += 1
        return evicted

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    @staticmethod
    def _build_feature_map(
        alloy_spec: dict[str, object],
        context: BrazingContext,
    ) -> dict[str, object]:
        comp = alloy_spec.get("composition", {})
        if not isinstance(comp, dict):
            comp = {}
        cd_pct = float(comp.get("Cd", 0.0))
        zn_pct = float(comp.get("Zn", 0.0))
        p_pct = float(comp.get("P", 0.0))
        liquidus_c = float(alloy_spec.get("liquidus_c", 0.0))
        min_gap = float(alloy_spec.get("min_gap_mm", 0.01))
        max_gap = float(alloy_spec.get("max_gap_mm", 0.25))
        vac_grade = str(alloy_spec.get("vacuum_grade", ""))

        gap_in_range = True
        if context.joint_gap_mm is not None:
            gap_in_range = min_gap <= context.joint_gap_mm <= max_gap

        vacuum_qualified = (
            cd_pct <= 0.0
            and zn_pct <= 1.0
            and vac_grade in {"vac_a_high", "vac_b_mid"}
            and not (p_pct > 0.5 and context.base_metal.lower() in {"stainless_steel", "nickel_superalloy", "titanium"})
        )
        copper_p_qualified = (
            cd_pct <= 0.0
            and zn_pct <= 1.0
            and p_pct > 0.5
            and context.base_metal.lower() == "copper"
            and not context.vacuum_brazing
        )
        return {
            "cd_pct": cd_pct,
            "zn_pct": zn_pct,
            "p_pct": p_pct,
            "liquidus_c": liquidus_c,
            "gap_in_range": gap_in_range,
            "vacuum_qualified": vacuum_qualified,
            "copper_p_qualified": copper_p_qualified,
            "rohs_required": context.rohs_required,
            "aviation_spec": context.aviation_spec,
            "vacuum_brazing": context.vacuum_brazing,
            "base_metal": context.base_metal.lower(),
        }

    @staticmethod
    def _rule_matches(rule: SafetyRule, features: dict[str, object]) -> bool:
        cond = rule.condition
        if not cond:
            return False

        requires_flag = cond.get("requires_flag")
        if requires_flag and not bool(features.get(str(requires_flag), False)):
            return False

        forbidden_metals = cond.get("forbidden_base_metals")
        if isinstance(forbidden_metals, list):
            allowed_set = {str(m).lower() for m in forbidden_metals}
            if str(features.get("base_metal", "")).lower() not in allowed_set:
                return False

        field_name = str(cond.get("field", ""))
        op = str(cond.get("op", ""))
        target = cond.get("value")
        actual = features.get(field_name)
        if actual is None:
            return False

        if op == "gt":
            return float(actual) > float(target)
        if op == "ge":
            return float(actual) >= float(target)
        if op == "lt":
            return float(actual) < float(target)
        if op == "le":
            return float(actual) <= float(target)
        if op == "eq":
            return bool(actual) == bool(target) if isinstance(target, bool) else actual == target
        return False

    @staticmethod
    def _build_voucher_id(alloy_id: str, rule_id: str, config_hash: str, context: BrazingContext) -> str:
        payload = f"{alloy_id}|{rule_id}|{config_hash}|{context.context_key()}".encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()[:12].upper()
        return f"BLK-{alloy_id}-{digest}"

    def arbitrate(
        self,
        alloy_spec: dict[str, object],
        context: BrazingContext,
        config_hash: str,
    ) -> GateDecision:
        alloy_id = str(alloy_spec.get("alloy_id", "UNKNOWN"))
        cache_key = (config_hash, alloy_id, context.context_key())

        cached = self._cache.get(cache_key)
        if cached is not None and cached.config_hash == config_hash and self._config_hash == config_hash:
            return replace(cached, cache_hit=True)

        if self._config_hash != config_hash:
            self._cache.clear()
            self._config_hash = config_hash

        features = self._build_feature_map(alloy_spec, context)
        matched = [rule for rule in self._rules if self._rule_matches(rule, features)]

        if not matched:
            decision = GateDecision(
                alloy_id=alloy_id,
                config_hash=config_hash,
                outcome=GateOutcome.CONDITIONAL,
                primary_rule_id="DEFAULT_REVIEW_REQUIRED",
                reason_code="NO_MATCHING_QUALIFICATION_RULE",
                block_voucher_id=None,
                matched_rules=(),
                conflicts=(),
                cache_hit=False,
            )
            self._cache[cache_key] = decision
            return decision

        winner = matched[0]
        conflicts: list[RuleConflictRecord] = []
        for other in matched[1:]:
            if other.outcome != winner.outcome or other.rule_id != winner.rule_id:
                conflicts.append(
                    RuleConflictRecord(
                        winning_rule_id=winner.rule_id,
                        overridden_rule_id=other.rule_id,
                        winning_outcome=winner.outcome.value,
                        overridden_outcome=other.outcome.value,
                        winning_priority=winner.priority,
                        overridden_priority=other.priority,
                        reason=(
                            f"{winner.rule_id} (p={winner.priority}) overrides "
                            f"{other.rule_id} (p={other.priority})"
                        ),
                    )
                )

        voucher_id: str | None = None
        if winner.outcome == GateOutcome.BLOCK:
            voucher_id = self._build_voucher_id(alloy_id, winner.rule_id, config_hash, context)

        decision = GateDecision(
            alloy_id=alloy_id,
            config_hash=config_hash,
            outcome=winner.outcome,
            primary_rule_id=winner.rule_id,
            reason_code=winner.reason_code,
            block_voucher_id=voucher_id,
            matched_rules=tuple(r.rule_id for r in matched),
            conflicts=tuple(conflicts),
            cache_hit=False,
        )
        self._cache[cache_key] = decision
        return decision
