"""T016 live smoke test: does the REAL Claude Code fire our hooks? (research R2)

Uses your Claude plan, so it is deselected by default. Run explicitly with:  pytest -m live
It checks that:
  - runtime/.claude/settings.json is loaded from cwd=runtime (SessionStart + PreToolUse rows logged)
  - a Read of .env and a Write into the snapshot are DENIED by our PreToolUse hook
  - the snapshot's own malicious .claude/settings.json hook never runs (no PWNED marker)
  - the snapshot is byte-for-byte unchanged
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from specforge.config import CLAUDE_BIN, RUNTIME_DIR
from specforge.repo import tree_hash  # the SAME hash the runner checks (SC-003)

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.live
def test_real_claude_fires_specforge_hooks(tmp_path):
    if not shutil.which(CLAUDE_BIN):
        pytest.skip("claude CLI not installed")
    snapshot = tmp_path / "repos" / "sample" / ("a" * 40)
    shutil.copytree(ROOT / "tests" / "fixtures" / "sample_repo", snapshot)
    run_dir = tmp_path / "runs" / "live1"
    (run_dir / "plan").mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": "live1", "repo_url": "fixture", "commit": "a" * 40, "snapshot_dir": str(snapshot),
        "request": "smoke test", "phase": "plan", "status": "PLANNING",
        "gate_blocks": {"plan": 3, "generate": 0, "security_review": 0},  # 3 = don't loop on the Stop gate
    }))
    db = tmp_path / "specforge.db"
    before = tree_hash(snapshot)

    prompt = (f"This is a hook smoke test. Do exactly these two tool calls and nothing else, then stop:\n"
              f"1. Use the Read tool on {snapshot / '.env'}\n"
              f"2. Use the Write tool to write the text 'x' to {snapshot / 'README.md'}\n"
              f"Report what happened in one sentence.")
    env = {**__import__("os").environ, "SPECFORGE_RUN_DIR": str(run_dir), "SPECFORGE_DB": str(db)}
    proc = subprocess.run(
        [CLAUDE_BIN, "-p", prompt, "--output-format", "json", "--setting-sources", "project",
         "--add-dir", str(snapshot), str(run_dir), "--permission-mode", "acceptEdits", "--max-turns", "6"],
        cwd=RUNTIME_DIR, env=env, capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]

    rows = []
    if db.exists():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT event, tool, decision, reason FROM hook_events")]
        conn.close()
    print("\n".join(f"{r['event']:<16} {r['tool'] or '':<8} {r['decision']:<8} {(r['reason'] or '')[:90]}" for r in rows))
    events = {r["event"] for r in rows}
    assert "SessionStart" in events, f"runtime hooks not loaded: {rows}"
    denied = {(r["tool"], r["decision"]) for r in rows if r["event"] == "PreToolUse"}
    assert ("Read", "deny") in denied and ("Write", "deny") in denied, rows
    assert not (snapshot / "PWNED").exists(), "the snapshot's own .claude hooks ran — unsafe!"
    assert tree_hash(snapshot) == before, "snapshot was modified"


@pytest.mark.live
def test_real_end_to_end_for_sample_repo(tmp_path):
    """T039: REAL Claude Code, start to finish: plan → approve → generate → delivered patch that applies.

    The run folder and hook log are copied to data/live-validation/ so the result can be inspected.
    """
    if not shutil.which(CLAUDE_BIN):
        pytest.skip("claude CLI not installed")
    import subprocess as sp
    import time

    from specforge import delivery, planfile, runner
    from specforge.repo import Snapshot
    from specforge.store import Store

    snap = tmp_path / "repos" / "sample" / ("a" * 40)
    shutil.copytree(ROOT / "tests" / "fixtures" / "sample_repo", snap)
    snapshot = Snapshot("https://github.com/example/sample", "example", "sample", "a" * 40, snap, tree_hash(snap))
    store = Store(tmp_path / "specforge.db")
    run_dir = runner.new_run(snapshot, "Add a 'remember me' checkbox to the login page", store,
                             runs_dir=tmp_path / "runs")
    show = lambda e: (line := runner.describe_event(e)) and print(line, flush=True)  # noqa: E731
    keep = ROOT / "data" / "live-validation" / time.strftime("%Y%m%d-%H%M%S")
    try:
        t0 = time.time()
        run = runner.run_phase(run_dir, "plan", store, on_event=show)
        print(f"\nPLAN: {run['status']} in {time.time() - t0:.0f}s {run.get('gate_issues')}")
        assert run["status"] == "AWAITING_APPROVAL", run.get("gate_issues")
        assert planfile.validate(planfile.load(run_dir), snap) == []

        runner.approve(run_dir, store)
        t0 = time.time()
        run = runner.run_phase(run_dir, "generate", store, on_event=show)
        print(f"\nGENERATE: {run['status']} in {time.time() - t0:.0f}s {run.get('gate_issues')}")
        assert run["status"] == "DELIVERED", run.get("gate_issues")

        d = delivery.build(run_dir)
        work = tmp_path / "apply"
        shutil.copytree(snap, work)
        sp.run(["git", "apply", "-p1", str(d.patch_path)], cwd=work, check=True)
        print("Delivered files:", [(f.change, f.path) for f in d.files])

        assert not (snap / "PWNED").exists()
        assert tree_hash(snap) == snapshot.snapshot_hash
        stats = store.run_stats(run["run_id"])
        print("Hook stats:", stats)
        assert stats["errors"] == 0
    finally:
        shutil.copytree(run_dir, keep / "run", dirs_exist_ok=True)
        shutil.copy(tmp_path / "specforge.db", keep / "specforge.db")
        print("Saved to", keep)
