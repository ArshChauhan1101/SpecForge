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
ENV_FILE = PROJECT_ROOT / ".env"


# ---------------------------------------------------------------- runtime lookups
# The window resolves these on every call (not at import), so env overrides always apply.

def data_dirs() -> tuple[Path, Path, Path]:
    """(repos_dir, runs_dir, db_path) under SPECFORGE_DATA_DIR (default: ./data)."""
    data = Path(os.environ.get("SPECFORGE_DATA_DIR", PROJECT_ROOT / "data"))
    return data / "repos", data / "runs", data / "specforge.db"


def claude_bin() -> str:
    return os.environ.get("SPECFORGE_CLAUDE_BIN") or shutil.which("claude") or "claude"


def github_token(env_file: Path = ENV_FILE) -> str | None:
    """Optional token for private repos: $GITHUB_TOKEN if set (even empty), else the GITHUB_TOKEN line of .env.

    Only that one key is extracted; no other value in .env is kept or used.
    """
    if "GITHUB_TOKEN" in os.environ:
        return os.environ["GITHUB_TOKEN"].strip() or None
    try:
        lines = env_file.read_text().splitlines() if env_file.is_file() else []
    except OSError:
        return None
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key.strip().removeprefix("export ").strip() == "GITHUB_TOKEN":
            return value.strip().strip("'\"") or None
    return None
