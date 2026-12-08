"""SQLite WAL edition store with BEGIN IMMEDIATE optimistic locking and canary routing."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Callable

from braze_alloy_query.alloy_sqlite_db import AlloyLedgerStorage

from .contracts import (
    CanaryRule,
    EditionCommitError,
    EditionHistoryEntry,
    LexiconEdition,
    RolloutRouteDecision,
)

HUB_KEY = "primary"
InvalidationCallback = Callable[[str], int]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_config_hash(
    lexicon_data: dict[str, object],
    policy_data: dict[str, object],
    version_num: int,
) -> str:
    canonical = json.dumps(
        {
            "version_num": version_num,
            "lexicon": lexicon_data,
            "policy": policy_data,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class BrazeEditionHubService:
    """Manages lexicon/policy editions, canary percentage routing, and downstream cache invalidation."""

    def __init__(
        self,
        storage: AlloyLedgerStorage,
        initial_lexicon: dict[str, object],
        initial_policy: dict[str, object],
        canary_salt: str = "aero-vac-braze-2026",
    ) -> None:
        self._storage = storage
        self._canary_salt = canary_salt
        self._listeners: list[tuple[str, InvalidationCallback]] = []
        self._ensure_seeded(initial_lexicon, initial_policy)

    def register_invalidation_listener(self, module_name: str, callback: InvalidationCallback) -> None:
        for idx, (existing, _) in enumerate(self._listeners):
            if existing == module_name:
                self._listeners[idx] = (module_name, callback)
                return
        self._listeners.append((module_name, callback))

    def _broadcast_invalidation(self, new_config_hash: str) -> tuple[str, ...]:
        notified: list[str] = []
        for module_name, callback in self._listeners:
            callback(new_config_hash)
            notified.append(module_name)
        return tuple(notified)

    def _ensure_seeded(
        self,
        initial_lexicon: dict[str, object],
        initial_policy: dict[str, object],
    ) -> None:
        with self._storage.immediate_write() as conn:
            row = conn.execute(
                "SELECT active_version FROM rollout_pointer WHERE hub_key = ?",
                (HUB_KEY,),
            ).fetchone()
            if row is not None:
                return
            now = _utc_now()
            cfg_hash = compute_config_hash(initial_lexicon, initial_policy, version_num=1)
            conn.execute(
                """
                INSERT INTO lexicon_editions (
                    edition_id, version_num, config_hash, lexicon_json, policy_json, created_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "ED-0001",
                    1,
                    cfg_hash,
                    json.dumps(initial_lexicon, ensure_ascii=False),
                    json.dumps(initial_policy, ensure_ascii=False),
                    now,
                    "Initial aerospace vacuum brazing baseline edition",
                ),
            )
            conn.execute(
                """
                INSERT INTO rollout_pointer (
                    hub_key, active_version, canary_version, canary_percent, active_config_hash, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (HUB_KEY, 1, None, 0, cfg_hash, now),
            )

    def get_edition(self, version_num: int) -> LexiconEdition:
        with self._storage.read_session() as conn:
            row = conn.execute(
                """
                SELECT edition_id, version_num, config_hash, lexicon_json, policy_json, created_at, notes
                FROM lexicon_editions WHERE version_num = ?
                """,
                (version_num,),
            ).fetchone()
        if row is None:
            raise EditionCommitError("EDITION_NOT_FOUND", f"Edition version {version_num} does not exist")
        return LexiconEdition(
            edition_id=str(row["edition_id"]),
            version_num=int(row["version_num"]),
            config_hash=str(row["config_hash"]),
            lexicon_data=json.loads(str(row["lexicon_json"])),
            policy_data=json.loads(str(row["policy_json"])),
            created_at=str(row["created_at"]),
            notes=str(row["notes"]),
        )

    def get_status(self) -> dict[str, object]:
        with self._storage.read_session() as conn:
            ptr = conn.execute(
                """
                SELECT active_version, canary_version, canary_percent, active_config_hash, updated_at
                FROM rollout_pointer WHERE hub_key = ?
                """,
                (HUB_KEY,),
            ).fetchone()
            editions = conn.execute(
                "SELECT edition_id, version_num, config_hash, created_at, notes FROM lexicon_editions ORDER BY version_num ASC"
            ).fetchall()
        diag = self._storage.diagnostics()
        return {
            "active_version": int(ptr["active_version"]) if ptr else 0,
            "canary_version": int(ptr["canary_version"]) if ptr and ptr["canary_version"] is not None else None,
            "canary_percent": int(ptr["canary_percent"]) if ptr else 0,
            "active_config_hash": str(ptr["active_config_hash"]) if ptr else "",
            "updated_at": str(ptr["updated_at"]) if ptr else "",
            "storage": diag.to_dict(),
            "editions": [
                {
                    "edition_id": str(r["edition_id"]),
                    "version_num": int(r["version_num"]),
                    "config_hash": str(r["config_hash"]),
                    "created_at": str(r["created_at"]),
                    "notes": str(r["notes"]),
                }
                for r in editions
            ],
        }

    def publish_edition(
        self,
        lexicon_data: dict[str, object],
        policy_data: dict[str, object],
        expected_version: int,
        canary_percent: int = 100,
        notes: str = "",
    ) -> EditionHistoryEntry:
        rule = CanaryRule(canary_percent=canary_percent, salt=self._canary_salt)
        rule.validate()
        now = _utc_now()

        with self._storage.immediate_write() as conn:
            ptr = conn.execute(
                "SELECT active_version, canary_version FROM rollout_pointer WHERE hub_key = ?",
                (HUB_KEY,),
            ).fetchone()
            if ptr is None:
                raise EditionCommitError("HUB_UNINITIALIZED", "Rollout pointer missing")
            current_active = int(ptr["active_version"])
            if current_active != expected_version:
                raise EditionCommitError(
                    "STALE_VERSION_CONFLICT",
                    f"Expected active_version={expected_version}, but current active_version={current_active}",
                )

            max_row = conn.execute("SELECT COALESCE(MAX(version_num), 0) AS m FROM lexicon_editions").fetchone()
            next_version = int(max_row["m"]) + 1
            cfg_hash = compute_config_hash(lexicon_data, policy_data, next_version)
            edition_id = f"ED-{next_version:04d}"

            conn.execute(
                """
                INSERT INTO lexicon_editions (
                    edition_id, version_num, config_hash, lexicon_json, policy_json, created_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    edition_id,
                    next_version,
                    cfg_hash,
                    json.dumps(lexicon_data, ensure_ascii=False),
                    json.dumps(policy_data, ensure_ascii=False),
                    now,
                    notes or f"Published edition v{next_version}",
                ),
            )

            if canary_percent == 100:
                new_active = next_version
                new_canary = None
                effective_pct = 0
                action = "PROMOTE_FULL"
            else:
                new_active = current_active
                new_canary = next_version
                effective_pct = canary_percent
                action = "CANARY_PUBLISH"

            res = conn.execute(
                """
                UPDATE rollout_pointer
                SET active_version = ?, canary_version = ?, canary_percent = ?,
                    active_config_hash = ?, updated_at = ?
                WHERE hub_key = ? AND active_version = ?
                """,
                (new_active, new_canary, effective_pct, cfg_hash, now, HUB_KEY, expected_version),
            )
            if res.rowcount != 1:
                raise EditionCommitError("STALE_VERSION_CONFLICT", "Concurrent rollout update detected")

        invalidated = self._broadcast_invalidation(cfg_hash)
        return EditionHistoryEntry(
            action=action,
            active_version=new_active,
            canary_version=new_canary,
            canary_percent=effective_pct,
            config_hash=cfg_hash,
            invalidated_modules=invalidated,
        )

    def rollback_to_version(
        self,
        target_version: int,
        expected_version: int,
        notes: str = "",
    ) -> EditionHistoryEntry:
        now = _utc_now()
        with self._storage.immediate_write() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM rollout_pointer WHERE hub_key = ?",
                (HUB_KEY,),
            ).fetchone()
            if ptr is None:
                raise EditionCommitError("HUB_UNINITIALIZED", "Rollout pointer missing")
            current_active = int(ptr["active_version"])
            if current_active != expected_version:
                raise EditionCommitError(
                    "STALE_VERSION_CONFLICT",
                    f"Expected active_version={expected_version}, but current active_version={current_active}",
                )

            target_row = conn.execute(
                "SELECT version_num, config_hash FROM lexicon_editions WHERE version_num = ?",
                (target_version,),
            ).fetchone()
            if target_row is None:
                raise EditionCommitError("EDITION_NOT_FOUND", f"Target rollback version {target_version} missing")

            target_hash = str(target_row["config_hash"])
            res = conn.execute(
                """
                UPDATE rollout_pointer
                SET active_version = ?, canary_version = NULL, canary_percent = 0,
                    active_config_hash = ?, updated_at = ?
                WHERE hub_key = ? AND active_version = ?
                """,
                (target_version, target_hash, now, HUB_KEY, expected_version),
            )
            if res.rowcount != 1:
                raise EditionCommitError("STALE_VERSION_CONFLICT", "Concurrent rollback update detected")

        invalidated = self._broadcast_invalidation(target_hash)
        return EditionHistoryEntry(
            action=f"ROLLBACK:{notes}" if notes else "ROLLBACK",
            active_version=target_version,
            canary_version=None,
            canary_percent=0,
            config_hash=target_hash,
            invalidated_modules=invalidated,
        )

    def route_request(self, operator_id: str) -> RolloutRouteDecision:
        with self._storage.read_session() as conn:
            ptr = conn.execute(
                """
                SELECT active_version, canary_version, canary_percent
                FROM rollout_pointer WHERE hub_key = ?
                """,
                (HUB_KEY,),
            ).fetchone()
        if ptr is None:
            raise EditionCommitError("HUB_UNINITIALIZED", "Rollout pointer missing")

        active_ver = int(ptr["active_version"])
        canary_ver = int(ptr["canary_version"]) if ptr["canary_version"] is not None else None
        canary_pct = int(ptr["canary_percent"])

        digest = hashlib.sha256(f"{self._canary_salt}:{operator_id}".encode("utf-8")).hexdigest()
        bucket = int(digest[:8], 16) % 100

        if canary_ver is not None and canary_pct > 0 and bucket < canary_pct:
            lane = "canary"
            selected = self.get_edition(canary_ver)
        else:
            lane = "stable"
            selected = self.get_edition(active_ver)

        return RolloutRouteDecision(
            operator_id=operator_id,
            lane=lane,
            bucket_0_to_99=bucket,
            selected_version=selected.version_num,
            active_version=active_ver,
            canary_version=canary_ver,
            canary_percent=canary_pct,
            config_hash=selected.config_hash,
            lexicon_data=selected.lexicon_data,
            policy_data=selected.policy_data,
            degraded_storage=self._storage.diagnostics().is_degraded,
        )
