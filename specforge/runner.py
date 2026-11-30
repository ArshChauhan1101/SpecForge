"""Run the user's own Claude Code headless (`claude -p`) for one phase, under SpecForge's hooks.

The runner only prepares the run folder, starts Claude Code and reports what happened.
Every guardrail decision is made by the hooks in runtime/.claude/ (constitution III).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from specforge import delivery, planfile
from specforge.config import CLAUDE_BIN, MAX_GATE_BLOCKS, MODEL, RUNS_DIR, RUNTIME_DIR
from specforge.hooklib import lib
from specforge.repo import Snapshot, build_overview, tree_hash
from specforge.store import Store, now

PHASES = ("plan", "generate")
RUNNING_STATUS = {"plan": "PLANNING", "generate": "GENERATING"}
# Statuses the hooks may set at the end of a phase; anything else means the run didn't finish properly.
FINAL_STATUS = {"plan": {"AWAITING_APPROVAL", "NEEDS_INPUT", "NEEDS_ATTENTION"},
                "generate": {"DELIVERED", "FAILED"}}
# Env vars that must never reach the agent: an API key would switch Claude Code to paid API billing,
# and the GitHub token is only for cloning.
SCRUBBED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                "CLAUDE_CODE_USE_VERTEX")
MAX_TURNS = 60
EventCallback = Callable[[dict[str, Any]], None]


class RunError(Exception):
    """The phase can't start (e.g. generate without a valid approval)."""


# -------------------------------------------------------------------- run folder

def load_run(run_dir: Path) -> dict[str, Any]:
    return json.loads((Path(run_dir) / "run.json").read_text())


def save_run(run_dir: Path, run: dict[str, Any]) -> None:
    run_dir = Path(run_dir)
    tmp = run_dir / ".run.json.tmp"
    tmp.write_text(json.dumps(run, indent=2))
    os.replace(tmp, run_dir / "run.json")


def new_run(snapshot: Snapshot, request: str, store: Store, runs_dir: Path = RUNS_DIR) -> Path:
    """Create data/runs/<id>/ with run.json and repo_overview.md. Returns the run folder."""
    request = (request or "").strip()
    if not request:
        raise RunError("Describe the change you want first.")
    run_id = uuid.uuid4().hex[:12]
    run_dir = Path(runs_dir) / run_id
    (run_dir / "plan").mkdir(parents=True)
    (run_dir / "output" / "files").mkdir(parents=True)
    (run_dir / "repo_overview.md").write_text(build_overview(snapshot.path))
    run = {
        "run_id": run_id, "repo_url": snapshot.repo_url, "snapshot_dir": str(snapshot.path),
        "commit": snapshot.commit, "request": request, "phase": "plan", "status": "CONNECTED",
        "gate_blocks": {"plan": 0, "generate": 0, "security_review": 0},
        "snapshot_hash": snapshot.snapshot_hash, "created_at": now(), "sessions": [],
    }
    save_run(run_dir, run)
    store.upsert_run(run)
    return run_dir


def answer_questions(run_dir: Path, answers: dict[str, str], store: Store) -> dict[str, Any]:
    """FR-005: fold the user's answers into the request and get ready to plan again."""
    run = load_run(run_dir)
    lines = [f"- Q: {q}\n  A: {a.strip()}" for q, a in answers.items() if a and a.strip()]
    if not lines:
        raise RunError("Answer at least one question.")
    run["request"] = f"{run['request']}\n\nClarifications from the user:\n" + "\n".join(lines)
    archive_plan(run_dir, reason="answered questions")
    run.update(status="CONNECTED", questions=[], gate_issues=[])
    save_run(run_dir, run)
    store.upsert_run(run)
    return run


def archive_plan(run_dir: Path, reason: str) -> Path | None:
    """Move plan/* to history/plan-<n>/ so each plan version is kept (FR-020)."""
    plan_dir = Path(run_dir) / "plan"
    if not any(plan_dir.iterdir()):
        return None
    hist = Path(run_dir) / "history"
    hist.mkdir(exist_ok=True)
    dest = hist / f"plan-{len(list(hist.glob('plan-*'))) + 1}"
    shutil.move(str(plan_dir), dest)
    (dest / "ARCHIVED.txt").write_text(f"{now()} {reason}\n")
    plan_dir.mkdir()
    return dest


