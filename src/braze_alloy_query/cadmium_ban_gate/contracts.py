"""Data contracts for priority-arbitrated cadmium ban and vacuum volatilization gate."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class GateOutcome(str, Enum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    CONDITIONAL = "CONDITIONAL"


@dataclass(frozen=True)
class BrazingContext:
    vacuum_brazing: bool = True
    rohs_required: bool = True
    aviation_spec: bool = True
    base_metal: str = "stainless_steel"
    joint_gap_mm: float | None = 0.06
    max_brazing_temp_c: float | None = None

    def context_key(self) -> str:
        gap_str = "none" if self.joint_gap_mm is None else f"{self.joint_gap_mm:.4f}"
        temp_str = "none" if self.max_brazing_temp_c is None else f"{self.max_brazing_temp_c:.2f}"
        return (
            f"vac={int(self.vacuum_brazing)}|rohs={int(self.rohs_required)}|"
            f"aero={int(self.aviation_spec)}|bm={self.base_metal.lower()}|"
            f"gap={gap_str}|temp={temp_str}"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "vacuum_brazing": self.vacuum_brazing,
            "rohs_required": self.rohs_required,
            "aviation_spec": self.aviation_spec,
            "base_metal": self.base_metal,
            "joint_gap_mm": self.joint_gap_mm,
            "max_brazing_temp_c": self.max_brazing_temp_c,
        }


@dataclass(frozen=True)
class SafetyRule:
    rule_id: str
    priority: int
    outcome: GateOutcome
    reason_code: str
    description: str
    condition: dict[str, object] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "SafetyRule":
        return cls(
            rule_id=str(raw["rule_id"]),
            priority=int(raw["priority"]),
            outcome=GateOutcome(str(raw["outcome"])),
            reason_code=str(raw["reason_code"]),
            description=str(raw.get("description", "")),
            condition=dict(raw.get("condition", {})),
        )


@dataclass(frozen=True)
class RuleConflictRecord:
    winning_rule_id: str
    overridden_rule_id: str
    winning_outcome: str
    overridden_outcome: str
    winning_priority: int
    overridden_priority: int
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "winning_rule_id": self.winning_rule_id,
            "overridden_rule_id": self.overridden_rule_id,
            "winning_outcome": self.winning_outcome,
            "overridden_outcome": self.overridden_outcome,
            "winning_priority": self.winning_priority,
            "overridden_priority": self.overridden_priority,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class GateDecision:
    alloy_id: str
    config_hash: str
    outcome: GateOutcome
    primary_rule_id: str
    reason_code: str
    block_voucher_id: str | None
    matched_rules: tuple[str, ...]
    conflicts: tuple[RuleConflictRecord, ...]
    cache_hit: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "alloy_id": self.alloy_id,
            "config_hash": self.config_hash,
            "outcome": self.outcome.value,
            "primary_rule_id": self.primary_rule_id,
            "reason_code": self.reason_code,
            "block_voucher_id": self.block_voucher_id,
            "matched_rules": list(self.matched_rules),
            "conflicts": [c.to_dict() for c in self.conflicts],
            "cache_hit": self.cache_hit,
        }
