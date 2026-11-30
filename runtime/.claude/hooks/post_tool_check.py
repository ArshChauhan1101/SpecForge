#!/usr/bin/env python3
"""H4 — PostToolUse checks.

- After a Write/Edit of plan/plan.json: lint the plan and feed every problem straight back.
- After a Write/Edit under output/: scan the file for secrets.
- After Read/Grep/Bash: if the tool output contains secret-like values, tell Claude not to repeat
  them and to record a 'secrets' risk instead (a backstop for content that slipped past H3).
"""

from __future__ import annotations

import json

import _lib
from _lib import Ctx, block, find_new_secrets, find_secrets, is_inside, passed, resolve
from _plan_rules import validate_plan

EDIT_TOOLS = {"Write", "Edit", "MultiEdit"}
READ_TOOLS = {"Read", "Grep", "Bash", "Glob"}


def numbered(items: list[str]) -> str:
    return "\n".join(f"{i}. {x}" for i, x in enumerate(items, 1))


def check(ctx: Ctx) -> _lib.Outcome:
    tool = ctx.inp.get("tool_name", "")
    ti = ctx.inp.get("tool_input") or {}

    if tool in EDIT_TOOLS and ti.get("file_path"):
        path = resolve(ti["file_path"], ctx.cwd)
        if ctx.plan_path and path == ctx.plan_path.resolve():
            try:
                plan = json.loads(path.read_text())
            except ValueError as exc:
                return block(f"plan.json is not valid JSON ({exc}). Rewrite the whole file as valid JSON.")
            issues = validate_plan(plan, ctx.snapshot)
            if issues:
                return block("SpecForge plan check found problems in plan.json. Fix all of them:\n"
                             + numbered(issues))
            return passed("plan.json valid")
        if ctx.run_dir and is_inside(path, ctx.run_dir / "output") and path.is_file():
            original = None
            files_dir = ctx.run_dir / "output" / "files"
            if ctx.snapshot and is_inside(path, files_dir):
                twin = ctx.snapshot / path.relative_to(files_dir)
                original = twin.read_text(errors="replace") if twin.is_file() else None
            kinds = find_new_secrets(path.read_text(errors="replace"), original)
            if kinds:
                return block(f"{path.name} adds secret-like values ({', '.join(kinds)}). Never hard-code "
                             f"secrets: read them from environment variables and list them in .env.example.")
        return passed()

    if tool in READ_TOOLS:
        kinds = find_secrets(json.dumps(ctx.inp.get("tool_response", ""), default=str))
        if kinds:
            return block(f"The {tool} output contained secret-like values ({', '.join(kinds)}). Do not repeat, "
                         f"store or quote them. Record this as a 'secrets' security risk in the plan instead.")
    return passed()


if __name__ == "__main__":
    _lib.main("PostToolUse", check, fail_closed=True)
