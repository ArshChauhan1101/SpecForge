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


# Plain-language names for hook decisions (shown in the log view).
DECISION_LABELS = {
    "allow": "allowed",
    "deny": "blocked",
    "block": "sent back to fix",
    "pass": "passed",
    "context": "context added",
    "error": "hook error",
}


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
                    decisions: list[str] | None = None, tools: list[str] | None = None,
                    limit: int = 2000) -> list[dict[str, Any]]:
        """Hook decisions in the order they happened, optionally filtered."""
        where, params = self._where(run_id, events=events, decisions=decisions, tools=tools)
        with self.connect() as conn:
            rows = conn.execute(f"SELECT * FROM hook_events {where} ORDER BY id LIMIT ?", (*params, limit)).fetchall()
        return [dict(r) for r in rows]

    def run_stats(self, run_id: str) -> dict[str, Any]:
        """Headline numbers for one run: checks, blocks, send-backs, errors and time spent in hooks."""
        with self.connect() as conn:
            r = conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(decision = 'deny') AS blocked, SUM(decision = 'block') AS sent_back, "
                "SUM(decision = 'error') AS errors, COALESCE(SUM(latency_ms), 0) AS total_ms, "
                "COALESCE(AVG(latency_ms), 0) AS avg_ms, COALESCE(MAX(latency_ms), 0) AS max_ms "
                "FROM hook_events WHERE run_id = ?", (run_id,)).fetchone()
        d = dict(r)
        for k in ("blocked", "sent_back", "errors"):
            d[k] = int(d[k] or 0)
        return d

    def event_counts(self, run_id: str | None = None) -> list[dict[str, Any]]:
        """How many times each hook event produced each decision."""
        where, params = self._where(run_id)
        with self.connect() as conn:
            rows = conn.execute(f"SELECT event, decision, COUNT(*) AS n FROM hook_events {where} "
                                "GROUP BY event, decision ORDER BY event, decision", params).fetchall()
        return [dict(r) for r in rows]

    def latency_by_event(self, run_id: str | None = None) -> list[dict[str, Any]]:
        """Per hook event: number of runs, average and worst latency (plan target: < 200 ms)."""
        where, params = self._where(run_id)
        with self.connect() as conn:
            rows = conn.execute(f"SELECT event, COUNT(*) AS n, AVG(latency_ms) AS avg_ms, MAX(latency_ms) AS max_ms, "
                                f"SUM(latency_ms) AS total_ms FROM hook_events {where} GROUP BY event ORDER BY event",
                                params).fetchall()
        return [dict(r) for r in rows]

    def runs_with_events(self, limit: int = 100) -> list[dict[str, Any]]:
        """Runs that have hook activity, newest first (includes runs started outside the app)."""
        with self.connect() as conn:
            rows = conn.execute("SELECT run_id, COUNT(*) AS n, MIN(ts) AS first_ts, MAX(ts) AS last_ts "
                                "FROM hook_events WHERE run_id IS NOT NULL GROUP BY run_id "
                                "ORDER BY last_ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _where(run_id: str | None, **filters: list[str] | None) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        for column, values in (("event", filters.get("events")), ("decision", filters.get("decisions")),
                               ("tool", filters.get("tools"))):
            if values:
                clauses.append(f"{column} IN ({','.join('?' * len(values))})")
                params += values
        return (f"WHERE {' AND '.join(clauses)}" if clauses else ""), params
