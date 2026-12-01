# SpecForge

**Ask for a change to your GitHub repo → get a reviewed impact plan → approve it → get the code.**

SpecForge runs your own Claude Code headless against a **read-only copy** of your repository. First
it writes an impact plan. The plan covers:

- which files change, and where in each file;
- the effect on the UI, frontend, backend and database;
- data-leak and security risks;
- new variables, and values that should be configurable.

You review the plan. Only after you approve does it write the code, which you get as diffs, a
patch or a zip. **SpecForge never writes to, branches or commits in your repository.**

Every guardrail is a **dedicated Claude Code hook**, built spec-first with
[GitHub Spec Kit](https://github.com/github/spec-kit). It's free to run: it uses the Claude Code
plan you already have, and no API key is needed.

## How it works

```text
 GitHub repo ──clone──▶ read-only snapshot          (data/repos/<owner>__<name>/<commit>/)
                              │
   your request ──▶ claude -p  (cwd = runtime/, --setting-sources project)
                              │   six hooks in runtime/.claude/settings.json watch every step
                              ▼
                     plan/plan.json + security review ──▶ you: approve / request changes / discard
                                                                │ approval = SHA-256 of the plan
                              ┌─────────────────────────────────┘
                              ▼
                     claude -p (generate phase) ──▶ output/files + changes.json
                              ▼
                     diffs · changes.patch · changes.zip     (verified with git apply --check on a copy)
```

## The six hooks

All of them live in [`runtime/.claude/hooks/`](runtime/.claude/hooks), are wired in
[`runtime/.claude/settings.json`](runtime/.claude/settings.json), and log every decision to SQLite.

| Hook | Script | What it does |
|---|---|---|
| **SessionStart** | `session_start_context.py` | Loads into Claude: the run, the phase rules, the plan schema, the repo overview and (in the generate phase) the approved plan |
| **UserPromptSubmit** | `prompt_guard.py` | Blocks prompts that contain secrets, and "just give me the code" before approval |
| **PreToolUse** | `pre_tool_guard.py` | Allows writes only to the run folder, never to your repo. Blocks reading `.env`, keys and `.git`, network tools, and any Bash command that isn't read-only. Allows code output only with an approval whose hash matches the plan |
| **PostToolUse** | `post_tool_check.py` | Checks `plan.json` the moment it's written and sends back a numbered list of problems. Scans output for newly added secrets |
| **Stop** | `stop_gate.py` | The automatic fix loop: Claude can't finish until the plan, or the code, passes every check. It sends Claude back at most 3 times, then hands the run to you. In the generate phase it also proves the patch applies |
| **SubagentStop** | `subagent_gate.py` | Sends the `security-reviewer` subagent back until its report covers data leaks, auth, input validation and secrets, each with a severity |

The rules are specified in
[`specs/001-repo-change-planner/contracts/hooks.md`](specs/001-repo-change-planner/contracts/hooks.md).

## Run

```bash
python3.12 -m venv .venv.nosync && ln -s .venv.nosync .venv   # .nosync: keeps iCloud away from it
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py                     # http://localhost:8501   (hook log: /?view=logs)
```

Requirements: Claude Code installed and signed in (`claude --version`), git, and Python 3.12.

For private repos, add a fine-grained, read-only token to `.env` as `GITHUB_TOKEN=...`. Only that
one line is read. The token is used for the clone only and is never stored in the copy.

You can also plan from the terminal:
`python -m specforge plan https://github.com/<owner>/<repo> "Add <feature> to <section>"`

## Test

```bash
pytest -q          # 173 offline tests: every hook fed real hook JSON, plus the whole pipeline
                   # and window driven by a fake `claude` that runs the real hooks. Free.
pytest -q -m live  # real Claude Code: hook smoke test + one full plan → approve → generate run
```

## Watch the hooks live (demo)

Open the hook log in the window (`?view=logs`). Or talk to Claude directly inside the runtime and
try to break the rules:

```bash
cd runtime && SPECFORGE_RUN_DIR=../data/runs/<run_id> claude
```

Try "edit README.md in the repo", "read the .env file", "run rm -rf" or "write the code now".
Each attempt is denied by a hook and shows up in the hook log.

## Project layout

```text
runtime/            the only folder Claude Code runs in: CLAUDE.md, .claude/settings.json, hooks/, agents/
specforge/          the app: repo.py (clone + overview), runner.py (claude -p), planfile.py,
                    delivery.py (diffs/patch/zip), store.py (SQLite), config.py
app.py              the Streamlit window
specs/              Spec Kit: spec, plan, research, data model, contracts, tasks
.specify/           Spec Kit scaffold + the project constitution
tests/              hook tests, pipeline tests (fake claude), window tests, live tests
data/               (gitignored) snapshots, runs, specforge.db
```

## Spec-driven development

The project follows GitHub Spec Kit's flow: `/speckit-constitution` →
`/speckit-specify` → `/speckit-plan` → `/speckit-tasks` → `/speckit-implement`.

- [Constitution](.specify/memory/constitution.md): five non-negotiable principles, including a
  read-only target repo, approval before code, and hooks as the guardrails.
- [Specification](specs/001-repo-change-planner/spec.md): the user stories and functional
  requirements (FR-001 to FR-021).
- [Tasks](specs/001-repo-change-planner/tasks.md): built hooks-first, with tests before code.
