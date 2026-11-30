#!/usr/bin/env python3
"""H6 — SubagentStop gate for the security-reviewer subagent.

The reviewer cannot finish until its report covers data-leak risks, authentication/authorization,
input validation and secrets, each with a severity. Max MAX_GATE_BLOCKS send-backs per run.
"""

from __future__ import annotations

import _lib
from _lib import MAX_GATE_BLOCKS, Ctx, block, passed
from _plan_rules import check_security_report

GATED_AGENT = "security-reviewer"


def check(ctx: Ctx) -> _lib.Outcome:
    if ctx.inp.get("agent_type") != GATED_AGENT:
        return passed(f"agent {ctx.inp.get('agent_type')!r} not gated")
    issues = check_security_report(ctx.inp.get("last_assistant_message") or "")
    if not issues:
        return passed("security report complete")
    if ctx.run:
        blocks = ctx.run.setdefault("gate_blocks", {})
        used = int(blocks.get("security_review", 0))
        if used >= MAX_GATE_BLOCKS:
            return passed(f"gave up after {used} send-backs ({len(issues)} issues left)")
        blocks["security_review"] = used + 1
        ctx.save_run()
    elif ctx.inp.get("stop_hook_active"):
        return passed("no run; already continued once")
    return block("Your security report is incomplete. Use these Markdown headings — '## Data leak risks', "
                 "'## Authentication & authorization', '## Input validation', '## Secrets' — and give every "
                 "finding a 'Severity: low|medium|high|critical' (or 'Severity: none'). Missing:\n"
                 + "\n".join(f"- {i}" for i in issues))


if __name__ == "__main__":
    _lib.main("SubagentStop", check, fail_closed=False)
