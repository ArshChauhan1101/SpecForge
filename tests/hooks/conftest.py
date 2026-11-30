"""Hook test harness: run each hook as a real subprocess, exactly as Claude Code does."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOKS_DIR = ROOT / "runtime" / ".claude" / "hooks"
SAMPLE_REPO = ROOT / "tests" / "fixtures" / "sample_repo"
COMMIT = "a" * 40

sys.path.insert(0, str(HOOKS_DIR))  # so tests can import _lib / _plan_rules directly


@dataclass
class HookResult:
    code: int
    out: dict | None
    stdout: str
    stderr: str

    @property
    def denied(self) -> bool:
        return bool(self.out) and self.out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

    @property
    def blocked(self) -> bool:
        return bool(self.out) and self.out.get("decision") == "block"

    @property
    def reason(self) -> str:
        if not self.out:
            return self.stderr
        hso = self.out.get("hookSpecificOutput", {})
        return self.out.get("reason") or hso.get("permissionDecisionReason") or hso.get("additionalContext", "")


def valid_plan() -> dict[str, Any]:
    """A plan for sample_repo that satisfies every rule in data-model.md."""
    return {
        "title": "Remember-me checkbox on login",
        "summary": "Add an optional 'remember me' checkbox that keeps users signed in for 30 days.",
        "request": "Add a remember me checkbox to the login page",
        "assumptions": ["Flask's permanent session cookie is acceptable for persistence."],
        "open_questions": [],
        "requirements": [
            {"id": "FR-01", "text": "Login form shows an unchecked 'Remember me' checkbox."},
            {"id": "FR-02", "text": "When checked, the session lasts the configured number of days."},
        ],
        "impacted_files": [
            {"path": "templates/login.html", "change": "modify", "location": "<form id='login-form'>",
             "reason": "Add the checkbox input", "requirement_ids": ["FR-01"]},
            {"path": "app.py", "change": "modify", "location": "login() POST branch",
             "reason": "Set session.permanent and lifetime", "requirement_ids": ["FR-02"]},
            {"path": "tests/test_remember_me.py", "change": "create", "location": "new file",
             "reason": "Tests for both requirements", "requirement_ids": ["FR-01", "FR-02"]},
        ],
        "impact": {
            "ui": {"summary": "One new checkbox under the password field.", "details": []},
            "frontend": {"summary": "No JavaScript change needed.", "details": ["app.js untouched"]},
            "backend": {"summary": "login() sets a permanent session when requested.", "details": []},
            "database": {"summary": "No impact: sessions are cookie-based.", "details": []},
        },
        "new_variables": [{"name": "REMEMBER_ME_DAYS", "type": "int", "scope": "app config",
                           "defined_in": "app.py", "purpose": "Session lifetime when remembered"}],
        "dynamic_values": [{"value": "30", "currently": "not present", "recommendation": "env",
                            "name": "REMEMBER_ME_DAYS"}],
        "security_risks": [
            {"id": "SR-01", "category": "secrets", "description": "app.secret_key is hard-coded.",
             "severity": "high", "mitigation": "Load SECRET_KEY from the environment."},
            {"id": "SR-02", "category": "authn", "description": "Long-lived sessions on shared devices.",
             "severity": "medium", "mitigation": "Default unchecked; set Secure/HttpOnly/SameSite cookies."},
        ],
        "tests": [
            {"requirement_id": "FR-01", "description": "GET /login renders the checkbox",
             "file": "tests/test_remember_me.py"},
            {"requirement_id": "FR-02", "description": "POST with remember=on sets a permanent session",
             "file": "tests/test_remember_me.py"},
        ],
        "rollout": {"steps": ["Deploy", "Set REMEMBER_ME_DAYS"], "rollback": "Revert the commit; sessions expire."},
    }


VALID_SECURITY_REVIEW = """# Security review
## Data leak risks
- No new data exposed in responses. Severity: low
## Authentication & authorization
- Long-lived sessions on shared computers. Severity: medium
## Input validation
- Checkbox value is a boolean; ignore anything else. Severity: low
## Secrets
- app.secret_key is hard-coded in app.py. Severity: high
"""


class Sandbox:
    """A temp data dir with a snapshot of sample_repo and one run folder, wired via env vars."""

    def __init__(self, tmp: Path):
        self.data = tmp / "data"
        self.snapshot = self.data / "repos" / "sample" / COMMIT
        shutil.copytree(SAMPLE_REPO, self.snapshot)
        self.run_dir = self.data / "runs" / "run1"
        (self.run_dir / "plan").mkdir(parents=True)
        (self.run_dir / "output" / "files").mkdir(parents=True)
        self.db = self.data / "specforge.db"
        self.run = {"run_id": "run1", "repo_url": "https://github.com/example/sample", "commit": COMMIT,
                    "snapshot_dir": str(self.snapshot), "request": "Add remember me", "phase": "plan",
                    "status": "PLANNING", "gate_blocks": {"plan": 0, "generate": 0, "security_review": 0}}
        self.save()

    # --------------------------------------------------------------- state
    def save(self) -> None:
        (self.run_dir / "run.json").write_text(json.dumps(self.run, indent=2))

    def load(self) -> dict:
        return json.loads((self.run_dir / "run.json").read_text())

    def set_phase(self, phase: str) -> None:
        self.run["phase"] = phase
        self.save()

    def write_plan(self, plan: dict | None = None, review: str | None = VALID_SECURITY_REVIEW) -> Path:
        p = self.run_dir / "plan" / "plan.json"
        p.write_text(json.dumps(plan if plan is not None else valid_plan(), indent=2))
        if review is not None:
            (self.run_dir / "plan" / "security_review.md").write_text(review)
        return p

    def approve(self) -> str:
        import hashlib

        sha = hashlib.sha256((self.run_dir / "plan" / "plan.json").read_bytes()).hexdigest()
        (self.run_dir / "approval.json").write_text(json.dumps({"plan_sha256": sha, "approved_at": "now",
                                                                "approved_by": "local-user", "edited": False}))
        return sha

    def env(self, with_run: bool = True) -> dict[str, str]:
        import os

        env = {k: v for k, v in os.environ.items() if not k.startswith("SPECFORGE_")}
        env["SPECFORGE_DB"] = str(self.db)
        if with_run:
            env["SPECFORGE_RUN_DIR"] = str(self.run_dir)
        return env

    # ----------------------------------------------------------------- run
    def hook(self, script: str, payload: dict[str, Any], with_run: bool = True) -> HookResult:
        base = {"session_id": "sess1", "transcript_path": "/dev/null", "cwd": str(ROOT / "runtime"),
                "permission_mode": "acceptEdits"}
        proc = subprocess.run([sys.executable, str(HOOKS_DIR / script)], input=json.dumps({**base, **payload}),
                              capture_output=True, text=True, env=self.env(with_run), timeout=60)
        out = None
        if proc.stdout.strip():
            out = json.loads(proc.stdout)
        return HookResult(proc.returncode, out, proc.stdout, proc.stderr)

    def tool(self, tool_name: str, **tool_input: Any) -> HookResult:
        return self.hook("pre_tool_guard.py", {"hook_event_name": "PreToolUse", "tool_name": tool_name,
                                               "tool_input": tool_input, "tool_use_id": "t1"})

    def events(self) -> list[dict]:
        if not self.db.exists():
            return []
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM hook_events ORDER BY id")]
        finally:
            conn.close()


@pytest.fixture
def sb(tmp_path) -> Sandbox:
    return Sandbox(tmp_path)


def fake_secret(kind: str) -> str:
    """Secret-looking strings built at runtime so no secret-like literal is ever committed."""
    return {
        "aws": "AKIA" + "QWERTYUIOPASDFGH",
        "stripe": "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc",
        "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    }[kind]
