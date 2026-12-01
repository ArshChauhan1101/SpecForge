# Hook Contracts

All hooks are wired in `runtime/.claude/settings.json` as
`"command": "python3 \"$CLAUDE_PROJECT_DIR\"/.claude/hooks/<script>.py"`.

Each hook:
- reads the hook JSON on stdin and run state from `$SPECFORGE_RUN_DIR/run.json`;
- writes one `hook_events` row;
- exits 0 with JSON on stdout, or 2 with the reason on stderr when failing closed.

With no active run (no `SPECFORGE_RUN_DIR`), guards still deny every write and every secret read
(fail closed).

| # | Event | Matcher | Script | Blocks when | Output |
|---|---|---|---|---|---|
| H1 | SessionStart | `startup\|resume\|clear\|compact` | `session_start_context.py` | never | `hookSpecificOutput.additionalContext` = phase rules + repo overview + commit + plan (generate phase) |
| H2 | UserPromptSubmit | — | `prompt_guard.py` | prompt contains a secret-looking value; or it asks for code while phase=`plan` and no valid approval exists | `{"decision":"block","reason":…}` or `additionalContext` (phase reminder) |
| H3 | PreToolUse | `Read\|Grep\|Glob\|Write\|Edit\|MultiEdit\|NotebookEdit\|Bash\|WebFetch\|WebSearch` | `pre_tool_guard.py` | see rules below | `hookSpecificOutput.permissionDecision: "deny"` + reason (silent allow otherwise) |
| H4 | PostToolUse | `Write\|Edit\|MultiEdit\|Read\|Grep\|Glob\|Bash` | `post_tool_check.py` | written `plan.json` fails validation; a written output file **adds** a secret not already in the original file; read-tool output contains secret-like values (backstop: Claude is told not to repeat them and to record a `secrets` risk) | `{"decision":"block","reason":…}` (feeds the problems back immediately) |
| H5 | Stop | — | `stop_gate.py` | the phase deliverable is incomplete or invalid, and the run's `gate_blocks[phase] < 3` | `{"decision":"block","reason":"Fix: …"}`. At 3, allow the stop and set status NEEDS_ATTENTION / FAILED |
| H6 | SubagentStop | `security-reviewer` | `subagent_gate.py` | the report lacks a data-leak, auth/authz, input-validation or secrets section, or any finding lacks a severity | `{"decision":"block","reason":…}` |

## H3 PreToolUse rules (evaluated in order; first match wins)

1. `WebFetch`/`WebSearch` → **deny** ("no network: repository code stays local").
2. Any path argument (`file_path`, `path`, `notebook_path`; Glob/Grep `path`) that resolves
   outside {snapshot dir, run dir, `runtime/`, this session's `<transcript>/tool-results/`} → **deny**.
   (Claude Code saves oversized outputs, such as a long SessionStart context, in the session's
   `tool-results/` folder and reads them back. Only the current session's folder is allowed.)
3. Path matching a secret pattern (`.env`, `.env.*` except `.env.example`, `*.pem`, `*.key`,
   `id_rsa*`, `*credentials*`, `*.p12`, `secrets.*`, `.npmrc`, `.pypirc`) or inside `.git/` →
   **deny** (Read, Grep, Glob and Bash).
4. `Write`/`Edit`/`MultiEdit`/`NotebookEdit`:
   - target inside the snapshot → **deny** (read-only repository);
   - `approval.json`, `run.json` → **deny** (only the app writes these);
   - phase `plan`: allow only `plan/`; target in `output/` → **deny** ("no code before approval");
   - phase `generate`: allow `output/` only if `approval.json.plan_sha256 == sha256(plan.json)`,
     else **deny**; target in `plan/` → **deny** (plan frozen after approval).
5. `Bash`: the command is split on `;`, `&&`, `||`, `|`. Every segment's program must be in the
   read-only allowlist (`ls cat head tail wc grep rg find tree file stat du git` + `git` subcommands
   `log show diff ls-files status blame rev-parse`). No output redirection (`>`, `>>`, `tee`), no
   `$(...)`/backticks, no `find -exec/-execdir/-ok/-delete/-fprint`, no `git -c`/`--output`, no secret
   paths, and no path-like argument (absolute, or containing `/` or `..`) that resolves outside
   {snapshot dir, run dir} → otherwise **deny**.
6. Otherwise → allow (no output; normal permission flow continues).

## Exit-code policy

- Unexpected exception in H3/H4/H5 → exit 2 with "hook error (fail closed)".
- Unexpected exception in H1/H2/H6 → exit 0. These are context or advisory hooks, so an error must
  not wedge the session. The error is still logged.
