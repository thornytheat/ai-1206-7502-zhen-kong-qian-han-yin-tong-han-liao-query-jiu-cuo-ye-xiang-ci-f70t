"""SQLite WAL persistence engine with BEGIN IMMEDIATE locking and memory fallback."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS lexicon_editions (
    edition_id TEXT PRIMARY KEY,
    version_num INTEGER UNIQUE NOT NULL,
    config_hash TEXT NOT NULL,
    lexicon_json TEXT NOT NULL,
    policy_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS rollout_pointer (
    hub_key TEXT PRIMARY KEY,
    active_version INTEGER NOT NULL,
    canary_version INTEGER,
    canary_percent INTEGER NOT NULL DEFAULT 0,
    active_config_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decision_journal (
    seq_no INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id TEXT UNIQUE NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class StorageDiagnostics:
    requested_path: str
    active_path: str
    is_degraded: bool
    fallback_reason: str | None
    wal_enabled: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "requested_path": self.requested_path,
            "active_path": self.active_path,
            "is_degraded": self.is_degraded,
            "fallback_reason": self.fallback_reason,
            "wal_enabled": self.wal_enabled,
        }


class AlloyLedgerStorage:
    """Manages SQLite connections, WAL pragmas, immediate write transactions, and safe fallback."""

    def __init__(self, db_path: str | Path = ":memory:", timeout_sec: float = 5.0) -> None:
        self._requested_path = str(db_path)
        self._timeout_sec = timeout_sec
        self._is_degraded = False
        self._fallback_reason: str | None = None
        self._wal_enabled = False
        self._memory_conn: sqlite3.Connection | None = None
        self._active_path = self._requested_path
        self._bootstrap()

    def _open_connection(self, target: str) -> sqlite3.Connection:
        conn = sqlite3.connect(
            target,
            timeout=self._timeout_sec,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    def _bootstrap(self) -> None:
        if self._requested_path == ":memory:":
            self._memory_conn = self._open_connection(":memory:")
            self._memory_conn.executescript(SCHEMA_DDL)
            return

        target_path = Path(self._requested_path)
        try:
            parent = target_path.parent
            if parent.exists() and not parent.is_dir():
                raise OSError(f"Parent path is a regular file: {parent}")
            parent.mkdir(parents=True, exist_ok=True)
            if not os.access(parent, os.W_OK):
                raise PermissionError(f"Parent directory is not writable: {parent}")
            conn = self._open_connection(str(target_path))
            try:
                mode_row = conn.execute("PRAGMA journal_mode = WAL;").fetchone()
                self._wal_enabled = bool(mode_row and str(mode_row[0]).lower() == "wal")
                conn.executescript(SCHEMA_DDL)
            finally:
                conn.close()
        except (OSError, sqlite3.Error) as exc:
            self._is_degraded = True
            self._fallback_reason = f"PATH_UNWRITABLE:{type(exc).__name__}"
            self._active_path = ":memory:"
            self._wal_enabled = False
            self._memory_conn = self._open_connection(":memory:")
            self._memory_conn.executescript(SCHEMA_DDL)

    def diagnostics(self) -> StorageDiagnostics:
        return StorageDiagnostics(
            requested_path=self._requested_path,
            active_path=self._active_path,
            is_degraded=self._is_degraded,
            fallback_reason=self._fallback_reason,
            wal_enabled=self._wal_enabled,
        )

    @contextmanager
    def read_session(self) -> Iterator[sqlite3.Connection]:
        if self._memory_conn is not None:
            yield self._memory_conn
            return
        conn = self._open_connection(self._active_path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def immediate_write(self) -> Iterator[sqlite3.Connection]:
        if self._memory_conn is not None:
            self._memory_conn.execute("BEGIN IMMEDIATE;")
            try:
                yield self._memory_conn
                self._memory_conn.execute("COMMIT;")
            except Exception:
                self._memory_conn.execute("ROLLBACK;")
                raise
            return

        conn = self._open_connection(self._active_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def close(self) -> None:
        if self._memory_conn is not None:
            self._memory_conn.close()
            self._memory_conn = None
