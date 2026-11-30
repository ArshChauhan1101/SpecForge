<!--
Sync Impact Report
- Version change: template → 1.0.0 (initial ratification)
- Principles defined: I. Read-Only Target Repository; II. Human Approval Before Code;
  III. Guardrails Are Claude Code Hooks; IV. Secrets Never Reach the Model; V. Every Change Is Traced
- Added sections: Constraints, Development Workflow, Governance
- Removed sections: none
- Deferred TODOs: none
-->

# SpecForge Constitution

## Core Principles

### I. Read-Only Target Repository (NON-NEGOTIABLE)
SpecForge MUST NOT modify the repository it analyzes. It MUST NOT write or edit files in it, create
branches or commits in it, or push to it. Suggested changes are delivered only as text, patches or
downloads. Any check that applies a patch MUST run on a disposable temporary copy.
Rationale: SpecForge suggests changes. The human decides whether to apply them.

### II. Human Approval Before Code (NON-NEGOTIABLE)
No code output may be produced until a human has approved the plan. The approval MUST be bound to a
hash of the approved plan, so a plan edited after approval invalidates the approval.
Rationale: spec-driven development puts the reviewed spec before the implementation.

### III. Guardrails Are Claude Code Hooks
Every guardrail, automatic check and fix loop MUST be a Claude Code hook declared in
`.claude/settings.json` and fired by Claude Code itself (SessionStart, UserPromptSubmit, PreToolUse,
PostToolUse, Stop, SubagentStop). Application code MUST NOT re-implement a guardrail that a hook
enforces. Each hook MUST be a standalone script that reads the hook JSON on stdin and signals its
decision by exit code or JSON output.
Rationale: an agent cannot skip a hook that the harness fires. That property is what this project
demonstrates.

### IV. Secrets Never Reach the Model
Secret-bearing files (`.env*`, keys, credentials, tokens) in the target repository MUST be blocked
from being read. Generated output MUST be scanned for secrets before delivery. Hook logs MUST NOT
store secret values.
Rationale: a data-leak review tool must not itself leak data.

### V. Every Change Is Traced
Every requirement in a plan MUST map to at least one planned file change. Every generated change
MUST map back to a plan item. Output containing changes outside the approved plan MUST be rejected.
Rationale: reviewers need to know why each line exists.

## Constraints

- Zero extra cost. The agent runtime is the user's existing Claude Code CLI in headless mode
  (`claude -p`). No paid API keys and no paid services.
- Stack: Python 3.12, Streamlit (UI), SQLite (runs, approvals, hook audit log), git (repo access).
- Hook scripts use only the Python standard library, so they run fast and need no dependencies.
- The project folder is iCloud-synced, so the virtual environment lives at `.venv.nosync`
  (`.venv` is a symlink to it).

## Development Workflow

- Features follow Spec Kit: `/speckit-specify` → `/speckit-plan` → `/speckit-tasks` →
  `/speckit-implement`. Specs live in `specs/NNN-feature/`.
- Every task in `tasks.md` references the requirement IDs (FR-xxx) it satisfies.
- Every hook ships with unit tests that feed sample hook JSON on stdin and check the exit code and
  output. Tests MUST run offline without calling Claude.
- Hooks are built and tested before the features that depend on them.

## Governance

This constitution overrides other project conventions. Amendments update this file, bump the
version (MAJOR: principle removed or redefined; MINOR: principle or section added; PATCH: wording)
and record the date. Plans produced by `/speckit-plan` MUST include a Constitution Check against
principles I–V. A violation MUST be justified in the plan's Complexity Tracking table or removed.

**Version**: 1.0.0 | **Ratified**: 2026-11-30 | **Last Amended**: 2026-11-30
