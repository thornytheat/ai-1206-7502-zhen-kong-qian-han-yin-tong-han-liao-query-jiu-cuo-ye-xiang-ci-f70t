"""Data contracts for brazing alloy composition, solidus/liquidus temperature, and clearance bands."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum


def quantize_decimal(value: Decimal | float | int | str, places: str = "0.01") -> Decimal:
    return Decimal(str(value)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


class ClearanceClass(str, Enum):
    TIGHT_CAPILLARY = "tight_capillary"
    STANDARD_VACUUM = "standard_vacuum"
    WIDE_BRIDGE = "wide_bridge"
    EXCESSIVE_GAP = "excessive_gap"
    SUB_CAPILLARY = "sub_capillary"
    UNSPECIFIED = "unspecified"


@dataclass(frozen=True)
class AlloyComposition:
    elements: dict[str, float] = field(default_factory=dict)
    total_pct: float = 0.0
    is_complete: bool = False
    inferred_balance_element: str | None = None
    parse_warnings: tuple[str, ...] = field(default_factory=tuple)

    def get_pct(self, symbol: str) -> float:
        return float(self.elements.get(symbol, 0.0))

    def to_dict(self) -> dict[str, object]:
        return {
            "elements": dict(self.elements),
            "total_pct": round(self.total_pct, 3),
            "is_complete": self.is_complete,
            "inferred_balance_element": self.inferred_balance_element,
            "parse_warnings": list(self.parse_warnings),
        }


@dataclass(frozen=True)
class ThermalWindow:
    solidus_c: Decimal | None
    liquidus_c: Decimal | None
    source_unit: str = "C"
    is_eutectic: bool = False
    freezing_range_c: Decimal | None = None
    parse_error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "solidus_c": float(self.solidus_c) if self.solidus_c is not None else None,
            "liquidus_c": float(self.liquidus_c) if self.liquidus_c is not None else None,
            "source_unit": self.source_unit,
            "is_eutectic": self.is_eutectic,
            "freezing_range_c": float(self.freezing_range_c) if self.freezing_range_c is not None else None,
            "parse_error": self.parse_error,
        }


@dataclass(frozen=True)
class ClearanceBand:
    gap_mm: float | None
    clearance_class: ClearanceClass
    interval_label: str
    raw_unit: str = "mm"

    def to_dict(self) -> dict[str, object]:
        return {
            "gap_mm": self.gap_mm,
            "clearance_class": self.clearance_class.value,
            "interval_label": self.interval_label,
            "raw_unit": self.raw_unit,
        }


@dataclass(frozen=True)
class NormalizedAlloySpec:
    normalized_query: str
    composition: AlloyComposition
    thermal: ThermalWindow
    clearance: ClearanceBand
    matched_catalog_scores: dict[str, float]
    diagnostic_codes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "normalized_query": self.normalized_query,
            "composition": self.composition.to_dict(),
            "thermal": self.thermal.to_dict(),
            "clearance": self.clearance.to_dict(),
            "matched_catalog_scores": dict(self.matched_catalog_scores),
            "diagnostic_codes": list(self.diagnostic_codes),
        }
