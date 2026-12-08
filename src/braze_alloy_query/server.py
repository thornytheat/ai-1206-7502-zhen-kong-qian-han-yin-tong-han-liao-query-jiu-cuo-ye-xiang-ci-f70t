"""Standard-library ThreadingHTTPServer API for braze_alloy_query."""

from __future__ import annotations

import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from braze_alloy_query.braze_edition_hub import EditionCommitError
from braze_alloy_query.cadmium_ban_gate import BrazingContext
from braze_alloy_query.pipeline import BrazeQueryPipeline

ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Service liveness and storage diagnostics"},
    {"method": "GET", "path": "/routes", "summary": "Available HTTP route inventory"},
    {"method": "POST", "path": "/api/query/resolve", "summary": "Resolve query, calibrate score, and arbitrate ban rules"},
    {"method": "GET", "path": "/api/rollout/status", "summary": "Inspect active/canary lexicon edition state"},
    {"method": "POST", "path": "/api/rollout/publish", "summary": "Publish canary/full edition with optimistic lock"},
    {"method": "POST", "path": "/api/rollout/rollback", "summary": "Rollback edition and invalidate downstream caches"},
    {"method": "GET", "path": "/api/journal/verify", "summary": "Verify SHA-256 hash-chained decision receipts"},
    {"method": "POST", "path": "/api/benchmark/eval", "summary": "Evaluate ranking metrics with empty-set safety"},
)


class BadRequestError(ValueError):
    """Raised when an HTTP request has malformed JSON or invalid parameters."""


