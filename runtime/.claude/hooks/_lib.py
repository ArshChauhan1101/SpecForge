"""Shared helpers for SpecForge's Claude Code hooks. Python standard library only.

Every hook script:
  1. reads the hook JSON that Claude Code sends on stdin,
  2. loads the active run from $SPECFORGE_RUN_DIR/run.json (if any),
  3. decides, prints JSON on stdout (or exits 2 when failing closed),
  4. writes exactly one row to the hook_events audit table.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

HOOKS_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = HOOKS_DIR.parents[1]
DEFAULT_DB = RUNTIME_DIR.parent / "data" / "specforge.db"
MAX_GATE_BLOCKS = int(os.environ.get("SPECFORGE_MAX_GATE_BLOCKS", "3"))

# Must stay identical to HOOK_EVENTS_DDL in specforge/store.py (tests enforce this).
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

# --------------------------------------------------------------------------- secrets

SECRET_NAME_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "*credentials*", "*.p12", "*.pfx", "*.keystore", "*.jks", "secrets.*", ".npmrc", ".pypirc",
    ".netrc", ".htpasswd", "*.kdbx",
)
SECRET_NAME_ALLOW = (".env.example", ".env.sample", ".env.template", ".env.dist")

SECRET_VALUE_PATTERNS = (
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b")),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[0-9A-Za-z_\-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[abposr]-[0-9A-Za-z\-]{10,}\b")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("hardcoded_secret", re.compile(
        r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)"
        r"\w*\s*[:=]\s*['\"][^'\"\s]{8,}['\"]")),
)


def is_secret_path(path: str | Path) -> bool:
    """True for secret-bearing file names (and anything inside a .git directory)."""
    p = Path(str(path))
    if ".git" in p.parts:
        return True
    name = p.name.lower()
    if name in SECRET_NAME_ALLOW:
        return False
    return any(fnmatch.fnmatch(name, pat) for pat in SECRET_NAME_PATTERNS)


def find_secrets(text: str) -> list[str]:
    """Kinds of secret-looking values in ``text`` (never the values themselves)."""
    if not text:
        return []
    return sorted({kind for kind, rx in SECRET_VALUE_PATTERNS if rx.search(text)})


def find_new_secrets(new_text: str, old_text: str | None) -> list[str]:
    """Kinds of secret-looking values present in ``new_text`` but not already in ``old_text``.

    Pre-existing secrets in the repository are a plan finding (security_risks), not something the
    generated change introduced, so they must not block delivery.
    """
    old_text = old_text or ""
    kinds = set()
    for kind, rx in SECRET_VALUE_PATTERNS:
        for m in rx.finditer(new_text or ""):
            if m.group(0) not in old_text:
                kinds.add(kind)
    return sorted(kinds)


def redact(text: str) -> str:
    for _, rx in SECRET_VALUE_PATTERNS:
        text = rx.sub("[REDACTED]", text)
    return text


# ----------------------------------------------------------------------------- paths


def resolve(path: str | Path, base: str | Path | None = None) -> Path:
    """Absolute, symlink-resolved path (relative paths resolve against ``base``)."""
    p = Path(os.path.expanduser(str(path)))
    if not p.is_absolute():
        p = Path(base or os.getcwd()) / p
    return p.resolve()


def is_inside(path: Path, root: Path | None) -> bool:
    if root is None:
        return False
    root = root.resolve()
    return path == root or root in path.parents


def inside_any(path: Path, roots: list[Path]) -> bool:
    return any(is_inside(path, r) for r in roots if r is not None)


# --------------------------------------------------------------------------- run state


class Ctx:
    """Everything a hook needs: the stdin payload and the active run (if any)."""

    def __init__(self, inp: dict[str, Any]):
        self.inp = inp
        rd = os.environ.get("SPECFORGE_RUN_DIR")
        self.run_dir: Optional[Path] = Path(rd).resolve() if rd else None
        self.run: Optional[dict[str, Any]] = None
        if self.run_dir and (self.run_dir / "run.json").is_file():
            self.run = json.loads((self.run_dir / "run.json").read_text())
        self.snapshot: Optional[Path] = Path(self.run["snapshot_dir"]).resolve() if self.run else None
        self.phase: Optional[str] = self.run.get("phase") if self.run else None
        self.cwd = Path(inp.get("cwd") or os.getcwd())

    @property
    def run_id(self) -> Optional[str]:
        return self.run.get("run_id") if self.run else None

    @property
    def session_results_dir(self) -> Optional[Path]:
        """Where Claude Code saves THIS session's oversized outputs (e.g. a long SessionStart context).

        transcript_path is ~/.claude/projects/<project>/<session>.jsonl; the outputs live in
        ~/.claude/projects/<project>/<session>/tool-results/. Only this session's folder is readable.
        """
        tp = self.inp.get("transcript_path")
        if not tp or not str(tp).endswith(".jsonl"):
            return None
        return Path(tp).resolve().with_suffix("") / "tool-results"

    @property
    def read_roots(self) -> list[Path]:
        return [r for r in (self.snapshot, self.run_dir, RUNTIME_DIR, self.session_results_dir) if r is not None]

    @property
    def plan_path(self) -> Optional[Path]:
        return self.run_dir / "plan" / "plan.json" if self.run_dir else None

    def save_run(self) -> None:
        assert self.run_dir is not None and self.run is not None
        tmp = self.run_dir / ".run.json.tmp"
        tmp.write_text(json.dumps(self.run, indent=2))
        os.replace(tmp, self.run_dir / "run.json")


def sha256_file(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def approval_valid(ctx: Ctx) -> bool:
    """True only if approval.json exists and matches the CURRENT plan.json byte-for-byte."""
    if not ctx.run_dir or not ctx.plan_path:
        return False
    approval = ctx.run_dir / "approval.json"
    if not approval.is_file():
        return False
    try:
        approved = json.loads(approval.read_text()).get("plan_sha256")
    except (ValueError, OSError):
        return False
    current = sha256_file(ctx.plan_path)
    return bool(approved) and approved == current


# ------------------------------------------------------------------------------ output

Outcome = Tuple[str, str, Optional[dict]]  # (decision, reason, stdout JSON or None)


def deny(reason: str) -> Outcome:
    return "deny", reason, {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                   "permissionDecisionReason": reason}}


def allow() -> Outcome:
    return "allow", "", None


def block(reason: str) -> Outcome:
    return "block", reason, {"decision": "block", "reason": reason}


def context(event: str, text: str, decision: str = "context") -> Outcome:
    return decision, "", {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def passed(reason: str = "") -> Outcome:
    return "pass", reason, None


# ------------------------------------------------------------------------------- audit


def audit(ctx: Optional[Ctx], event: str, decision: str, reason: str, latency_ms: float, summary: str = "") -> None:
    """Append one row to hook_events. Never raises: logging must not break a hook."""
    try:
        db = Path(os.environ.get("SPECFORGE_DB") or DEFAULT_DB)
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db, timeout=5)
        try:
            conn.executescript(HOOK_EVENTS_DDL)
            inp = ctx.inp if ctx else {}
            conn.execute(
                "INSERT INTO hook_events (ts, run_id, session_id, event, tool, decision, reason, latency_ms, summary) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), ctx.run_id if ctx else None, inp.get("session_id"),
                 event, inp.get("tool_name"), decision, redact(reason)[:500], round(latency_ms, 2),
                 redact(summary)[:300]),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"[specforge] audit failed: {exc}", file=sys.stderr)


def summarize_tool_input(inp: dict[str, Any]) -> str:
    ti = inp.get("tool_input") or {}
    for key in ("file_path", "notebook_path", "command", "path", "pattern", "url", "query"):
        if key in ti:
            return f"{key}={ti[key]}"
    if "prompt" in inp:
        return f"prompt[{len(inp['prompt'])} chars]"
    return ""


def main(event: str, handler: Callable[[Ctx], Outcome], fail_closed: bool) -> None:
    """Hook entry point: run ``handler``, print its JSON, audit, and exit with the right code."""
    t0 = time.perf_counter()
    ctx: Optional[Ctx] = None
    try:
        raw = sys.stdin.read()
        ctx = Ctx(json.loads(raw) if raw.strip() else {})
        decision, reason, out = handler(ctx)
    except Exception as exc:  # noqa: BLE001
        msg = f"SpecForge {event} hook error ({type(exc).__name__}: {exc})"
        audit(ctx, event, "error", msg, (time.perf_counter() - t0) * 1000, "")
        if fail_closed:
            print(msg + " — failing closed.", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
    audit(ctx, event, decision, reason, (time.perf_counter() - t0) * 1000, summarize_tool_input(ctx.inp))
    if out is not None:
        print(json.dumps(out))
    sys.exit(0)
