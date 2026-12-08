"""End-to-end integration tests across pipeline, CLI, and HTTP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from braze_alloy_query.cadmium_ban_gate import BrazingContext
from braze_alloy_query.pipeline import BrazeQueryPipeline
from braze_alloy_query.server import create_server

ROOT = Path(__file__).resolve().parents[1]


class TestEndToEndPipelineAndAPI(unittest.TestCase):
    def test_dirty_samples_and_cadmium_block_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "e2e.sqlite"
            export_path = Path(tmpdir) / "e2e_receipts.json"
            pipe = BrazeQueryPipeline(db_path=db_path)
            try:
                cases = json.loads((ROOT / "sample_data" / "aerospace_dirty_queries.json").read_text(encoding="utf-8"))
                for case in cases:
                    ctx_raw = case["context"]
                    ctx = BrazingContext(
                        vacuum_brazing=ctx_raw["vacuum_brazing"],
                        rohs_required=ctx_raw["rohs_required"],
                        aviation_spec=ctx_raw["aviation_spec"],
                        base_metal=ctx_raw["base_metal"],
                        joint_gap_mm=ctx_raw["joint_gap_mm"],
                    )
                    res = pipe.process_query(case["raw_query"], operator_id=case["operator_id"], context=ctx, export_path=export_path)
                    if case["expected_outcome"] == "OOD_REJECT":
                        self.assertTrue(res["calibration"]["ood"]["is_ood"])
                        self.assertIsNone(res["calibration"]["top_label"])
                    else:
                        self.assertEqual(res["calibration"]["top_label"], case["expected_canonical"])
                        self.assertEqual(res["gate_decision"]["outcome"], case["expected_outcome"])

                self.assertTrue(export_path.is_file())
                self.assertTrue(pipe.audit_journal.verify_chain().valid)
            finally:
                pipe.close()

    def test_canary_rollout_invalidates_downstream_caches_and_rollback_restores(self) -> None:
        pipe = BrazeQueryPipeline(db_path=":memory:")
        try:
            pipe.process_query("银铜72 BAg-8", operator_id="OP-CACHE-01")
            self.assertGreaterEqual(pipe.syngraph.cache_size, 1)
            self.assertGreaterEqual(pipe.ban_gate.cache_size, 1)

            pub = pipe.publish_canary_edition(
                expected_version=1,
                canary_percent=100,
                notes="Promote v2",
                extra_edges=[{"src": "航空共晶银焊丝", "dst": "BAg-8", "weight": 0.95}],
            )
            self.assertEqual(pub["active_version"], 2)
            self.assertEqual(pipe.syngraph.cache_size, 0)
            self.assertEqual(pipe.ban_gate.cache_size, 0)
            self.assertEqual(pipe.syngraph.invalidation_count, 1)
            self.assertEqual(pipe.ban_gate.invalidation_count, 1)
            self.assertEqual(pipe.audit_journal.invalidation_count, 1)

            rb = pipe.rollback_edition(target_version=1, expected_version=2, notes="Revert")
            self.assertEqual(rb["active_version"], 1)
            self.assertEqual(pipe.syngraph.invalidation_count, 2)
        finally:
            pipe.close()

    def test_http_server_routes_resolve_rollout_and_400_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            srv = create_server(host="127.0.0.1", port=0, db_path=str(Path(tmpdir) / "http.sqlite"))
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["status"], "ok")

                with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                    routes_doc = json.loads(resp.read().decode("utf-8"))
                    self.assertGreaterEqual(len(routes_doc["routes"]), 6)

                req = urllib.request.Request(
                    f"{base}/api/query/resolve",
                    data=json.dumps({"query": "45银低熔 HL302", "operator_id": "OP-HTTP-1"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    resolved = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resolved["gate_decision"]["outcome"], "BLOCK")

                # Verify malformed JSON returns HTTP 400
                bad_req = urllib.request.Request(
                    f"{base}/api/query/resolve",
                    data=b"{bad-json",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                    urllib.request.urlopen(bad_req, timeout=3)
                self.assertEqual(err_ctx.exception.code, 400)

                # Verify missing field returns HTTP 400
                missing_req = urllib.request.Request(
                    f"{base}/api/rollout/publish",
                    data=json.dumps({"canary_percent": 50}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as miss_ctx:
                    urllib.request.urlopen(missing_req, timeout=3)
                self.assertEqual(miss_ctx.exception.code, 400)
            finally:
                srv.shutdown()
                srv.pipeline.close()
                srv.server_close()
                thread.join(timeout=2)

    def test_cli_demo_and_degraded_subcommands(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        for cmd in ("demo", "degraded", "benchmark"):
            proc = subprocess.run(
                [sys.executable, "-m", "braze_alloy_query.cli", cmd],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            parsed = json.loads(proc.stdout)
            self.assertIsInstance(parsed, dict)

    def test_cli_scan_and_rollout_subcommands(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cli.sqlite"
            scan_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "braze_alloy_query.cli",
                    "--db-path",
                    str(db_path),
                    "scan",
                    "--query",
                    "银铜磷15(HL204) 643-802℃",
                    "--base-metal",
                    "copper",
                    "--no-vacuum",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(scan_proc.returncode, 0, msg=scan_proc.stderr)
            scan_data = json.loads(scan_proc.stdout)
            self.assertEqual(scan_data["gate_decision"]["outcome"], "ALLOW")

            roll_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "braze_alloy_query.cli",
                    "--db-path",
                    str(db_path),
                    "rollout",
                    "--action",
                    "publish",
                    "--expected-version",
                    "1",
                    "--canary-percent",
                    "25",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(roll_proc.returncode, 0, msg=roll_proc.stderr)
            roll_data = json.loads(roll_proc.stdout)
            self.assertEqual(roll_data["canary_percent"], 25)

    def test_cadmium_conflict_cases_sample_data(self) -> None:
        pipe = BrazeQueryPipeline(db_path=":memory:")
        try:
            cases = json.loads((ROOT / "sample_data" / "cadmium_conflict_cases.json").read_text(encoding="utf-8"))
            alloy_map = {a["alloy_id"]: a for a in pipe._catalog_data["alloys"]}
            for case in cases:
                ctx_raw = case["context"]
                ctx = BrazingContext(
                    vacuum_brazing=ctx_raw["vacuum_brazing"],
                    rohs_required=ctx_raw["rohs_required"],
                    aviation_spec=ctx_raw["aviation_spec"],
                    base_metal=ctx_raw["base_metal"],
                    joint_gap_mm=ctx_raw["joint_gap_mm"],
                )
                dec = pipe.ban_gate.arbitrate(alloy_map[case["alloy_id"]], ctx, config_hash=pipe._active_lexicon_hash)
                self.assertEqual(dec.outcome.value, case["expected_outcome"])
                self.assertEqual(dec.primary_rule_id, case["expected_primary_rule"])
                self.assertGreaterEqual(len(dec.conflicts), case["min_conflict_count"])
        finally:
            pipe.close()


if __name__ == "__main__":
    unittest.main()