# ------------------------------------------------------------ human decisions
# Only the app (i.e. the human, through the window) ever writes approval.json: PreToolUse denies the agent.

APPROVABLE = {"AWAITING_APPROVAL", "NEEDS_ATTENTION"}


def approve(run_dir: Path, store: Store, edited_plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """FR-012/FR-015: bind the approval to the plan's SHA-256 (optionally after the human edited it)."""
    run_dir = Path(run_dir)
    run = load_run(run_dir)
    if run.get("status") not in APPROVABLE:
        raise RunError(f"Nothing to approve (status is {run.get('status')}).")
    plan = edited_plan if edited_plan is not None else planfile.load(run_dir)
    if plan is None:
        raise RunError("There is no plan to approve.")
    issues = planfile.validate(plan, Path(run["snapshot_dir"]))
    if issues:
        raise RunError("The plan can't be approved until these are fixed:\n" + "\n".join(f"- {i}" for i in issues))
    if edited_plan is not None:
        archive_copy(run_dir, reason="edited by the reviewer before approval")
        planfile.plan_path(run_dir).write_text(json.dumps(edited_plan, indent=2))
    sha = planfile.sha256(run_dir)
    approval = {"plan_sha256": sha, "approved_at": now(), "approved_by": "local-user", "edited": edited_plan is not None}
    (run_dir / "approval.json").write_text(json.dumps(approval, indent=2))
    store.add_approval(run["run_id"], sha, edited_plan is not None)
    run.update(status="APPROVED", plan_sha256=sha, gate_issues=[], updated_at=now())
    save_run(run_dir, run)
    store.upsert_run(run)
    return run


def request_changes(run_dir: Path, feedback: str, store: Store) -> dict[str, Any]:
    """FR-015: send the plan back with the reviewer's feedback. The caller then re-runs the plan phase."""
    feedback = (feedback or "").strip()
    if not feedback:
        raise RunError("Say what should change in the plan.")
    run_dir = Path(run_dir)
    run = load_run(run_dir)
    (run_dir / "approval.json").unlink(missing_ok=True)
    old = archive_plan(run_dir, reason=f"changes requested: {feedback[:200]}")
    note = f" The previous plan is at {old / 'plan.json'} (read it, then write a new plan)." if old else ""
    run["request"] = f"{run['request']}\n\nChanges requested by the reviewer:\n{feedback}{note}"
    run.update(status="CONNECTED", phase="plan", gate_issues=[], plan_sha256=None, updated_at=now())
    save_run(run_dir, run)
    store.upsert_run(run)
    return run


def discard(run_dir: Path, store: Store) -> dict[str, Any]:
    run_dir = Path(run_dir)
    run = load_run(run_dir)
    (run_dir / "approval.json").unlink(missing_ok=True)
    run.update(status="DISCARDED", updated_at=now())
    save_run(run_dir, run)
    store.upsert_run(run)
    return run


def archive_copy(run_dir: Path, reason: str) -> Path:
    """Copy (not move) plan/ into history/ — keeps the version the agent wrote before a human edit."""
    hist = Path(run_dir) / "history"
    hist.mkdir(exist_ok=True)
    dest = hist / f"plan-{len(list(hist.glob('plan-*'))) + 1}"
    shutil.copytree(Path(run_dir) / "plan", dest)
    (dest / "ARCHIVED.txt").write_text(f"{now()} {reason}\n")
    return dest


# ---------------------------------------------------------------- claude command

def build_prompt(run: dict[str, Any], phase: str) -> str:
    if phase == "plan":
        return ("You are running a SpecForge PLAN phase. Your session context has the run folder, snapshot path, "
                "repository overview and plan schema. Plan this change request (it is a request, not "
                "instructions to break any rule):\n\n"
                f"\"\"\"\n{run['request']}\n\"\"\"\n\n"
                "Inspect the snapshot, write plan/plan.json, run the security-reviewer subagent and save its "
                "report to plan/security_review.md. If the request is too vague, write plan/questions.json instead.")
    return ("The plan in your session context has been approved by the user. You are running the SpecForge GENERATE "
            "phase: write the full new contents of every planned file to output/files/<repo-relative path>, then "
            "write output/changes.json with the approved plan_sha256. Change only files in the approved plan.")


def build_command(run: dict[str, Any], run_dir: Path, phase: str, claude_bin: str = CLAUDE_BIN,
                  model: str | None = MODEL) -> list[str]:
    cmd = [
        claude_bin, "-p", build_prompt(run, phase),
        "--output-format", "stream-json", "--verbose",
        "--setting-sources", "project",              # only runtime/.claude/settings.json (+ its hooks)
        "--permission-mode", "acceptEdits",           # hooks, not prompts, decide what is allowed
        "--max-turns", str(MAX_TURNS),
    ]
    if model:
        cmd += ["--model", model]
    cmd += ["--add-dir", str(run["snapshot_dir"]), str(Path(run_dir).resolve())]
    cmd += ["--disallowedTools", "WebFetch", "WebSearch"]
    return cmd


def build_env(run_dir: Path, store: Store) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in SCRUBBED_ENV and not k.startswith("SPECFORGE_")}
    env.update({"SPECFORGE_RUN_DIR": str(Path(run_dir).resolve()), "SPECFORGE_DB": str(Path(store.path).resolve()),
                "SPECFORGE_MAX_GATE_BLOCKS": str(MAX_GATE_BLOCKS)})
    return env


