"""T034: hook-log queries (FR-019, FR-021, SC-005)."""

from __future__ import annotations

import pytest

from specforge.store import DECISION_LABELS, Store

ROWS = [  # (run_id, event, tool, decision, reason, latency_ms)
    ("r1", "SessionStart", None, "context", "", 40.0),
    ("r1", "UserPromptSubmit", None, "context", "", 30.0),
    ("r1", "PreToolUse", "Read", "allow", "", 50.0),
    ("r1", "PreToolUse", "Read", "deny", "secret file", 52.0),
    ("r1", "PostToolUse", "Write", "block", "impact.ui is missing", 80.0),
    ("r1", "SubagentStop", None, "pass", "security report complete", 20.0),
    ("r1", "Stop", None, "block", "attempt 1/3", 100.0),
    ("r1", "Stop", None, "pass", "AWAITING_APPROVAL", 120.0),
    ("r2", "PreToolUse", "Bash", "deny", "rm blocked", 60.0),
    ("r2", "Stop", None, "error", "crashed", 5.0),
]


@pytest.fixture
def store(tmp_path) -> Store:
    s = Store(tmp_path / "t.db")
    with s.connect() as conn:
        for i, (run, ev, tool, dec, reason, ms) in enumerate(ROWS):
            conn.execute("INSERT INTO hook_events (ts, run_id, session_id, event, tool, decision, reason, latency_ms, "
                         "summary) VALUES (?,?,?,?,?,?,?,?,?)",
                         (f"2026-11-30T00:00:{i:02d}", run, "s", ev, tool, dec, reason, ms, f"row {i}"))
    return s


def test_events_per_run_in_order(store):
    rows = store.list_events(run_id="r1")
    assert [r["event"] for r in rows] == [r[1] for r in ROWS if r[0] == "r1"]
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)


def test_filters(store):
    assert {r["run_id"] for r in store.list_events(decisions=["deny"])} == {"r1", "r2"}
    assert [r["decision"] for r in store.list_events(run_id="r1", events=["Stop"])] == ["block", "pass"]
    assert [r["tool"] for r in store.list_events(tools=["Bash"])] == ["Bash"]
    assert store.list_events(run_id="r1", events=["PreToolUse"], decisions=["deny"])[0]["reason"] == "secret file"
    assert store.list_events(run_id="nope") == []
    assert len(store.list_events(limit=3)) == 3


def test_run_stats(store):
    s = store.run_stats("r1")
    assert s["total"] == 8
    assert s["blocked"] == 1            # PreToolUse deny
    assert s["sent_back"] == 2          # PostToolUse block + Stop block
    assert s["errors"] == 0
    assert s["total_ms"] == pytest.approx(492.0) and s["avg_ms"] == pytest.approx(61.5) and s["max_ms"] == 120.0
    assert store.run_stats("r2")["errors"] == 1
    assert store.run_stats("nope")["total"] == 0


def test_counts_by_event_and_decision(store):
    counts = {(c["event"], c["decision"]): c["n"] for c in store.event_counts("r1")}
    assert counts[("Stop", "block")] == 1 and counts[("Stop", "pass")] == 1
    assert counts[("PreToolUse", "allow")] == 1 and counts[("PreToolUse", "deny")] == 1
    assert sum(counts.values()) == 8
    assert sum(c["n"] for c in store.event_counts()) == len(ROWS)


def test_latency_by_hook(store):
    lat = {r["event"]: r for r in store.latency_by_event("r1")}
    assert lat["Stop"]["n"] == 2 and lat["Stop"]["avg_ms"] == pytest.approx(110.0)
    assert lat["PreToolUse"]["max_ms"] == 52.0


def test_runs_with_events(store):
    runs = {r["run_id"]: r for r in store.runs_with_events()}
    assert runs["r1"]["n"] == 8 and runs["r2"]["n"] == 2
    assert runs["r1"]["first_ts"] < runs["r1"]["last_ts"]


def test_decision_labels_cover_every_decision():
    assert set(DECISION_LABELS) == {"allow", "deny", "block", "pass", "context", "error"}
