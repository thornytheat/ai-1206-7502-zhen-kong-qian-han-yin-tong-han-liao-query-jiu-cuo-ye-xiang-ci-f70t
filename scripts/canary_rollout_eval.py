#!/usr/bin/env python3
"""液相词典扩灰复核与放量裁定脚本.

围绕发布入口 (`BrazeQueryPipeline.publish_canary_edition`, 即
`POST /api/rollout/publish` / `CLI rollout publish` 背后的同一实现) 执行:

  阶段 1  发布灰度版词典并从发布入口回报"实际放量范围"(版本/比例/操作员实际分桶).
  阶段 2  同一批钎料原词在稳定版与灰度版各查一遍, 用实际召回(top_label) 与
          禁限结果(gate_outcome) 对照期望复核, 并过 `braze_bench_eval` 出 Recall@k.
  阶段 3  临发前应用晚到的撤回记录: 重发剔除撤回证据的修订版, 重跑批量,
          由系统实际结果裁定哪些查询还能放量 (撤掉的证据不再计入).
  阶段 4  评测期间模拟回滚: 旧 config_hash 下的结论全部标记失效,
          重新发布修订版并重跑, 只有最新一轮结果才允许放量.

运行:
  PYTHONPATH=src python3 scripts/canary_rollout_eval.py \
      --db-path /tmp/braze_rollout_eval/ledger.sqlite \
      --report /tmp/braze_rollout_eval/report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from braze_alloy_query.cadmium_ban_gate import BrazingContext  # noqa: E402
from braze_alloy_query.pipeline import BrazeQueryPipeline  # noqa: E402

# ---------------------------------------------------------------------------
# 灰度词典扩灰内容 (证据条目) 与晚到的撤回记录
# ---------------------------------------------------------------------------
EXPANSION_EDGES = [
    {"evidence_id": "EV-01", "src": "银铜72真空焊丝", "dst": "BAg-8", "weight": 0.96,
     "note": "车间俗称, 已核清"},
    {"evidence_id": "EV-02", "src": "银铜磷15焊环", "dst": "BCuP-5", "weight": 0.93,
     "note": "车间俗称, 已核清"},
    {"evidence_id": "EV-03", "src": "45银低熔", "dst": "BAg-7", "weight": 0.88,
     "note": "同一俗称指向第二个牌号 (稳定版已指向 HL302/BAg-1)"},
    {"evidence_id": "EV-04", "src": "未知常温环氧胶水", "dst": "AgCuTi-3", "weight": 0.85,
     "note": "供应商提交俗称映射, 待核"},
]
# 临发前晚到的撤回记录: 这些证据条目不得继续计入裁定
LATE_RETRACTIONS = ["EV-03", "EV-04"]

CANARY_PERCENT = 50
BATCH_PATH = REPO_ROOT / "sample_data" / "aerospace_dirty_queries.json"


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------
def load_batch() -> list[dict[str, object]]:
    return json.loads(BATCH_PATH.read_text(encoding="utf-8"))


def find_lane_operators(pipe: BrazeQueryPipeline) -> dict[str, str]:
    """确定性搜索落入各灰度泳道的操作员工号."""
    found: dict[str, str] = {}
    for i in range(500):
        op = f"OP-EVAL-{i:03d}"
        lane = pipe.edition_hub.route_request(op).lane
        found.setdefault(lane, op)
        if len(found) == 2:
            break
    return found


def run_case(pipe: BrazeQueryPipeline, case: dict[str, object], operator_id: str) -> dict[str, object]:
    ctx = BrazingContext(**case["context"])  # type: ignore[arg-type]
    res = pipe.process_query(str(case["raw_query"]), operator_id=operator_id, context=ctx)
    top = res["calibration"]["top_label"]
    gate = res["audit_receipt"]["gate_outcome"]
    expected_canonical = case["expected_canonical"]
    expected_outcome = case["expected_outcome"]
    recall_ok = top == expected_canonical
    gate_ok = gate == expected_outcome
    return {
        "case_id": case["case_id"],
        "operator_id": operator_id,
        "lane": res["route"]["lane"],
        "selected_version": res["route"]["selected_version"],
        "config_hash": res["route"]["config_hash"],
        "top_label": top,
        "gate_outcome": gate,
        "ood_rejected": res["calibration"]["ood"]["is_ood"],
        "safe_rewrites": [w["alloy_id"] for w in res["safe_rewrites"]],
        "blocked_rewrites": [w["alloy_id"] for w in res["blocked_rewrites"]],
        "expected_canonical": expected_canonical,
        "expected_outcome": expected_outcome,
        "recall_ok": recall_ok,
        "gate_ok": gate_ok,
        "cleared": recall_ok and gate_ok,
    }


def run_batch(pipe: BrazeQueryPipeline, cases: list[dict[str, object]], operator_id: str) -> list[dict[str, object]]:
    return [run_case(pipe, case, operator_id) for case in cases]


def bench_recall(pipe: BrazeQueryPipeline, records: list[dict[str, object]], bucket: str, k: int = 5) -> dict[str, object]:
    """用系统评测模块出实际 Recall@k (空相关集安全)."""
    samples = []
    for rec in records:
        predicted = ([rec["top_label"]] if rec["top_label"] else []) + list(rec["safe_rewrites"])
        relevant = [rec["expected_canonical"]] if rec["expected_canonical"] else []
        samples.append({
            "query_id": rec["case_id"],
            "bucket": bucket,
            "predicted_ids": predicted,
            "relevant_ids": relevant,
        })
    summary = pipe.bench_eval.evaluate(samples, k=k)
    return summary.to_dict()


def actual_scope(pipe: BrazeQueryPipeline, batch_ops: list[str], sweep: int = 200) -> dict[str, object]:
    """发布入口视角的实际放量范围: 状态指针 + 批量操作员与抽样操作员的实际分桶."""
    status = pipe.edition_hub.get_status()
    batch_lanes = {}
    for op in batch_ops:
        r = pipe.edition_hub.route_request(op)
        batch_lanes[op] = {"lane": r.lane, "bucket": r.bucket_0_to_99}
    canary_hits = 0
    for i in range(sweep):
        if pipe.edition_hub.route_request(f"OP-SWEEP-{i:03d}").lane == "canary":
            canary_hits += 1
    return {
        "active_version": status["active_version"],
        "canary_version": status["canary_version"],
        "canary_percent_nominal": status["canary_percent"],
        "active_config_hash": status["active_config_hash"],
        "batch_operator_lanes": batch_lanes,
        "sweep_size": sweep,
        "sweep_canary_hits": canary_hits,
        "sweep_canary_ratio_actual": round(canary_hits / sweep, 4),
    }


def shared_alias_audit() -> dict[str, list[str]]:
    """同一俗称指向多个牌号的审计 (稳定词典边 + 扩灰证据边)."""
    catalog = json.loads((REPO_ROOT / "configs" / "alloy_catalog.json").read_text(encoding="utf-8"))
    src_to_dsts: dict[str, set[str]] = {}
    for edge in catalog["synonym_edges"]:
        src_to_dsts.setdefault(str(edge["src"]), set()).add(str(edge["dst"]))
    for edge in EXPANSION_EDGES:
        src_to_dsts.setdefault(edge["src"], set()).add(edge["dst"])
    return {src: sorted(dsts) for src, dsts in sorted(src_to_dsts.items()) if len(dsts) > 1}


def fmt_case_line(rec: dict[str, object]) -> str:
    mark = "PASS" if rec["cleared"] else "FAIL"
    return (
        f"    {rec['case_id']:<11} lane={rec['lane']:<7} v{rec['selected_version']} "
        f"top={rec['top_label']!s:<10} gate={rec['gate_outcome']:<11} "
        f"recall_ok={rec['recall_ok']!s:<5} gate_ok={rec['gate_ok']!s:<5} [{mark}]"
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="液相词典扩灰复核与放量裁定")
    parser.add_argument("--db-path", default="/tmp/braze_rollout_eval/ledger.sqlite")
    parser.add_argument("--report", default="/tmp/braze_rollout_eval/report.json")
    args = parser.parse_args()

    db_path = Path(args.db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = {"phases": {}}
    phases: dict[str, object] = report["phases"]  # type: ignore[assignment]

    cases = load_batch()
    batch_ops = [str(c["operator_id"]) for c in cases]

    pipe = BrazeQueryPipeline(db_path=str(db_path))
    try:
        # ------------------------------------------------------------------
        # 阶段 1: 发布入口扩灰, 回报实际放量范围
        # ------------------------------------------------------------------
        print("=" * 78)
        print("[阶段 1] 发布入口扩灰 (publish_canary_edition ≡ POST /api/rollout/publish)")
        entry_v2 = pipe.publish_canary_edition(
            expected_version=1,
            canary_percent=CANARY_PERCENT,
            notes="液相词典扩灰: 新增4条俗称证据(EV-01..EV-04)",
            extra_edges=[{k: e[k] for k in ("src", "dst", "weight")} for e in EXPANSION_EDGES],
        )
        scope_v2 = actual_scope(pipe, batch_ops)
        phases["1_publish_scope"] = {"publish_entry_result": entry_v2, "actual_scope": scope_v2}
        print(f"  发布回执: action={entry_v2['action']} canary_version={entry_v2['canary_version']} "
              f"canary_percent={entry_v2['canary_percent']} config_hash={entry_v2['config_hash']}")
        print(f"  缓存失效广播: {entry_v2['invalidated_modules']}")
        print(f"  实际放量范围: 名义 {scope_v2['canary_percent_nominal']}%, "
              f"抽样 {scope_v2['sweep_size']} 名操作员实际命中灰度 "
              f"{scope_v2['sweep_canary_hits']} ({scope_v2['sweep_canary_ratio_actual'] * 100:.1f}%)")
        for op, info in scope_v2["batch_operator_lanes"].items():  # type: ignore[union-attr]
            print(f"    批量操作员 {op}: lane={info['lane']} bucket={info['bucket']}")
        shared = shared_alias_audit()
        phases["1_publish_scope"]["shared_alias_multi_grade"] = shared  # type: ignore[index]
        print(f"  同一俗称多牌号审计: {json.dumps(shared, ensure_ascii=False)}")

        lane_ops = find_lane_operators(pipe)

        # ------------------------------------------------------------------
        # 阶段 2: 同一批原词, 稳定版/灰度版各查一遍, 实际召回+禁限复核
        # ------------------------------------------------------------------
        print("=" * 78)
        print("[阶段 2] 同一批钎料原词 × 稳定版(v1) / 灰度版(v2) 双版复核")
        stable_records = run_batch(pipe, cases, lane_ops["stable"])
        canary_records = run_batch(pipe, cases, lane_ops["canary"])
        print("  稳定版 (v1):")
        for rec in stable_records:
            print(fmt_case_line(rec))
        print("  灰度版 (v2, 撤回前):")
        for rec in canary_records:
            print(fmt_case_line(rec))
        bench_stable = bench_recall(pipe, stable_records, bucket="stable_v1")
        bench_canary = bench_recall(pipe, canary_records, bucket="canary_v2_preretraction")
        phases["2_dual_edition_check"] = {
            "stable_v1": stable_records,
            "canary_v2": canary_records,
            "bench_stable_v1": bench_stable,
            "bench_canary_v2": bench_canary,
        }
        print(f"  系统评测 Recall@{bench_stable['k']}: "
              f"stable={bench_stable['macro_recall_at_k']:.4f} canary(v2)={bench_canary['macro_recall_at_k']:.4f}")

        # ------------------------------------------------------------------
        # 阶段 3: 晚到撤回记录 → 修订版 v3, 系统重跑裁定
        # ------------------------------------------------------------------
        print("=" * 78)
        print(f"[阶段 3] 临发前撤回记录到达: {LATE_RETRACTIONS} → 剔除后重发修订版")
        kept_edges = [e for e in EXPANSION_EDGES if e["evidence_id"] not in LATE_RETRACTIONS]
        retracted_edges = [e for e in EXPANSION_EDGES if e["evidence_id"] in LATE_RETRACTIONS]
        entry_v3 = pipe.publish_canary_edition(
            expected_version=1,
            canary_percent=CANARY_PERCENT,
            notes=f"修订版: 撤回 {','.join(LATE_RETRACTIONS)}, 已核清牌号继续放量",
            extra_edges=[{k: e[k] for k in ("src", "dst", "weight")} for e in kept_edges],
        )
        print(f"  修订版发布回执: canary_version={entry_v3['canary_version']} "
              f"config_hash={entry_v3['config_hash']}")
        revised_records = run_batch(pipe, cases, lane_ops["canary"])
        print("  修订灰度版 (v3) 重跑:")
        for rec in revised_records:
            print(fmt_case_line(rec))

        # 证据追溯: v2 有而 v3 消失的改写候选 = 仅由撤回证据支撑的结论
        adjudication = []
        for rec_v2, rec_v3 in zip(canary_records, revised_records):
            gone_safe = sorted(set(rec_v2["safe_rewrites"]) - set(rec_v3["safe_rewrites"]))
            gone_blocked = sorted(set(rec_v2["blocked_rewrites"]) - set(rec_v3["blocked_rewrites"]))
            voided = rec_v2["cleared"] and not rec_v3["cleared"]
            decision = "ROLLOUT_OK" if rec_v3["cleared"] else "HOLD"
            adjudication.append({
                "case_id": rec_v3["case_id"],
                "v2_cleared": rec_v2["cleared"],
                "v3_cleared": rec_v3["cleared"],
                "retracted_evidence_candidates_removed": gone_safe + gone_blocked,
                "v2_conclusion_voided_by_retraction": bool(voided)
                or rec_v2["top_label"] != rec_v3["top_label"]
                or rec_v2["gate_outcome"] != rec_v3["gate_outcome"],
                "decision": decision,
            })
        bench_v3 = bench_recall(pipe, revised_records, bucket="canary_v3_revised")
        phases["3_retraction_adjudication"] = {
            "retracted_evidence": retracted_edges,
            "kept_evidence": kept_edges,
            "publish_entry_result": entry_v3,
            "canary_v3_records": revised_records,
            "bench_canary_v3": bench_v3,
            "adjudication": adjudication,
        }
        print("  系统裁定 (撤掉的证据不再计入):")
        for adj in adjudication:
            removed = adj["retracted_evidence_candidates_removed"]
            note = f" 剔除撤回证据候选={removed}" if removed else ""
            void = " [v2结论被撤回推翻]" if adj["v2_conclusion_voided_by_retraction"] else ""
            print(f"    {adj['case_id']:<11} → {adj['decision']}{note}{void}")

        # ------------------------------------------------------------------
        # 阶段 4: 评测期间回滚 → 旧结论失效, 重跑后才能放量
        # ------------------------------------------------------------------
        print("=" * 78)
        print("[阶段 4] 评测期间发生回滚 → 旧结论失效, 重新跑过才能放量")
        hash_before_rollback = entry_v3["config_hash"]
        rb = pipe.rollback_edition(target_version=1, expected_version=1, notes="评测期间异常, 回滚至基线")
        status_after_rb = pipe.edition_hub.get_status()
        print(f"  回滚回执: action={rb['action']} active_version={rb['active_version']} "
              f"config_hash={rb['config_hash']} 失效广播={rb['invalidated_modules']}")
        print(f"  灰度指针: canary_version={status_after_rb['canary_version']} "
              f"canary_percent={status_after_rb['canary_percent']} (灰度通道已关闭)")
        stale_hashes = {entry_v2["config_hash"], hash_before_rollback}
        conclusions_invalidated = hash_before_rollback != status_after_rb["active_config_hash"]
        print(f"  失效声明: config_hash {sorted(stale_hashes)} 下得出的全部结论标记为 INVALID"
              f" (当前 active_config_hash={status_after_rb['active_config_hash']})")

        # 回滚后重跑基线 (所有流量落稳定版 v1)
        post_rollback_records = run_batch(pipe, cases, batch_ops[0])
        print("  回滚后基线 (v1) 重跑:")
        for rec in post_rollback_records:
            print(fmt_case_line(rec))

        # 重新发布修订版 (v4) 并重跑 —— 只有这一轮结论有效
        entry_v4 = pipe.publish_canary_edition(
            expected_version=1,
            canary_percent=CANARY_PERCENT,
            notes="回滚后重新发布修订版(内容同v3), 重跑复核后放量",
            extra_edges=[{k: e[k] for k in ("src", "dst", "weight")} for e in kept_edges],
        )
        final_records = run_batch(pipe, cases, lane_ops["canary"])
        bench_v4 = bench_recall(pipe, final_records, bucket="canary_v4_final")
        scope_v4 = actual_scope(pipe, batch_ops)
        print(f"  重新发布: canary_version={entry_v4['canary_version']} config_hash={entry_v4['config_hash']}")
        print("  重跑复核 (v4, 唯一有效结论):")
        final_decisions = []
        for rec in final_records:
            print(fmt_case_line(rec))
            final_decisions.append({
                "case_id": rec["case_id"],
                "config_hash": rec["config_hash"],
                "recall_ok": rec["recall_ok"],
                "gate_ok": rec["gate_ok"],
                "decision": "ROLLOUT_OK" if rec["cleared"] else "HOLD",
            })
        print(f"  系统评测 Recall@{bench_v4['k']}: v4={bench_v4['macro_recall_at_k']:.4f}")
        print(f"  实际放量范围(重发后): 抽样命中 {scope_v4['sweep_canary_hits']}/{scope_v4['sweep_size']}"
              f" = {scope_v4['sweep_canary_ratio_actual'] * 100:.1f}%")

        # 已核清俗称在最终版上仍可用 (赶上本次放量)
        verified_probes = []
        for probe_query, expect in (("银铜72真空焊丝 间隙0.05mm", "BAg-8"), ("银铜磷15焊环 643-802℃", "BCuP-5")):
            rec = run_case(pipe, {
                "case_id": "PROBE-VERIFIED",
                "raw_query": probe_query,
                "context": {"vacuum_brazing": False, "rohs_required": True, "aviation_spec": True,
                            "base_metal": "copper", "joint_gap_mm": 0.08},
                "expected_canonical": expect,
                "expected_outcome": "ALLOW",
            }, lane_ops["canary"])
            verified_probes.append({"query": probe_query, "top_label": rec["top_label"],
                                    "expected": expect, "recall_ok": rec["recall_ok"]})
            print(f"  已核清俗称复核: '{probe_query}' → {rec['top_label']} "
                  f"(期望 {expect}) {'PASS' if rec['recall_ok'] else 'FAIL'}")

        chain = pipe.audit_journal.verify_chain().to_dict()
        phases["4_rollback_and_rerun"] = {
            "rollback_result": rb,
            "conclusions_invalidated": conclusions_invalidated,
            "invalidated_config_hashes": sorted(stale_hashes),
            "post_rollback_baseline": post_rollback_records,
            "republish_entry_result": entry_v4,
            "final_records_v4": final_records,
            "bench_canary_v4": bench_v4,
            "final_decisions": final_decisions,
            "actual_scope_final": scope_v4,
            "verified_alias_probes": verified_probes,
            "audit_chain": chain,
        }

        # ------------------------------------------------------------------
        # 汇总
        # ------------------------------------------------------------------
        print("=" * 78)
        print("[汇总] 最终放量裁定 (仅 v4 重跑结论有效)")
        for dec in final_decisions:
            print(f"    {dec['case_id']:<11} → {dec['decision']} "
                  f"(recall_ok={dec['recall_ok']}, gate_ok={dec['gate_ok']}, hash={dec['config_hash']})")
        print(f"  审计哈希链完整: {chain.get('valid')} (entries={chain.get('total_entries')}, head={chain.get('head_hash')})")
        report["final_decisions"] = final_decisions
        report["final_config_hash"] = entry_v4["config_hash"]

        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  完整报告: {args.report}")
        return 0
    finally:
        pipe.close()


if __name__ == "__main__":
    sys.exit(main())