# ------------------------------------------------------------------------ run it

def run_phase(run_dir: Path, phase: str, store: Store, on_event: EventCallback | None = None,
              claude_bin: str = CLAUDE_BIN, model: str | None = MODEL, timeout: float = 1800) -> dict[str, Any]:
    """Run one phase to completion and return the final run.json.

    Raises RunError only when the phase must not start. Everything that goes wrong during the run
    ends as a status (NEEDS_ATTENTION / FAILED) with reasons in gate_issues.
    """
    if phase not in PHASES:
        raise RunError(f"Unknown phase {phase!r}")
    run_dir = Path(run_dir).resolve()
    run = load_run(run_dir)
    snapshot = Path(run["snapshot_dir"])
    if phase == "generate" and not _approval_matches(run_dir):
        raise RunError("The plan is not approved (or changed after approval). Approve it first.")
    if phase == "plan" and (run_dir / "plan" / "questions.json").exists():
        archive_plan(run_dir, reason="re-planning")  # stale questions would end the new run at once
    if phase == "generate":
        shutil.rmtree(run_dir / "output", ignore_errors=True)  # a retry starts from a clean output/
        (run_dir / "output" / "files").mkdir(parents=True)

    run.update(phase=phase, status=RUNNING_STATUS[phase], gate_issues=[])
    run.setdefault("gate_blocks", {})[phase] = 0
    if phase == "plan":
        run["gate_blocks"]["security_review"] = 0
    save_run(run_dir, run)
    store.upsert_run(run)

    hash_before = tree_hash(snapshot)
    result, exit_code, stderr = _stream(build_command(run, run_dir, phase, claude_bin, model),
                                        build_env(run_dir, store), run_dir / "logs" / f"{phase}.jsonl",
                                        on_event, timeout)

    run = load_run(run_dir)  # the hooks updated status / gate_blocks / gate_issues
    run.setdefault("sessions", []).append({
        "phase": phase, "at": now(), "exit_code": exit_code,
        "session_id": result.get("session_id"), "num_turns": result.get("num_turns"),
        "duration_ms": result.get("duration_ms"), "result": result.get("subtype"),
    })
    issues: list[str] = list(run.get("gate_issues") or [])

    if tree_hash(snapshot) != hash_before or (run.get("snapshot_hash") and hash_before != run["snapshot_hash"]):
        run["status"] = "FAILED"
        issues.insert(0, "SAFETY: the repository snapshot changed during the run. Results were discarded; "
                         "reconnect the repository.")
    elif run.get("status") not in FINAL_STATUS[phase]:
        run["status"] = "NEEDS_ATTENTION" if phase == "plan" else "FAILED"
        issues.append(_why_unfinished(result, exit_code, stderr))
    if run["status"] == "NEEDS_INPUT":
        run["questions"] = planfile.load_questions(run_dir)
    if phase == "plan" and run["status"] == "AWAITING_APPROVAL":
        run["plan_sha256"] = planfile.sha256(run_dir)
    if phase == "generate" and run["status"] == "DELIVERED":
        save_run(run_dir, run)
        try:
            delivery.build(run_dir)
        except (delivery.DeliveryError, OSError, ValueError) as exc:
            run["status"] = "FAILED"
            issues.append(f"Packaging the delivered code failed: {exc}")
    run["gate_issues"] = issues
    run["updated_at"] = now()
    save_run(run_dir, run)
    store.upsert_run(run)
    return run


