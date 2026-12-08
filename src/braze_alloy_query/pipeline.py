"""End-to-end orchestration pipeline connecting the eight vacuum brazing subpackages."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from braze_alloy_query.alloy_score_cal import AlloyScoreCalService, CandidateLogits
from braze_alloy_query.alloy_sqlite_db import AlloyLedgerStorage
from braze_alloy_query.braze_bench_eval import BrazeBenchEvalService
from braze_alloy_query.braze_edition_hub import BrazeEditionHubService
from braze_alloy_query.braze_term_scanner import BrazeTermScannerService
from braze_alloy_query.cadmium_ban_gate import BrazingContext, CadmiumBanGateService, GateOutcome
from braze_alloy_query.filler_audit_journal import FillerAuditJournalService
from braze_alloy_query.filler_syngraph import FillerSynGraphService
from braze_alloy_query.liquidus_comp_norm import LiquidusCompNormService

DEFAULT_ROOT = Path(__file__).resolve().parents[2]


def _load_json_file(path: Path) -> dict[str, object]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


class BrazeQueryPipeline:
    """Coordinates query scanning, composition norm, graph rewrite, calibration, compliance gate, and audit."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        catalog_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        export_dir: str | Path | None = None,
        canary_salt: str | None = None,
    ) -> None:
        cat_file = Path(catalog_path or os.environ.get("BRAZE_CATALOG_PATH", DEFAULT_ROOT / "configs" / "alloy_catalog.json"))
        pol_file = Path(policy_path or os.environ.get("BRAZE_POLICY_PATH", DEFAULT_ROOT / "configs" / "braze_policy.json"))
        self._catalog_data = _load_json_file(cat_file)
        self._policy_data = _load_json_file(pol_file)

        resolved_db = db_path or os.environ.get("BRAZE_DB_PATH", ":memory:")
        self._export_dir = Path(export_dir or os.environ.get("BRAZE_EXPORT_DIR", "/tmp/braze_alloy_query/exports"))
        salt = canary_salt or os.environ.get("BRAZE_CANARY_SALT", "aero-vac-braze-2026")

        self.storage = AlloyLedgerStorage(resolved_db)
        self.edition_hub = BrazeEditionHubService(
            storage=self.storage,
            initial_lexicon=self._catalog_data,
            initial_policy=self._policy_data,
            canary_salt=salt,
        )

        init_status = self.edition_hub.get_status()
        init_hash = str(init_status["active_config_hash"])

        alloys = list(self._catalog_data.get("alloys", []))
        edges = list(self._catalog_data.get("synonym_edges", []))
        rules = list(self._policy_data.get("rules", []))

        self.scanner = BrazeTermScannerService()
        self.normalizer = LiquidusCompNormService(alloys)
        self.syngraph = FillerSynGraphService(alloys, edges, config_hash=init_hash)
        self.ban_gate = CadmiumBanGateService(rules, config_hash=init_hash)
        self.calibrator = AlloyScoreCalService(
            temperature=float(self._catalog_data.get("temperature", 1.45)),
            energy_threshold=float(self._catalog_data.get("ood_energy_threshold", -2.8)),
        )
        self.audit_journal = FillerAuditJournalService(self.storage, config_hash=init_hash)
        self.bench_eval = BrazeBenchEvalService()

        self._active_lexicon_hash = init_hash
        self.edition_hub.register_invalidation_listener("filler_syngraph", self.syngraph.invalidate_by_config)
        self.edition_hub.register_invalidation_listener("cadmium_ban_gate", self.ban_gate.invalidate_by_config)
        self.edition_hub.register_invalidation_listener("filler_audit_journal", self.audit_journal.invalidate_by_config)

    def _sync_for_route(self, lexicon_data: dict[str, object], policy_data: dict[str, object], config_hash: str) -> None:
        if config_hash != self._active_lexicon_hash:
            alloys = list(lexicon_data.get("alloys", []))
            edges = list(lexicon_data.get("synonym_edges", []))
            rules = list(policy_data.get("rules", []))
            self.normalizer.update_catalog(alloys)
            self.syngraph.rebuild_graph(alloys, edges, config_hash=config_hash)
            self.ban_gate.reload_rules(rules, config_hash=config_hash)
            self._active_lexicon_hash = config_hash

    def process_query(
        self,
        raw_query: str,
        operator_id: str = "OP-AERO-100",
        context: BrazingContext | None = None,
        export_path: str | Path | None = None,
    ) -> dict[str, object]:
        ctx = context or BrazingContext()
        route = self.edition_hub.route_request(operator_id)
        self._sync_for_route(route.lexicon_data, route.policy_data, route.config_hash)

        scan_res = self.scanner.scan(raw_query)
        norm_spec = self.normalizer.normalize_query(
            scan_res.normalized_text,
            explicit_gap_mm=ctx.joint_gap_mm,
        )

        seed_terms = scan_res.query_terms()
        if scan_res.normalized_text and scan_res.normalized_text not in seed_terms:
            seed_terms = list(seed_terms) + [scan_res.normalized_text]
        expansion = self.syngraph.expand(seed_terms, config_hash=route.config_hash, beam_width=5, max_hops=3)

        alloys = list(route.lexicon_data.get("alloys", []))
        alloy_by_id = {str(a["alloy_id"]): a for a in alloys}

        graph_bonus: dict[str, float] = {}
        for cand in expansion.candidates:
            aid = cand.canonical_alloy
            if aid in alloy_by_id:
                cand_score = 4.2 + cand.normalized_score
                if aid not in graph_bonus or cand_score > graph_bonus[aid]:
                    graph_bonus[aid] = cand_score

        labels: list[str] = []
        logits: list[float] = []
        for alloy in alloys:
            aid = str(alloy["alloy_id"])
            prior = float(alloy.get("prior_logit", 1.0))
            g_score = graph_bonus.get(aid, 0.0)
            c_score = norm_spec.matched_catalog_scores.get(aid, 0.0)
            if g_score > 0.0 or c_score > 0.0:
                logit = 0.35 * prior + g_score + c_score
            else:
                logit = -1.5 + 0.1 * prior
            labels.append(aid)
            logits.append(logit)

        calibrated = self.calibrator.score_candidates(
            CandidateLogits(labels=tuple(labels), logits=tuple(logits))
        )

        gate_decision = None
        selected_alloy = calibrated.top_label
        if selected_alloy is not None and selected_alloy in alloy_by_id:
            gate_decision = self.ban_gate.arbitrate(
                alloy_by_id[selected_alloy],
                ctx,
                config_hash=route.config_hash,
            )
            gate_outcome_str = gate_decision.outcome.value
            voucher_id = gate_decision.block_voucher_id
        else:
            gate_outcome_str = "OOD_REJECT"
            voucher_id = None

        safe_rewrites: list[dict[str, object]] = []
        blocked_rewrites: list[dict[str, object]] = []
        if not calibrated.ood.is_ood:
            seen_canon: set[str] = set()
            for cand in expansion.candidates:
                aid = cand.canonical_alloy
                if aid in alloy_by_id and aid not in seen_canon:
                    seen_canon.add(aid)
                    cand_gate = self.ban_gate.arbitrate(alloy_by_id[aid], ctx, config_hash=route.config_hash)
                    item = {
                        "alloy_id": aid,
                        "gb_code": alloy_by_id[aid].get("gb_code"),
                        "probability": round(calibrated.probabilities.get(aid, 0.0), 6),
                        "outcome": cand_gate.outcome.value,
                        "reason_code": cand_gate.reason_code,
                        "block_voucher_id": cand_gate.block_voucher_id,
                    }
                    if cand_gate.outcome == GateOutcome.BLOCK:
                        blocked_rewrites.append(item)
                    else:
                        safe_rewrites.append(item)

        receipt = self.audit_journal.record_decision(
            config_hash=route.config_hash,
            operator_id=operator_id,
            raw_query=raw_query,
            selected_alloy=selected_alloy,
            gate_outcome=gate_outcome_str,
            block_voucher_id=voucher_id,
            detail={
                "lane": route.lane,
                "selected_version": route.selected_version,
                "ood_rejected": calibrated.ood.is_ood,
                "free_energy": round(calibrated.ood.free_energy, 6),
            },
        )

        export_report = None
        if export_path is not None:
            export_report = self.audit_journal.export_atomic_json(export_path, config_hash=route.config_hash).to_dict()

        return {
            "query": raw_query,
            "route": route.to_dict(),
            "scan": scan_res.to_dict(),
            "normalized_spec": norm_spec.to_dict(),
            "syngraph_expansion": expansion.to_dict(),
            "calibration": calibrated.to_dict(),
            "gate_decision": gate_decision.to_dict() if gate_decision else None,
            "safe_rewrites": safe_rewrites,
            "blocked_rewrites": blocked_rewrites,
            "audit_receipt": receipt.to_dict(),
            "export_report": export_report,
        }

    def publish_canary_edition(
        self,
        expected_version: int,
        canary_percent: int,
        notes: str = "",
        extra_edges: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        new_lexicon = copy.deepcopy(self._catalog_data)
        if extra_edges:
            edges = list(new_lexicon.get("synonym_edges", []))
            edges.extend(extra_edges)
            new_lexicon["synonym_edges"] = edges
        entry = self.edition_hub.publish_edition(
            lexicon_data=new_lexicon,
            policy_data=copy.deepcopy(self._policy_data),
            expected_version=expected_version,
            canary_percent=canary_percent,
            notes=notes,
        )
        return entry.to_dict()

    def rollback_edition(self, target_version: int, expected_version: int, notes: str = "") -> dict[str, object]:
        entry = self.edition_hub.rollback_to_version(
            target_version=target_version,
            expected_version=expected_version,
            notes=notes,
        )
        return entry.to_dict()

    def run_benchmark(self, benchmark_path: str | Path, k: int = 5) -> dict[str, object]:
        raw = json.loads(Path(benchmark_path).read_text(encoding="utf-8"))
        summary = self.bench_eval.evaluate(raw, k=k)
        return summary.to_dict()

    def run_demo(self) -> dict[str, object]:
        eutectic_res = self.process_query(
            "🔥\u200bＢＡｇ－８　银铜共晶72 1434℉ 间隙0.05mm",
            operator_id="OP-AERO-108",
            context=BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=True, base_metal="stainless_steel", joint_gap_mm=0.05),
        )
        agcup_res = self.process_query(
            "银铜磷15(HL204) Ag15Cu80P5 643-802℃",
            operator_id="OP-AERO-204",
            context=BrazingContext(vacuum_brazing=False, rohs_required=True, aviation_spec=True, base_metal="copper", joint_gap_mm=0.08),
        )
        cadmium_block = self.process_query(
            "45银低熔 HL302 Ag45Cu15Zn16Cd24 618℃",
            operator_id="OP-AERO-309",
            context=BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=True, base_metal="stainless_steel", joint_gap_mm=0.06),
        )
        rollout_res = self.publish_canary_edition(
            expected_version=1,
            canary_percent=30,
            notes="Canary silver-copper eutectic synonym update",
            extra_edges=[{"src": "银铜72真空焊丝", "dst": "BAg-8", "weight": 0.96}],
        )
        chain_check = self.audit_journal.verify_chain().to_dict()
        return {
            "eutectic_resolution": {
                "selected_alloy": eutectic_res["calibration"]["top_label"],
                "gate_outcome": eutectic_res["gate_decision"]["outcome"],
                "equivalent_terms": eutectic_res["syngraph_expansion"]["equivalent_terms"],
            },
            "agcup_resolution": {
                "selected_alloy": agcup_res["calibration"]["top_label"],
                "gate_outcome": agcup_res["gate_decision"]["outcome"],
                "equivalent_terms": agcup_res["syngraph_expansion"]["equivalent_terms"],
            },
            "cadmium_block": {
                "selected_alloy": cadmium_block["calibration"]["top_label"],
                "gate_outcome": cadmium_block["gate_decision"]["outcome"],
                "block_voucher_id": cadmium_block["gate_decision"]["block_voucher_id"],
                "conflicts": cadmium_block["gate_decision"]["conflicts"],
            },
            "canary_rollout": rollout_res,
            "journal_chain": chain_check,
        }

    def run_degraded_scenario(self) -> dict[str, object]:
        ood_res = self.process_query(
            "🧪未知常温环氧胶水Z-9999室温固化",
            operator_id="OP-DEGRADED-01",
            context=BrazingContext(vacuum_brazing=True, rohs_required=True, aviation_spec=True, base_metal="titanium", joint_gap_mm=0.05),
        )
        bench_summary = self.bench_eval.evaluate(
            [
                {"query_id": "DEG-EMPTY-REL", "bucket": "empty_rel", "predicted_ids": ["BAg-8"], "relevant_ids": []},
                {"query_id": "DEG-EMPTY-PRED", "bucket": "empty_pred", "predicted_ids": [], "relevant_ids": ["BAg-8"]},
                {"query_id": "DEG-ALL-NEG", "bucket": "all_neg", "predicted_ids": ["BAg-1"], "relevant_ids": ["BAg-8"]},
            ],
            k=5,
        )
        return {
            "ood_rejection": ood_res["calibration"]["ood"],
            "gate_outcome": ood_res["audit_receipt"]["gate_outcome"],
            "storage_diagnostics": self.storage.diagnostics().to_dict(),
            "empty_set_eval": bench_summary.to_dict(),
        }

    def close(self) -> None:
        self.storage.close()
