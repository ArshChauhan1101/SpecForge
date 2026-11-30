# Data Model: Repo Change Planner

## Files on disk (`data/`)

```text
data/
├── specforge.db
├── repos/<owner>__<name>/<sha>/          # Repository Snapshot (read-only by policy)
└── runs/<run_id>/
    ├── run.json                          # Run state, read by hooks
    ├── repo_overview.md                  # built by repo.py, injected by SessionStart
    ├── plan/plan.json                    # Impact Plan (schema: contracts/plan.schema.json)
    ├── plan/security_review.md           # security-reviewer subagent report
    ├── plan_review.md                    # plan rendered for the human (written by the app)
    ├── approval.json                     # Approval (written by the app only)
    ├── history/plan-<n>/                 # earlier plan versions (after questions / re-planning)
    ├── logs/<phase>.jsonl                # redacted stream-json transcript of each Claude Code run
    └── output/
        ├── changes.json                  # Change manifest (schema: contracts/changes.schema.json)
        ├── files/<repo-relative path>    # full new contents for each changed/new file
        └── delivery/{changes.patch, changes.zip}   # built by delivery.py after the gate passes
```

## run.json

| Field | Type | Notes |
|---|---|---|
| run_id | str | hex id |
| repo_url | str | tokenless |
| snapshot_dir | abs path | `data/repos/.../<sha>` |
| commit | str | 40-char SHA |
| request | str | the user's change request |
| phase | `plan` \| `generate` | current phase |
| status | see state machine | CONNECTED, PLANNING, NEEDS_INPUT, AWAITING_APPROVAL, NEEDS_ATTENTION, APPROVED, GENERATING, DELIVERED, FAILED, DISCARDED |
| gate_blocks | {plan: int, generate: int} | Stop-gate send-backs so far (max 3) |
| snapshot_hash | str | hash of the snapshot tree at clone time (SC-003 check) |
| gate_issues | list[str] | why the gate or runner stopped (shown to the user) |
| questions | list[str] | clarifying questions when status is NEEDS_INPUT |
| plan_sha256 | str | hash of plan.json when the plan phase passed |
| sessions | list | one entry per Claude Code run: phase, exit code, session id, turns, result |

## plan.json (Impact Plan) — key fields

- `title`, `summary`, `request`, `assumptions[]`, `open_questions[]`
- `requirements[]`: `{id: "FR-01", text}`
- `impacted_files[]`: `{path, change: "modify"|"create"|"delete", location, reason, requirement_ids[]}`
- `impact`: `{ui, frontend, backend, database}`. Each is `{summary, details[]}`. A summary of
  "No impact" plus a reason is allowed; an empty value is not.
- `new_variables[]`: `{name, type, scope, defined_in, purpose}`
- `dynamic_values[]`: `{value, currently, recommendation: "env"|"config"|"derived"|"feature_flag", name}`
- `security_risks[]`: `{id: "SR-01", category, description, severity: "low"|"medium"|"high"|"critical", mitigation}`
- `tests[]`: `{requirement_id, description, file}`
- `rollout`: `{steps[], rollback}`

Validation (by `post_tool_check.py` and `stop_gate.py`):
- Every section is present and non-empty.
- Requirement IDs are unique and in sequence.
- Every `modify`/`delete` path exists in the snapshot; `create` paths do not exist yet.
- No path escapes the snapshot (`..`, absolute paths).
- Every requirement appears in some `impacted_files[].requirement_ids`.
- Every requirement has a test.
- At least one security risk is listed, or exactly one risk of category `none` with a
  justification.

## approval.json (written by the app only; PreToolUse denies agent writes to it)

`{plan_sha256, approved_at, approved_by: "local-user", edited: bool}`

## changes.json (Change Set manifest)

`{plan_sha256, changes[]: {path, change, requirement_ids[], summary}}`

Validation (stop gate, generate phase):
- `plan_sha256` equals the approval hash.
- The set of paths equals the plan's `impacted_files` paths exactly.
- Every requirement ID exists.
- Every non-delete change has a file under `output/files/`.
- No output file adds a secret-like value that is not already in the original file. Pre-existing
  secrets are a plan finding (`security_risks`), not a delivery blocker.
- `git apply --check` of the combined patch succeeds on a temp copy of the snapshot.

## SQLite (`data/specforge.db`)

```sql
runs(run_id PK, repo_url, commit_sha, request, status, created_at, updated_at)
approvals(id PK, run_id, plan_sha256, approved_at, edited)
hook_events(id PK, ts, run_id, session_id, event, tool, decision, reason, latency_ms, summary)
```

`decision` ∈ `allow | deny | block | pass | context | error`. `summary` is ≤ 300 chars and
redacted.
