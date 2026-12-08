"""Solidus/liquidus temperature converter, alloy composition parser, and clearance band normalizer."""

from __future__ import annotations

import math
import re
from decimal import Decimal

from .contracts import (
    AlloyComposition,
    ClearanceBand,
    ClearanceClass,
    NormalizedAlloySpec,
    ThermalWindow,
    quantize_decimal,
)

SUPPORTED_ELEMENTS = ("Ag", "Cu", "Zn", "P", "Sn", "Cd", "Li", "Ti", "Ni")
ELEMENT_CANON = {el.lower(): el for el in SUPPORTED_ELEMENTS}

FORMULA_ELEM_NUM_RE = re.compile(r"(?<![A-Za-z])(Ag|Cu|Zn|P|Sn|Cd|Li|Ti|Ni)\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)\s*%?", re.I)
NUM_ELEM_RE = re.compile(r"(?<![A-Za-z0-9.])([0-9]+(?:\.[0-9]+)?)\s*%?\s*(Ag|Cu|Zn|P|Sn|Cd|Li|Ti|Ni)(?![A-Za-z])", re.I)
BALANCE_RE = re.compile(r"\b(Ag|Cu|Zn|P|Sn|Cd|Li|Ti|Ni)\s*(?:bal|余量|余)\b", re.I)
ZH_SILVER_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*%?\s*银|银铜磷\s*([0-9]+(?:\.[0-9]+)?)|银铜(?:共晶)?\s*([0-9]+(?:\.[0-9]+)?)")

TEMP_RANGE_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)\s*(?:[-~–]|to|至)\s*([0-9]+(?:\.[0-9]+)?)\s*(?:°\s*([CFK])|([CFK]))\b",
    re.I,
)
SINGLE_TEMP_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)\s*(?:°\s*([CFK])|([CFK]))(?:\b|$)",
    re.I,
)
GAP_RE = re.compile(
    r"(?:间隙|gap|clearance)?\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)\s*(mm|um|μm|mil|inch|in)\b",
    re.I,
)

CLEARANCE_HALF_OPEN_BANDS: tuple[tuple[float, float, ClearanceClass, str], ...] = (
    (0.0, 0.01, ClearanceClass.SUB_CAPILLARY, "[0.00, 0.01)"),
    (0.01, 0.05, ClearanceClass.TIGHT_CAPILLARY, "[0.01, 0.05)"),
    (0.05, 0.13, ClearanceClass.STANDARD_VACUUM, "[0.05, 0.13)"),
    (0.13, 0.25, ClearanceClass.WIDE_BRIDGE, "[0.13, 0.25)"),
    (0.25, float("inf"), ClearanceClass.EXCESSIVE_GAP, "[0.25, +inf)"),
)


def _to_celsius(value: Decimal, unit: str) -> Decimal:
    upper = unit.upper()
    if upper == "C":
        return quantize_decimal(value)
    if upper == "F":
        return quantize_decimal((value - Decimal("32")) * Decimal("5") / Decimal("9"))
    if upper == "K":
        return quantize_decimal(value - Decimal("273.15"))
    raise ValueError(f"Unsupported temperature unit: {unit}")


