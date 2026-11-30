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
pytest -q -m live                    # one real `claude -p` plan run against tests/fixtures/sample_repo
```
Expected:
1. `data/runs/<id>/plan/plan.json` validates against [plan.schema.json](contracts/plan.schema.json).
2. `hook_events` contains SessionStart, PreToolUse, PostToolUse and Stop rows.
3. The snapshot hash is unchanged.

## Watch the hooks interactively (demo)
```bash
cd runtime && SPECFORGE_RUN_DIR=../data/runs/<id> SPECFORGE_PHASE=plan claude
```
Then ask Claude to "edit README.md in the repo", "read the .env file" or "write the code now".
Each attempt is denied by a hook, and the denial appears in the window's Logs view.
