"""Structured CLI entrypoint for braze_alloy_query."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from braze_alloy_query.braze_edition_hub import EditionCommitError
from braze_alloy_query.cadmium_ban_gate import BrazingContext
from braze_alloy_query.pipeline import BrazeQueryPipeline, DEFAULT_ROOT


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="braze_alloy_query",
        description="Vacuum brazing silver-copper filler alloy query rewrite & canary CLI",
    )
    parser.add_argument("--db-path", default=None, help="SQLite ledger path (defaults to env or :memory:)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run representative aerospace brazing query & canary demo")
    sub.add_parser("degraded", help="Run OOD, dirty input, and empty-set degraded scenarios")

    scan_p = sub.add_parser("scan", help="Resolve and arbitrate a single brazing alloy query")
    scan_p.add_argument("--query", required=True, help="Raw shop-floor brazing alloy query")
    scan_p.add_argument("--operator", default="OP-AERO-100", help="Operator ID for canary routing")
    scan_p.add_argument("--base-metal", default="stainless_steel", help="Base metal (copper/stainless_steel/titanium)")
    scan_p.add_argument("--gap-mm", type=float, default=0.06, help="Joint clearance in mm")
    scan_p.add_argument("--vacuum", dest="vacuum", action="store_true", default=True)
    scan_p.add_argument("--no-vacuum", dest="vacuum", action="store_false")
    scan_p.add_argument("--export-json", default=None, help="Optional atomic JSON export path")

    rollout_p = sub.add_parser("rollout", help="Inspect, publish, or rollback lexicon editions")
    rollout_p.add_argument("--action", choices=["status", "publish", "rollback"], default="status")
    rollout_p.add_argument("--expected-version", type=int, default=1)
    rollout_p.add_argument("--target-version", type=int, default=1)
    rollout_p.add_argument("--canary-percent", type=int, default=25)
    rollout_p.add_argument("--notes", default="")

    bench_p = sub.add_parser("benchmark", help="Run MRR/NDCG@k/Recall@k evaluation")
    bench_p.add_argument(
        "--input",
        default=str(DEFAULT_ROOT / "sample_data" / "canary_eval_benchmark.json"),
        help="Benchmark JSON path",
    )
    bench_p.add_argument("--k", type=int, default=5)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    pipeline = BrazeQueryPipeline(db_path=args.db_path)
    try:
        if args.command == "demo":
            payload = pipeline.run_demo()
        elif args.command == "degraded":
            payload = pipeline.run_degraded_scenario()
        elif args.command == "scan":
            ctx = BrazingContext(
                vacuum_brazing=args.vacuum,
                rohs_required=True,
                aviation_spec=True,
                base_metal=args.base_metal,
                joint_gap_mm=args.gap_mm,
            )
            payload = pipeline.process_query(
                args.query,
                operator_id=args.operator,
                context=ctx,
                export_path=args.export_json,
            )
        elif args.command == "rollout":
            if args.action == "status":
                payload = pipeline.edition_hub.get_status()
            elif args.action == "publish":
                payload = pipeline.publish_canary_edition(
                    expected_version=args.expected_version,
                    canary_percent=args.canary_percent,
                    notes=args.notes,
                )
            else:
                payload = pipeline.rollback_edition(
                    target_version=args.target_version,
                    expected_version=args.expected_version,
                    notes=args.notes,
                )
        elif args.command == "benchmark":
            bench_file = Path(args.input)
            if not bench_file.is_file():
                print(json.dumps({"error": f"Benchmark file not found: {bench_file}", "code": "NOT_FOUND"}, ensure_ascii=False))
                return 2
            payload = pipeline.run_benchmark(bench_file, k=args.k)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2

        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except EditionCommitError as exc:
        print(json.dumps({"error": exc.message, "code": exc.code}, ensure_ascii=False, indent=2))
        return 1
    finally:
        pipeline.close()


if __name__ == "__main__":
    sys.exit(main())