class LiquidusCompNormService:
    """Normalizes alloy compositions, solidus/liquidus temperatures, and joint clearance bands."""

    def __init__(self, catalog_alloys: list[dict[str, object]] | None = None) -> None:
        self._catalog_alloys = list(catalog_alloys or [])

    def update_catalog(self, catalog_alloys: list[dict[str, object]]) -> None:
        self._catalog_alloys = list(catalog_alloys)

    def parse_composition(self, text: str) -> AlloyComposition:
        found: dict[str, float] = {}
        warnings: list[str] = []

        for elem, num_str in FORMULA_ELEM_NUM_RE.findall(text):
            canon = ELEMENT_CANON.get(elem.lower())
            if canon:
                found[canon] = float(num_str)

        for num_str, elem in NUM_ELEM_RE.findall(text):
            canon = ELEMENT_CANON.get(elem.lower())
            if canon and canon not in found:
                found[canon] = float(num_str)

        if not found:
            zh_match = ZH_SILVER_RE.search(text)
            if zh_match:
                val = next((g for g in zh_match.groups() if g is not None), None)
                if val is not None:
                    found["Ag"] = float(val)
                    if "磷" in zh_match.group(0):
                        found["P"] = 5.0
                        found["Cu"] = round(max(0.0, 95.0 - found["Ag"]), 3)
                    elif "共晶" in zh_match.group(0) or abs(found["Ag"] - 72.0) < 0.5:
                        found["Cu"] = round(max(0.0, 100.0 - found["Ag"]), 3)

        bal_match = BALANCE_RE.search(text)
        inferred_balance: str | None = None
        if bal_match:
            bal_canon = ELEMENT_CANON.get(bal_match.group(1).lower())
            if bal_canon:
                partial_sum = sum(v for k, v in found.items() if k != bal_canon)
                remainder = round(100.0 - partial_sum, 3)
                if remainder >= 0.0:
                    found[bal_canon] = remainder
                    inferred_balance = bal_canon
                else:
                    warnings.append("COMPOSITION_SUM_EXCEEDS_100")

        total = round(sum(found.values()), 3)
        if total > 100.05:
            warnings.append("COMPOSITION_SUM_EXCEEDS_100")
        is_complete = 99.0 <= total <= 100.05

        return AlloyComposition(
            elements={k: round(found[k], 3) for k in SUPPORTED_ELEMENTS if k in found},
            total_pct=total,
            is_complete=is_complete,
            inferred_balance_element=inferred_balance,
            parse_warnings=tuple(warnings),
        )

    def parse_thermal_window(self, text: str) -> ThermalWindow:
        range_match = TEMP_RANGE_RE.search(text)
        if range_match:
            lo_raw = Decimal(range_match.group(1))
            hi_raw = Decimal(range_match.group(2))
            unit = (range_match.group(3) or range_match.group(4) or "C").upper()
            solidus_c = _to_celsius(lo_raw, unit)
            liquidus_c = _to_celsius(hi_raw, unit)
            if solidus_c > liquidus_c:
                return ThermalWindow(
                    solidus_c=solidus_c,
                    liquidus_c=liquidus_c,
                    source_unit=unit,
                    is_eutectic=False,
                    freezing_range_c=None,
                    parse_error="SOLIDUS_EXCEEDS_LIQUIDUS",
                )
            diff = quantize_decimal(liquidus_c - solidus_c)
            return ThermalWindow(
                solidus_c=solidus_c,
                liquidus_c=liquidus_c,
                source_unit=unit,
                is_eutectic=(diff == Decimal("0.00")),
                freezing_range_c=diff,
            )

        single_match = SINGLE_TEMP_RE.search(text)
        if single_match:
            val_raw = Decimal(single_match.group(1))
            unit = (single_match.group(2) or single_match.group(3) or "C").upper()
            temp_c = _to_celsius(val_raw, unit)
            return ThermalWindow(
                solidus_c=temp_c,
                liquidus_c=temp_c,
                source_unit=unit,
                is_eutectic=True,
                freezing_range_c=Decimal("0.00"),
            )

        return ThermalWindow(solidus_c=None, liquidus_c=None, source_unit="C")

    def normalize_clearance(self, text: str, explicit_gap_mm: float | None = None) -> ClearanceBand:
        gap_mm = explicit_gap_mm
        raw_unit = "mm"
        if gap_mm is None:
            gap_match = GAP_RE.search(text)
            if gap_match:
                val = float(gap_match.group(1))
                raw_unit = gap_match.group(2).lower()
                if raw_unit in {"um", "μm"}:
                    gap_mm = round(val / 1000.0, 5)
                elif raw_unit == "mil":
                    gap_mm = round(val * 0.0254, 5)
                elif raw_unit in {"inch", "in"}:
                    gap_mm = round(val * 25.4, 5)
                else:
                    gap_mm = round(val, 5)

        if gap_mm is None:
            return ClearanceBand(
                gap_mm=None,
                clearance_class=ClearanceClass.UNSPECIFIED,
                interval_label="unspecified",
                raw_unit=raw_unit,
            )

        if gap_mm < 0.0:
            return ClearanceBand(
                gap_mm=gap_mm,
                clearance_class=ClearanceClass.SUB_CAPILLARY,
                interval_label="invalid_negative",
                raw_unit=raw_unit,
            )

        for lo, hi, cls, label in CLEARANCE_HALF_OPEN_BANDS:
            if lo <= gap_mm < hi:
                return ClearanceBand(
                    gap_mm=round(gap_mm, 5),
                    clearance_class=cls,
                    interval_label=label,
                    raw_unit=raw_unit,
                )

        return ClearanceBand(
            gap_mm=round(gap_mm, 5),
            clearance_class=ClearanceClass.EXCESSIVE_GAP,
            interval_label="[0.25, +inf)",
            raw_unit=raw_unit,
        )

    def score_catalog_match(
        self,
        composition: AlloyComposition,
        thermal: ThermalWindow,
    ) -> dict[str, float]:
        if not self._catalog_alloys:
            return {}
        if not composition.elements and thermal.liquidus_c is None:
            return {}

        scores: dict[str, float] = {}
        for alloy in self._catalog_alloys:
            alloy_id = str(alloy["alloy_id"])
            cat_comp = alloy.get("composition", {})
            score = 0.0
            if composition.elements and isinstance(cat_comp, dict):
                dist = 0.0
                for el in composition.elements:
                    dist += abs(composition.get_pct(el) - float(cat_comp.get(el, 0.0)))
                if composition.is_complete:
                    for el, val in cat_comp.items():
                        if el not in composition.elements:
                            dist += float(val)
                comp_sim = math.exp(-dist / 18.0)
                score += 2.6 * comp_sim

            if thermal.liquidus_c is not None:
                cat_liq = float(alloy.get("liquidus_c", 0.0))
                delta = abs(float(thermal.liquidus_c) - cat_liq)
                therm_sim = math.exp(-delta / 45.0)
                score += 1.4 * therm_sim

            if score > 0.05:
                scores[alloy_id] = round(score, 6)
        return scores

    def normalize_query(
        self,
        normalized_query: str,
        explicit_gap_mm: float | None = None,
    ) -> NormalizedAlloySpec:
        composition = self.parse_composition(normalized_query)
        thermal = self.parse_thermal_window(normalized_query)
        clearance = self.normalize_clearance(normalized_query, explicit_gap_mm=explicit_gap_mm)
        matched_scores = self.score_catalog_match(composition, thermal)

        diagnostics: list[str] = list(composition.parse_warnings)
        if thermal.parse_error:
            diagnostics.append(thermal.parse_error)
        if not diagnostics:
            diagnostics.append("NORMALIZED_OK")

        return NormalizedAlloySpec(
            normalized_query=normalized_query,
            composition=composition,
            thermal=thermal,
            clearance=clearance,
            matched_catalog_scores=matched_scores,
            diagnostic_codes=tuple(diagnostics),
        )
