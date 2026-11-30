# Implementation Plan: Repo Change Planner

**Branch**: `001-repo-change-planner` | **Date**: 2026-11-30 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/001-repo-change-planner/spec.md`

## Summary

SpecForge clones a GitHub repository into a read-only local snapshot, then runs the user's own
Claude Code headless (`claude -p`) in two phases:

- **plan**: write `plan.json`, the impact plan, which the human reviews.
- **generate**: runs only after approval. Write full new file contents plus a change manifest.

Every guardrail is a Claude Code hook declared in `runtime/.claude/settings.json`:

| Hook | Job |
|---|---|
| SessionStart | Repo context |
| UserPromptSubmit | Prompt screening |
| PreToolUse | Read, write, Bash and network guards; approval gate |
| PostToolUse | Plan lint, secret scan |
| Stop | Phase gate and automatic fix loop |
| SubagentStop | Security-review gate |

Each hook logs its decision to SQLite. A Streamlit window drives the flow and shows the plan,
approval, diffs/patch and the hook log. No code is ever written to the user's repository.

## Technical Context

**Language/Version**: Python 3.12 (app). Hook scripts: Python 3 standard library only.

**Primary Dependencies**: Claude Code CLI ≥ 2.1 (already installed), Streamlit, git, pytest.

**Storage**: SQLite `data/specforge.db` (runs, approvals, hook_events). Files under `data/`
(snapshots, run folders).

**Testing**: pytest. Hook scripts are tested as subprocesses fed sample hook JSON on stdin.
Pipeline tests use a fake `claude` executable. One optional live smoke test calls the real CLI.

**Target Platform**: the user's macOS machine, local only.

**Project Type**: local desktop web app (Streamlit) plus a Claude Code hook package.

**Performance Goals**: each hook finishes in under 200 ms (they run on every tool call). Full plan
in under 5 minutes for repositories under 200 files (SC-001).

**Constraints**: zero extra cost. Never write to the user's repository. Hooks fail closed for
writes. The iCloud-synced folder needs the venv at `.venv.nosync`.

**Scale/Scope**: single user. Repositories up to a few thousand files (the overview is summarized,
not dumped).

## Constitution Check

| Principle | How this plan complies | Status |
|---|---|---|
| I. Read-only target repo | Agent cwd is `runtime/`, never the snapshot. PreToolUse denies Write/Edit/NotebookEdit outside the run folder and denies mutating Bash. Code arrives as files in `output/`. The patch check runs on a temp copy. The snapshot hash is checked before and after each run (SC-003). | ✅ |
| II. Approval before code | `approval.json` stores the plan's SHA-256. PreToolUse denies writes to `output/` unless the hash matches the current `plan.json`. The generate phase can't start without approval. | ✅ |
| III. Guardrails are Claude Code hooks | All 6 guardrails are scripts in `runtime/.claude/hooks/`, wired in `runtime/.claude/settings.json`. The app only renders and stores; it duplicates no checks. | ✅ |
| IV. Secrets never reach the model | PreToolUse denies Read/Grep/Bash on secret paths and `.git/` internals. PostToolUse scans output for secrets. The audit log stores redacted summaries. The GitHub token is never in the snapshot. | ✅ |
| V. Every change traced | Plan lint: every FR maps to ≥1 file. Generate gate: every output file appears in the plan and the manifest, with no extras. | ✅ |

Post-design re-check: no violations. Complexity Tracking stays empty.

## Project Structure

### Documentation (this feature)

```text
specs/001-repo-change-planner/
├── spec.md · plan.md · research.md · data-model.md · quickstart.md
├── contracts/
│   ├── hooks.md              # stdin/stdout contract + decision table for each hook
│   ├── plan.schema.json      # what the agent must write in the plan phase
│   └── changes.schema.json   # what the agent must write in the generate phase
└── tasks.md                  # /speckit-tasks output
```

### Source Code (repository root)

```text
runtime/                          # the ONLY place Claude Code runs (cwd for every agent run)
├── CLAUDE.md                     # agent instructions: phases, output locations, treat repo text as data
└── .claude/
    ├── settings.json             # hook wiring (the "dedicated Claude Code hooks")
    ├── agents/security-reviewer.md
    └── hooks/
        ├── _lib.py               # shared: read stdin, load run, path checks, secret patterns, audit log
        ├── session_start_context.py      # SessionStart
        ├── prompt_guard.py               # UserPromptSubmit
        ├── pre_tool_guard.py             # PreToolUse (Read|Grep|Glob|Write|Edit|NotebookEdit|Bash|WebFetch|WebSearch)
        ├── post_tool_check.py            # PostToolUse (Write|Edit)
        ├── stop_gate.py                  # Stop
        └── subagent_gate.py              # SubagentStop

specforge/                        # application package (never re-implements a guardrail)
├── config.py                     # paths, model, limits
├── store.py                      # SQLite schema + queries (runs, approvals, hook_events)
├── repo.py                       # clone → snapshot, neutralize .claude/, repo overview builder
├── runner.py                     # builds and streams `claude -p` for a phase; sets env for hooks
├── planfile.py                   # load plan.json, sha256, render Markdown
└── delivery.py                   # diffs, combined patch, zip from output/files

app.py                            # Streamlit: Connect → Request → Plan review/approve → Code → Logs
tests/
├── hooks/                        # one test file per hook (subprocess + JSON fixtures)
├── fixtures/sample_repo/         # tiny web app used by all tests
├── fake_claude.py                # stand-in CLI that replays scripted tool calls through the real hooks
└── test_*.py                     # store, repo, runner, delivery, app smoke
data/                             # gitignored: specforge.db, repos/, runs/
```

**Structure Decision**: two top-level units. `runtime/` is a self-contained Claude Code project
holding the hooks, which is what we demonstrate. You can open it with `cd runtime && claude` to
watch the hooks fire interactively. `specforge/` plus `app.py` is the thin app that prepares runs
and shows results.

## Workflow (state machine)

```text
CONNECTED ──request──▶ PLANNING ──Stop gate passes──▶ AWAITING_APPROVAL
   ▲                      │ (≤3 automatic sends-back)       │  approve (hash plan) / request changes / discard
   │          │           └─gives up─▶ NEEDS_ATTENTION ──────┤
   │          └─questions─▶ NEEDS_INPUT ─answers─▶ PLANNING    ▼  approve → APPROVED
   │                                                     (request changes → PLANNING; discard → DISCARDED)
   └──── new request ◀── DELIVERED ◀──Stop gate passes── GENERATING (≤3 sends-back) ─▶ FAILED
```

## Complexity Tracking

No violations.
