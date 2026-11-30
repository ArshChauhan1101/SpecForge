"""SQLite persistence: runs, approvals and the hook audit log (written by the hooks themselves)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from specforge.config import DB_PATH

# Must stay identical to HOOK_EVENTS_DDL in runtime/.claude/hooks/_lib.py (tests enforce this).
HOOK_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS hook_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  run_id TEXT,
  session_id TEXT,
  event TEXT NOT NULL,
  tool TEXT,
  decision TEXT NOT NULL,
  reason TEXT,
  latency_ms REAL NOT NULL,
  summary TEXT
);
CREATE INDEX IF NOT EXISTS idx_hook_events_run ON hook_events(run_id, id);
"""

SCHEMA = HOOK_EVENTS_DDL + """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  repo_url TEXT NOT NULL,
  commit_sha TEXT NOT NULL,
  request TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  plan_sha256 TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  edited INTEGER NOT NULL DEFAULT 0
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---------------------------------------------------------------- runs
    def upsert_run(self, run: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO runs (run_id, repo_url, commit_sha, request, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET status=excluded.status, "
                "updated_at=excluded.updated_at",
                (run["run_id"], run["repo_url"], run["commit"], run["request"], run["status"], now(), now()),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ----------------------------------------------------------- approvals
    def add_approval(self, run_id: str, plan_sha256: str, edited: bool) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO approvals (run_id, plan_sha256, approved_at, edited) VALUES (?,?,?,?)",
                         (run_id, plan_sha256, now(), int(edited)))

    # -------------------------------------------------------------- events
    def list_events(self, run_id: str | None = None, events: list[str] | None = None,
                    decisions: list[str] | None = None, limit: int = 2000) -> list[dict[str, Any]]:
        clauses, params = [], []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if events:
            clauses.append(f"event IN ({','.join('?' * len(events))})")
            params += events
        if decisions:
            clauses.append(f"decision IN ({','.join('?' * len(decisions))})")
            params += decisions
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(f"SELECT * FROM hook_events {where} ORDER BY id LIMIT ?", (*params, limit)).fetchall()
        return [dict(r) for r in rows]
