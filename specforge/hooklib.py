"""Access to the hook package's shared rules, so the app never re-implements a guardrail (constitution III).

The hooks are stdlib-only scripts in runtime/.claude/hooks. The app imports their rule modules
(read-only use: validation for display, secret-path checks, hashing). The decisions themselves
are still made by the hooks inside Claude Code.
"""

from __future__ import annotations

import sys

from specforge.config import HOOKS_DIR

if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))

import _lib as lib  # noqa: E402
import _plan_rules as plan_rules  # noqa: E402

__all__ = ["lib", "plan_rules"]
