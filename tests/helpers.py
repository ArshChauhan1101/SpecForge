"""Shared test data: a valid plan for sample_repo, a valid security review, fake secrets."""

from __future__ import annotations

from typing import Any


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


def fake_secret(kind: str) -> str:
    """Secret-looking strings built at runtime so no secret-like literal is ever committed."""
    return {
        "aws": "AKIA" + "QWERTYUIOPASDFGH",
        "stripe": "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc",
        "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    }[kind]
