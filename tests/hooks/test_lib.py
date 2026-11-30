"""T008 — shared hook library: path containment, secret detection, plan hash, redaction."""

from __future__ import annotations

import sqlite3

import _lib
import pytest
from conftest import fake_secret


def test_is_inside_and_escape(sb):
    assert _lib.is_inside(_lib.resolve("app.py", sb.snapshot), sb.snapshot)
    assert not _lib.is_inside(_lib.resolve("../../../etc/passwd", sb.snapshot), sb.snapshot)
    assert not _lib.is_inside(_lib.resolve("/etc/passwd"), sb.snapshot)
    assert _lib.is_inside(sb.snapshot, sb.snapshot)


def test_symlink_escape_is_detected(sb, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    (sb.snapshot / "link.txt").symlink_to(outside)
    assert not _lib.is_inside(_lib.resolve(sb.snapshot / "link.txt"), sb.snapshot)


@pytest.mark.parametrize("name", [".env", ".env.production", "server.pem", "id_rsa", "id_ed25519.pub",
                                  "aws_credentials.json", "secrets.yaml", ".npmrc", "prod.key", "repo/.git/config"])
def test_secret_paths(name):
    assert _lib.is_secret_path(name)


@pytest.mark.parametrize("name", [".env.example", ".env.sample", "app.py", "README.md", "keyboard.js",
                                  "templates/login.html"])
def test_non_secret_paths(name):
    assert not _lib.is_secret_path(name)


def test_find_secrets_reports_kinds_not_values():
    text = f"aws={fake_secret('aws')} stripe={fake_secret('stripe')} gh={fake_secret('github')}"
    assert _lib.find_secrets(text) == ["aws_access_key", "github_token", "stripe_key"]
    assert _lib.find_secrets('API_KEY = "abcd1234efgh5678"') == ["hardcoded_secret"]
    assert _lib.find_secrets("password = request.form['password']") == []
    assert _lib.find_secrets("") == []


def test_redact():
    out = _lib.redact(f"token {fake_secret('github')} end")
    assert fake_secret("github") not in out and "[REDACTED]" in out


def test_approval_valid_tracks_plan_bytes(sb, monkeypatch):
    monkeypatch.setenv("SPECFORGE_RUN_DIR", str(sb.run_dir))
    sb.write_plan()
    assert not _lib.approval_valid(_lib.Ctx({}))
    sb.approve()
    assert _lib.approval_valid(_lib.Ctx({}))
    plan = sb.run_dir / "plan" / "plan.json"
    plan.write_text(plan.read_text() + " ")  # any edit after approval invalidates it
    assert not _lib.approval_valid(_lib.Ctx({}))


def test_ddl_matches_app_store():
    from specforge.store import HOOK_EVENTS_DDL

    assert HOOK_EVENTS_DDL.strip() == _lib.HOOK_EVENTS_DDL.strip()


def test_audit_never_raises(sb, monkeypatch):
    monkeypatch.setenv("SPECFORGE_DB", str(sb.db))
    _lib.audit(None, "PreToolUse", "deny", f"leak {fake_secret('aws')}", 1.2, "x")
    row = sqlite3.connect(sb.db).execute("SELECT reason FROM hook_events").fetchone()
    assert fake_secret("aws") not in row[0]
    monkeypatch.setenv("SPECFORGE_DB", "/proc/definitely/not/writable/db.sqlite")
    _lib.audit(None, "PreToolUse", "deny", "x", 1.0)  # must not raise


def test_find_new_secrets_ignores_preexisting():
    old = 'secret = "already-here-123"'
    assert _lib.find_new_secrets(old + "\nx = 1", old) == []
    assert _lib.find_new_secrets(old + '\napi_key = "brand-new-456"', old) == ["hardcoded_secret"]
