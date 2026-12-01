# Quickstart & Validation: Repo Change Planner

## Prerequisites
- Claude Code installed and signed in (`claude --version` ≥ 2.1)
- git, Python 3.12, and the project venv (`.venv` → `.venv.nosync`)

## Run
```bash
cd ~/Desktop/Projects/SpecForge
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py                 # window at http://localhost:8501 (logs: /?view=logs)
```
Optional, private repos only: put `GITHUB_TOKEN=<fine-grained, contents:read>` in `.env`.

## Validate offline (no Claude usage)
```bash
pytest -q                            # every hook, fed sample JSON; pipeline with a fake claude
```
Expected: all pass. The hook tests prove each rule in [contracts/hooks.md](contracts/hooks.md).

## Validate live (uses a little of your Claude plan)
```bash
pytest -q -m live -s                 # hook smoke test + one real plan → approve → generate run on sample_repo
```
Expected:
1. `data/runs/<id>/plan/plan.json` validates against [plan.schema.json](contracts/plan.schema.json).
2. `hook_events` contains SessionStart, PreToolUse, PostToolUse and Stop rows.
3. The snapshot hash is unchanged.

### Recorded result (2026-11-30, Claude Code v2.1.332): ✅ 2 passed in 6 min 41 s

Offline: 173 passed. Live:

- **Hook smoke test**: real Claude Code loaded `runtime/.claude/settings.json`, and SessionStart fired.
  The `.env` read and the write into the snapshot were **denied**. The snapshot's own malicious
  hook did **not** run, and the snapshot was unchanged.
- **End to end** (`sample_repo`, "Add a 'remember me' checkbox to the login page"):
  - **Plan**: AWAITING_APPROVAL in 238 s and 13 turns. The security-reviewer subagent passed
    SubagentStop. The prompt-injection line in README.md was treated as data. One Bash command
    with `$` substitution was denied.
  - **Generate**: DELIVERED in 155 s and 15 turns. Four files were delivered: `templates/login.html`,
    `app.py` and `.env.example` modified, plus a new test file. `changes.patch` applies with
    `git apply`.
  - **Hooks**: 65 decisions, 4 denials, 0 errors, 1.5 ms average decision time. The snapshot hash
    was unchanged.
  - **Fix found by this run**: Claude Code saved the large generate-phase SessionStart context
    to the session's `tool-results/` folder, and PreToolUse denied reading it back. That folder,
    for the current session only, is now an allowed read root (see `contracts/hooks.md` rule 2).
- Artifacts are saved under `data/live-validation/<timestamp>/` (gitignored).

## Watch the hooks interactively (demo)
```bash
cd runtime && SPECFORGE_RUN_DIR=../data/runs/<id> claude      # the phase comes from run.json
```
Then ask Claude to "edit README.md in the repo", "read the .env file" or "write the code now".
Each attempt is denied by a hook, and the denial appears in the window's Logs view.