class BrazeRequestHandler(BaseHTTPRequestHandler):
    """JSON HTTP request handler backed by a thread-safe BrazeQueryPipeline."""

    server_version = "BrazeAlloyQueryHTTP/0.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status_code: int, body: dict[str, object]) -> None:
        raw = (json.dumps(body, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_object(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise BadRequestError("Missing Content-Length header")
        try:
            content_length = int(length_header)
        except ValueError as exc:
            raise BadRequestError("Invalid Content-Length header") from exc
        if content_length <= 0:
            raise BadRequestError("Request body must be a non-empty JSON object")
        if content_length > 2_000_000:
            raise BadRequestError("Request body exceeds 2MB limit")

        raw_bytes = self.rfile.read(content_length)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BadRequestError(f"Malformed JSON payload: {exc}") from exc
        if not isinstance(parsed, dict):
            raise BadRequestError("JSON payload must be an object")
        return parsed

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        app: BrazeHTTPServer = self.server  # type: ignore[assignment]
        with app.pipeline_lock:
            if path == "/healthz":
                status = app.pipeline.edition_hub.get_status()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "braze_alloy_query",
                        "active_version": status["active_version"],
                        "active_config_hash": status["active_config_hash"],
                        "degraded_storage": status["storage"]["is_degraded"],
                    },
                )
                return
            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_CATALOG)})
                return
            if path == "/api/rollout/status":
                self._send_json(HTTPStatus.OK, app.pipeline.edition_hub.get_status())
                return
            if path == "/api/journal/verify":
                verification = app.pipeline.audit_journal.verify_chain().to_dict()
                self._send_json(HTTPStatus.OK, verification)
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}", "code": "NOT_FOUND"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        app: BrazeHTTPServer = self.server  # type: ignore[assignment]
        try:
            payload = self._read_json_object()
        except BadRequestError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "BAD_REQUEST"})
            return

        with app.pipeline_lock:
            try:
                if path == "/api/query/resolve":
                    result = self._handle_query_resolve(app.pipeline, payload)
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/rollout/publish":
                    result = self._handle_rollout_publish(app.pipeline, payload)
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/rollout/rollback":
                    result = self._handle_rollout_rollback(app.pipeline, payload)
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/benchmark/eval":
                    result = self._handle_benchmark_eval(app.pipeline, payload)
                    self._send_json(HTTPStatus.OK, result)
                    return
            except BadRequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "BAD_REQUEST"})
                return
            except EditionCommitError as exc:
                status_code = HTTPStatus.CONFLICT if exc.code == "STALE_VERSION_CONFLICT" else HTTPStatus.BAD_REQUEST
                self._send_json(status_code, {"error": exc.message, "code": exc.code})
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}", "code": "NOT_FOUND"})

    @staticmethod
    def _handle_query_resolve(pipeline: BrazeQueryPipeline, payload: dict[str, Any]) -> dict[str, object]:
        raw_query = payload.get("query")
        if not isinstance(raw_query, str) or not raw_query.strip():
            raise BadRequestError("Field 'query' must be a non-empty string")
        operator_id = payload.get("operator_id", "OP-AERO-100")
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise BadRequestError("Field 'operator_id' must be a non-empty string")

        raw_ctx = payload.get("context") or {}
        if not isinstance(raw_ctx, dict):
            raise BadRequestError("Field 'context' must be an object")

        gap_val = raw_ctx.get("joint_gap_mm", 0.06)
        if gap_val is not None and not isinstance(gap_val, (int, float)):
            raise BadRequestError("Field 'context.joint_gap_mm' must be numeric or null")

        ctx = BrazingContext(
            vacuum_brazing=bool(raw_ctx.get("vacuum_brazing", True)),
            rohs_required=bool(raw_ctx.get("rohs_required", True)),
            aviation_spec=bool(raw_ctx.get("aviation_spec", True)),
            base_metal=str(raw_ctx.get("base_metal", "stainless_steel")),
            joint_gap_mm=float(gap_val) if gap_val is not None else None,
        )
        return pipeline.process_query(raw_query, operator_id=operator_id, context=ctx)

    @staticmethod
    def _handle_rollout_publish(pipeline: BrazeQueryPipeline, payload: dict[str, Any]) -> dict[str, object]:
        expected_version = payload.get("expected_version")
        canary_percent = payload.get("canary_percent", 100)
        if not isinstance(expected_version, int) or isinstance(expected_version, bool):
            raise BadRequestError("Field 'expected_version' must be an integer")
        if not isinstance(canary_percent, int) or isinstance(canary_percent, bool) or not (0 <= canary_percent <= 100):
            raise BadRequestError("Field 'canary_percent' must be an integer in [0, 100]")
        notes = str(payload.get("notes", ""))
        extra_edges = payload.get("extra_edges")
        if extra_edges is not None and not isinstance(extra_edges, list):
            raise BadRequestError("Field 'extra_edges' must be a list of edge objects")
        return pipeline.publish_canary_edition(
            expected_version=expected_version,
            canary_percent=canary_percent,
            notes=notes,
            extra_edges=extra_edges,
        )

    @staticmethod
    def _handle_rollout_rollback(pipeline: BrazeQueryPipeline, payload: dict[str, Any]) -> dict[str, object]:
        target_version = payload.get("target_version")
        expected_version = payload.get("expected_version")
        if not isinstance(target_version, int) or isinstance(target_version, bool):
            raise BadRequestError("Field 'target_version' must be an integer")
        if not isinstance(expected_version, int) or isinstance(expected_version, bool):
            raise BadRequestError("Field 'expected_version' must be an integer")
        notes = str(payload.get("notes", ""))
        return pipeline.rollback_edition(
            target_version=target_version,
            expected_version=expected_version,
            notes=notes,
        )

    @staticmethod
    def _handle_benchmark_eval(pipeline: BrazeQueryPipeline, payload: dict[str, Any]) -> dict[str, object]:
        samples = payload.get("samples")
        k = payload.get("k", 5)
        if not isinstance(samples, list):
            raise BadRequestError("Field 'samples' must be a list")
        if not isinstance(k, int) or isinstance(k, bool) or k <= 0:
            raise BadRequestError("Field 'k' must be a positive integer")
        try:
            summary = pipeline.bench_eval.evaluate(samples, k=k)
        except (KeyError, TypeError, ValueError) as exc:
            raise BadRequestError(f"Invalid benchmark sample format: {exc}") from exc
        return summary.to_dict()


class BrazeHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding shared pipeline and lock."""

    def __init__(self, server_address: tuple[str, int], pipeline: BrazeQueryPipeline) -> None:
        self.pipeline = pipeline
        self.pipeline_lock = threading.Lock()
        super().__init__(server_address, BrazeRequestHandler)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | None = None,
) -> BrazeHTTPServer:
    pipeline = BrazeQueryPipeline(db_path=db_path)
    return BrazeHTTPServer((host, port), pipeline)


def main() -> None:
    host = os.environ.get("BRAZE_HOST", "0.0.0.0")
    port = int(os.environ.get("BRAZE_PORT", "8000"))
    server = create_server(host=host, port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.pipeline.close()
        server.server_close()


if __name__ == "__main__":
    main()