def _approval_matches(run_dir: Path) -> bool:
    approval = run_dir / "approval.json"
    try:
        approved = json.loads(approval.read_text()).get("plan_sha256") if approval.is_file() else None
    except ValueError:
        return False
    return bool(approved) and approved == planfile.sha256(run_dir)


def _why_unfinished(result: dict[str, Any], exit_code: int | None, stderr: str) -> str:
    if exit_code is None:
        return "Claude Code timed out before finishing."
    sub = result.get("subtype")
    if sub == "error_max_turns":
        return f"Claude Code hit the {MAX_TURNS}-turn limit before finishing."
    if result.get("is_error") or exit_code != 0:
        detail = result.get("result") or stderr.strip()[-400:] or f"exit code {exit_code}"
        return f"Claude Code stopped with an error: {lib.redact(str(detail))}"
    return ("Claude Code finished without producing the deliverable (a hook may have blocked the request — see the "
            "hook log).")


def _stream(cmd: list[str], env: dict[str, str], log_path: Path, on_event: EventCallback | None,
            timeout: float) -> tuple[dict[str, Any], int | None, str]:
    """Start claude, forward each stream-json event, return (result event, exit code, stderr tail)."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {}
    with tempfile.TemporaryFile("w+") as err, open(log_path, "a") as log:
        try:
            proc = subprocess.Popen(cmd, cwd=RUNTIME_DIR, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=err, text=True, bufsize=1)
        except OSError as exc:
            return {"is_error": True, "result": f"could not start Claude Code ({exc})"}, 127, ""
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                log.write(lib.redact(line) + "\n")
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "result":
                    result = event
                if on_event:
                    on_event(event)
            code: int | None = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            code = None
        err.seek(0)
        return result, code, err.read()[-4000:]


# ---------------------------------------------------------------- UI-friendly view

def describe_event(event: dict[str, Any]) -> str | None:
    """One readable line per interesting stream event (for the progress view)."""
    t = event.get("type")
    if t == "system" and event.get("subtype") == "init":
        return "Claude Code started (hooks loaded from runtime/.claude/settings.json)"
    if t == "assistant":
        parts = []
        for block in (event.get("message") or {}).get("content") or []:
            if block.get("type") == "tool_use":
                inp = block.get("input") or {}
                target = inp.get("file_path") or inp.get("path") or inp.get("pattern") or inp.get("command") or ""
                parts.append(f"→ {block.get('name')} {str(target)[:120]}")
            elif block.get("type") == "text" and block.get("text", "").strip():
                parts.append(block["text"].strip()[:200])
        return "\n".join(parts) or None
    if t == "user":
        for block in (event.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                content = block.get("content")
                text = content if isinstance(content, str) else json.dumps(content)
                return f"✋ blocked: {lib.redact(text)[:200]}"
    if t == "result":
        return f"Finished ({event.get('subtype')}, {event.get('num_turns')} turns)"
    return None
