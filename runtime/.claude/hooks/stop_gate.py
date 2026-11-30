#!/usr/bin/env python3
"""H5 — Stop gate: Claude cannot finish a phase until its deliverable is complete.

Blocking (decision: block) feeds the remaining problems back as Claude's next instruction — this
IS the automatic fix loop. Each phase gets at most MAX_GATE_BLOCKS send-backs (default 3); after
that the stop is allowed and the run is flagged for a human (NEEDS_ATTENTION / FAILED).
Claude Code additionally caps consecutive stop-hook continuations at 8.
"""

from __future__ import annotations

import json

import _lib
from _lib import MAX_GATE_BLOCKS, Ctx, approval_valid, block, passed, sha256_file
from _plan_rules import check_security_report, validate_generation, validate_plan


def numbered(items: list[str]) -> str:
    return "\n".join(f"{i}. {x}" for i, x in enumerate(items, 1))


def gate(ctx: Ctx, phase: str, issues: list[str], ok_status: str, giveup_status: str) -> _lib.Outcome:
    run = ctx.run
    assert run is not None
    blocks = run.setdefault("gate_blocks", {})
    if not issues:
        run["status"], run["gate_issues"] = ok_status, []
        ctx.save_run()
        return passed(f"{phase} deliverable complete → {ok_status}")
    used = int(blocks.get(phase, 0))
    if used >= MAX_GATE_BLOCKS:
        run["status"], run["gate_issues"] = giveup_status, issues
        ctx.save_run()
        return passed(f"gave up after {used} send-backs → {giveup_status} ({len(issues)} issues left)")
    blocks[phase] = used + 1
    ctx.save_run()
    return block(f"SpecForge Stop gate (attempt {used + 1}/{MAX_GATE_BLOCKS}): the {phase} deliverable is not "
                 f"complete yet. Fix these, then finish:\n{numbered(issues)}")


def check_plan_phase(ctx: Ctx) -> _lib.Outcome:
    assert ctx.run_dir is not None and ctx.plan_path is not None
    plan_dir = ctx.run_dir / "plan"
    questions = plan_dir / "questions.json"
    if not ctx.plan_path.is_file() and questions.is_file():
        try:
            qs = json.loads(questions.read_text()).get("questions") or []
        except ValueError:
            qs = []
        if qs:
            ctx.run["status"] = "NEEDS_INPUT"
            ctx.save_run()
            return passed(f"{len(qs)} clarifying question(s) for the user")

    issues: list[str] = []
    if not ctx.plan_path.is_file():
        issues.append(f"Write the impact plan to {ctx.plan_path} (schema in your session context). If the "
                      f"request is too vague, write {questions} as {{\"questions\": [...]}} instead.")
    else:
        try:
            issues += validate_plan(json.loads(ctx.plan_path.read_text()), ctx.snapshot)
        except ValueError as exc:
            issues.append(f"plan.json is not valid JSON ({exc}).")
    review = plan_dir / "security_review.md"
    if not review.is_file():
        issues.append(f"Run the security-reviewer subagent on the planned changes and save its full report to "
                      f"{review}.")
    else:
        issues += [f"security_review.md: {i}" for i in check_security_report(review.read_text())]
    return gate(ctx, "plan", issues, "AWAITING_APPROVAL", "NEEDS_ATTENTION")


def check_generate_phase(ctx: Ctx) -> _lib.Outcome:
    assert ctx.run_dir is not None and ctx.plan_path is not None and ctx.snapshot is not None
    if not approval_valid(ctx):
        # Not something the agent can fix: a human must re-approve. Allow the stop, fail the run.
        ctx.run["status"] = "FAILED"
        ctx.run["gate_issues"] = ["The plan is unapproved or changed after approval; re-approve it."]
        ctx.save_run()
        return passed("approval invalid → FAILED")
    out_dir = ctx.run_dir / "output"
    manifest_path = out_dir / "changes.json"
    try:
        manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else None
    except ValueError as exc:
        return gate(ctx, "generate", [f"changes.json is not valid JSON ({exc})."], "DELIVERED", "FAILED")
    plan = json.loads(ctx.plan_path.read_text())
    issues, patch = validate_generation(plan, manifest, sha256_file(ctx.plan_path) or "", ctx.snapshot, out_dir)
    if not issues:
        (out_dir / "changes.patch").write_text(patch)
    return gate(ctx, "generate", issues, "DELIVERED", "FAILED")


def check(ctx: Ctx) -> _lib.Outcome:
    if not ctx.run:
        return passed("no active run")
    if ctx.phase == "plan":
        return check_plan_phase(ctx)
    if ctx.phase == "generate":
        return check_generate_phase(ctx)
    return passed(f"phase {ctx.phase!r} not gated")


if __name__ == "__main__":
    _lib.main("Stop", check, fail_closed=True)
