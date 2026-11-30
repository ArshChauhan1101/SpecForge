"""Central paths and limits for the SpecForge app (the hooks have their own stdlib-only copy)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = PROJECT_ROOT / "runtime"            # the ONLY cwd Claude Code ever runs in
HOOKS_DIR = RUNTIME_DIR / ".claude" / "hooks"
DATA_DIR = Path(os.environ.get("SPECFORGE_DATA_DIR", PROJECT_ROOT / "data"))
REPOS_DIR = DATA_DIR / "repos"
RUNS_DIR = DATA_DIR / "runs"
DB_PATH = DATA_DIR / "specforge.db"

CLAUDE_BIN = os.environ.get("SPECFORGE_CLAUDE_BIN") or shutil.which("claude") or "claude"
MODEL = os.environ.get("SPECFORGE_MODEL") or None  # None → your Claude Code default model
MAX_GATE_BLOCKS = 3                               # Stop-gate send-backs per phase (FR-008/FR-013)
