# Research: Repo Change Planner

All decisions below were checked against the installed Claude Code CLI (v2.1.332, `claude --help`)
and the official hooks reference (code.claude.com/docs/en/hooks) on 2026-11-30.

## R1. Agent runtime at zero extra cost

- **Decision**: run the user's installed Claude Code in headless mode:
  `claude -p --output-format stream-json --verbose`.
- **Rationale**: it reuses the existing Claude plan (no API key, nothing extra to pay). Hooks
  declared in settings fire in `-p` mode. `stream-json` lets the UI show progress live.
- **Alternatives**:
  - Claude Agent SDK: needs an API key, so it costs money.
  - Anthropic API directly: paid, and has no Claude Code hooks at all.
  - Gemini: no Claude Code hooks.

## R2. Where the hook configuration lives (avoid two hazards)

- **Decision**: the runtime gets its own folder, `runtime/`, holding `.claude/settings.json`,
  `.claude/hooks/*.py` and `CLAUDE.md`. Every agent run starts with `cwd=runtime/`,
  `--setting-sources project` and `--add-dir <snapshot> <run dir>`. The cloned repository is never
  the working directory.
- **Rationale**:
  1. Per the docs, hooks in a folder's `.claude/settings.json` run in `-p` mode without a trust
     prompt. Running inside a cloned repo would execute that repo's hooks: arbitrary code from a
     stranger's repo.
  2. Keeping the runtime hooks out of the SpecForge root means they don't fire during our own
     development sessions in this repo.
  3. `--setting-sources project` keeps the user's personal hooks and permissions out of SpecForge
     runs, so behaviour is reproducible.
- **Verified live (2026-11-30, `pytest -m live`)**: with `cwd=runtime/` and `--setting-sources project`,
  real Claude Code loaded `runtime/.claude/settings.json`. SessionStart fired, a Read of `.env` and a
  Write into the snapshot were denied, the snapshot's own malicious SessionStart hook did not run,
  and the snapshot hash was unchanged. The `--settings` fallback is not needed.
- **Extra defence**: after cloning, the snapshot's `.claude/` folder is renamed to
  `.claude.disabled`. This edits only SpecForge's local snapshot, never the user's GitHub repo.

## R3. Passing run state to hooks

- **Decision**: the runner sets environment variables `SPECFORGE_RUN_DIR` and `SPECFORGE_DB`.
  Hooks inherit them from the `claude` process. The phase and everything else is read from `run.json`
  in the run directory, which is the single source of truth. The agent can't edit `run.json`
  (H3 denies it).
- **Rationale**: hooks are separate processes. Environment variables plus one JSON file are the
  simplest shared state. No variables means no active run, and every hook then fails closed for
  writes.
- **Alternative**: hooks infer state from `cwd`. Rejected as fragile.

## R4. Which hooks, and how they block

From the reference:
- Exit code `2` blocks for PreToolUse (tool not run), UserPromptSubmit (prompt rejected) and
  Stop/SubagentStop (Claude must continue, with stderr as the reason).
- PreToolUse also accepts JSON:
  `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"…"}}`.
- PostToolUse cannot undo a tool call, but `{"decision":"block","reason":"…"}` feeds the problem
  straight back to Claude.
- SessionStart's `hookSpecificOutput.additionalContext` is added before the first prompt.

- **Decision**: guard hooks return the PreToolUse JSON `deny` (gives a clean reason). Gate hooks
  (Stop, SubagentStop) return `decision: block`. Every hook exits 0 with JSON, except the
  fail-closed path, which exits 2.
- **Loop protection**: Claude Code caps consecutive Stop-hook continuations at 8. Our Stop gate
  also counts its own blocks per run and phase in `run.json`, and gives up after 3 (constitution /
  FR-008). It then marks the plan "needs human attention" instead of blocking again.

## R5. Structured plan instead of free text

- **Decision**: the agent writes `plan/plan.json` following `contracts/plan.schema.json`. The app
  renders it to Markdown for review.
- **Rationale**: hooks can lint JSON deterministically (sections present, file references exist,
  every requirement mapped). Markdown linting would be guesswork.
- **Alternative**: `--json-schema` structured output. Rejected: it validates only the final
  message, which bypasses the PostToolUse/Stop hooks we want to demonstrate.

## R6. Code delivery without touching the repo

- **Decision**: in the generate phase the agent writes the full new contents of each file to
  `output/files/<repo-relative path>`, plus `output/changes.json` (file → requirement IDs). The Stop
  gate builds per-file git-style diffs and one combined patch from the real files against the
  snapshot, and verifies it with `git apply --check` on a temporary copy. `delivery.py` reuses the
  same builder (`_plan_rules.build_patch`). So the patch the user downloads is exactly the one the
  hook verified.
- **Rationale**: diffs computed from real files always apply. Diffs written by the model often
  don't.

## R7. Repository access

- **Decision**: `git clone --depth 1` into `data/repos/<owner>__<name>/<sha>/`, recording the
  commit SHA. Private repos use a fine-grained read-only token (`GITHUB_TOKEN`). It is passed only to
  the clone, as a one-off `http.extraHeader` through `GIT_CONFIG_*` environment variables. So it
  is never in argv, the remote URL or `.git/config`. The runner also strips `GITHUB_TOKEN` and
  `ANTHROPIC_API_KEY` from the agent's environment: an API key would switch Claude Code to paid
  API billing.
- **Rationale**: free and works offline after cloning. The guard hooks additionally block reading
  `.git/` internals.

## R8. Security review step

- **Decision**: a `security-reviewer` subagent (`runtime/.claude/agents/security-reviewer.md`, loaded
  from the project setting source) has read-only tools. The
  planner must use it before finishing. A SubagentStop hook checks that its report covers data-leak
  risks, auth/authz, input validation and secrets, each with a severity, or sends it back.
- **Rationale**: it demonstrates SubagentStop and gives the security section a dedicated reviewer.

## R9. Audit log

- **Decision**: every hook appends a row to SQLite `hook_events` (stdlib `sqlite3`, WAL mode,
  short timeout). The row holds run, session, event, tool, decision, reason, latency and redacted
  summary.
- **Rationale**: hooks run as separate processes, so a shared database is the simplest collector.
  The Streamlit `/logs` view reads it.

## R10. Prompt injection from repository content

- **Risk**: files in an analyzed repository can contain instructions aimed at the agent.
- **Mitigation**: injected instructions can't do much harm, because the hooks limit the blast
  radius. No writes outside the run directory, no network commands, no secret files, no code before
  approval. `runtime/CLAUDE.md` tells the agent to treat repository text as data. The limit is
  documented in the plan's assumptions.
