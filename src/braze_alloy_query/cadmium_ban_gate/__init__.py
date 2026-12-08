"""Public facade for cadmium_ban_gate subpackage."""

from .contracts import (
    BrazingContext,
    GateDecision,
    GateOutcome,
    RuleConflictRecord,
    SafetyRule,
)
from .service import CadmiumBanGateService

__all__ = [
    "BrazingContext",
    "CadmiumBanGateService",
    "GateDecision",
    "GateOutcome",
    "RuleConflictRecord",
    "SafetyRule",
]
