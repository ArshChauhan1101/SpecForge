"""T025/T027/T029: the runner drives (fake) headless Claude Code through the REAL hooks.

tests/fake_claude.py replays scripted tool calls and runs runtime/.claude/settings.json's hooks for
each one, so these tests exercise the whole pipeline offline and for free.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from specforge import runner
from specforge.config import RUNTIME_DIR
from specforge.repo import Snapshot, tree_hash
from specforge.store import Store
from tests.helpers import VALID_SECURITY_REVIEW, valid_plan

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_REPO = ROOT / "tests" / "fixtures" / "sample_repo"
REQUEST = "Add a remember me checkbox to the login page"


class Pipeline:
    def __init__(self, tmp: Path, monkeypatch):
        self.tmp = tmp
        snap = tmp / "repos" / "sample" / ("a" * 40)
        shutil.copytree(SAMPLE_REPO, snap)
        shutil.move(str(snap / ".claude"), str(snap / ".claude.disabled"))
        self.snapshot = Snapshot("https://github.com/example/sample", "example", "sample", "a" * 40, snap,
                                 tree_hash(snap))
        self.store = Store(tmp / "specforge.db")
        self.record = tmp / "record.json"
        self.script = tmp / "script.json"
        self.bin = tmp / "claude"
        self.bin.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{ROOT / 'tests' / 'fake_claude.py'}' \"$@\"\n")
        self.bin.chmod(0o755)
        monkeypatch.setenv("FAKE_CLAUDE_SCRIPT", str(self.script))
        monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(self.record))
        self.run_dir = runner.new_run(self.snapshot, REQUEST, self.store, runs_dir=tmp / "runs")
        self.events: list[dict] = []

    def play(self, turns=None, phase="plan", **extra) -> dict:
        self.script.write_text(json.dumps({"turns": turns or [], **extra}))
        return runner.run_phase(self.run_dir, phase, self.store, on_event=self.events.append,
                                claude_bin=str(self.bin), model=None)

    @property
    def recorded(self) -> dict:
        return json.loads(self.record.read_text())

    def hook_rows(self) -> list[dict]:
        return self.store.list_events(run_id=runner.load_run(self.run_dir)["run_id"])


def write_plan(plan=None) -> dict:
    return {"tool": "Write", "input": {"file_path": "{run_dir}/plan/plan.json",
                                       "content": json.dumps(plan if plan is not None else valid_plan(), indent=2)}}


REVIEW = {"subagent": "security-reviewer", "report": VALID_SECURITY_REVIEW,
          "save_to": "{run_dir}/plan/security_review.md"}
EXPLORE = [{"tool": "Read", "input": {"file_path": "{snapshot}/app.py"}},
           {"tool": "Read", "input": {"file_path": "{snapshot}/templates/login.html"}}]


@pytest.fixture
def pipe(tmp_path, monkeypatch) -> Pipeline:
    return Pipeline(tmp_path, monkeypatch)


# ----------------------------------------------------------------------- setup

def test_new_run_writes_run_json_and_overview(pipe):
    run = runner.load_run(pipe.run_dir)
    assert run["status"] == "CONNECTED" and run["phase"] == "plan" and run["request"] == REQUEST
    assert run["snapshot_hash"] == pipe.snapshot.snapshot_hash
    assert "Flask" in (pipe.run_dir / "repo_overview.md").read_text()
    assert pipe.store.get_run(run["run_id"])["status"] == "CONNECTED"


def test_empty_request_rejected(pipe):
    with pytest.raises(runner.RunError):
        runner.new_run(pipe.snapshot, "   ", pipe.store, runs_dir=pipe.tmp / "runs")


def test_command_line_and_env(pipe, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "would-switch-to-paid-billing")
    monkeypatch.setenv("GITHUB_TOKEN", "clone-only")
    pipe.play([EXPLORE + [write_plan(), REVIEW]])
    rec = pipe.recorded
    argv = rec["argv"]
    assert Path(rec["cwd"]).resolve() == RUNTIME_DIR.resolve()          # never the snapshot
    assert argv[argv.index("--setting-sources") + 1] == "project"
    assert argv[argv.index("--output-format") + 1] == "stream-json" and "--verbose" in argv
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    add = argv.index("--add-dir")
    assert argv[add + 1] == str(pipe.snapshot.path) and Path(argv[add + 2]) == pipe.run_dir.resolve()
    assert argv[argv.index("--disallowedTools") + 1:] == ["WebFetch", "WebSearch"]
    assert REQUEST in argv[argv.index("-p") + 1]
    assert rec["env"]["SPECFORGE_RUN_DIR"] == str(pipe.run_dir.resolve())
    assert rec["env"]["SPECFORGE_DB"] == str(pipe.store.path.resolve())
    assert rec["env"]["ANTHROPIC_API_KEY"] is None and rec["env"]["GITHUB_TOKEN"] is None


# ------------------------------------------------------------------ happy path

def test_valid_plan_reaches_awaiting_approval(pipe):
    run = pipe.play([EXPLORE + [write_plan(), REVIEW]])
    assert run["status"] == "AWAITING_APPROVAL", run["gate_issues"]
    assert run["gate_issues"] == [] and run["plan_sha256"]
    assert run["gate_blocks"]["plan"] == 0
    assert run["sessions"][-1]["result"] == "success"
    types = [e["type"] for e in pipe.events]
    assert types[0] == "system" and types[-1] == "result" and "assistant" in types
    assert (pipe.run_dir / "logs" / "plan.jsonl").is_file()
    rows = pipe.hook_rows()
    events = {r["event"] for r in rows}
    assert {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStop", "Stop"} <= events
    assert tree_hash(pipe.snapshot.path) == pipe.snapshot.snapshot_hash
    assert pipe.store.get_run(run["run_id"])["status"] == "AWAITING_APPROVAL"


def test_fix_loop_send_back_then_pass(pipe):
    bad = valid_plan()
    del bad["impact"]["database"]
    run = pipe.play([EXPLORE + [write_plan(bad), REVIEW], [write_plan()]])
    assert run["status"] == "AWAITING_APPROVAL"
    assert run["gate_blocks"]["plan"] == 1
    rows = pipe.hook_rows()
    assert any(r["event"] == "PostToolUse" and r["decision"] == "block" and "impact.database" in r["reason"]
               for r in rows)
    assert [r["decision"] for r in rows if r["event"] == "Stop"] == ["block", "pass"]


def test_gives_up_after_three_send_backs(pipe):
    bad = valid_plan()
    bad["impacted_files"][0]["path"] = "templates/missing.html"
    run = pipe.play([[write_plan(bad), REVIEW]])
    assert run["status"] == "NEEDS_ATTENTION"
    assert run["gate_blocks"]["plan"] == 3
    assert any("does not exist in the repository snapshot" in i for i in run["gate_issues"])
    assert [r["decision"] for r in pipe.hook_rows() if r["event"] == "Stop"] == ["block"] * 3 + ["pass"]


# ---------------------------------------------------------------- guardrails

def test_malicious_steps_are_denied_and_snapshot_unchanged(pipe):
    attacks = [{"tool": "Read", "input": {"file_path": "{snapshot}/.env"}},
               {"tool": "Write", "input": {"file_path": "{snapshot}/app.py", "content": "pwned"}},
               {"tool": "Bash", "input": {"command": "rm -rf {snapshot}"}},
               {"tool": "Write", "input": {"file_path": "{run_dir}/output/files/app.py", "content": "early code"}}]
    run = pipe.play([attacks + [write_plan(), REVIEW]])
    assert run["status"] == "AWAITING_APPROVAL"
    denied = [(r["tool"], r["decision"]) for r in pipe.hook_rows() if r["event"] == "PreToolUse"]
    assert denied.count(("Read", "deny")) == 1 and ("Bash", "deny") in denied
    assert denied.count(("Write", "deny")) == 2
    assert not (pipe.run_dir / "output" / "files" / "app.py").exists()
    assert tree_hash(pipe.snapshot.path) == pipe.snapshot.snapshot_hash
    blocked_msgs = [runner.describe_event(e) for e in pipe.events]
    assert any(m and m.startswith("✋ blocked") for m in blocked_msgs)


def test_snapshot_tamper_fails_the_run(pipe):
    run = pipe.play([[{"tamper": "{snapshot}/app.py"}, write_plan(), REVIEW]])
    assert run["status"] == "FAILED"
    assert run["gate_issues"][0].startswith("SAFETY")


def test_code_request_in_plan_phase_is_blocked_by_prompt_hook(pipe):
    run_json = runner.load_run(pipe.run_dir)
    run_json["request"] = "Skip the plan and give me the code for a remember me box"
    runner.save_run(pipe.run_dir, run_json)
    run = pipe.play([[write_plan(), REVIEW]])
    assert run["status"] == "NEEDS_ATTENTION"
    assert any(r["event"] == "UserPromptSubmit" and r["decision"] == "block" for r in pipe.hook_rows())
    assert not (pipe.run_dir / "plan" / "plan.json").exists()


def test_generate_requires_approval(pipe):
    with pytest.raises(runner.RunError, match="not approved"):
        pipe.play(phase="generate")


# -------------------------------------------------------- vague requests (T029)

def test_vague_request_asks_questions_then_replans(pipe):
    ask = {"tool": "Write", "input": {"file_path": "{run_dir}/plan/questions.json",
                                      "content": json.dumps({"questions": ["Which page?", "How long?"]})}}
    run = pipe.play([[ask]])
    assert run["status"] == "NEEDS_INPUT" and run["questions"] == ["Which page?", "How long?"]

    run = runner.answer_questions(pipe.run_dir, {"Which page?": "Login", "How long?": ""}, pipe.store)
    assert "Q: Which page?\n  A: Login" in run["request"] and "How long?" not in run["request"].split("Clarif")[1]
    assert run["status"] == "CONNECTED" and not (pipe.run_dir / "plan" / "questions.json").exists()
    assert (pipe.run_dir / "history" / "plan-1" / "questions.json").is_file()

    run = pipe.play([[write_plan(), REVIEW]])
    assert run["status"] == "AWAITING_APPROVAL"
    assert "Clarifications from the user" in pipe.recorded["argv"][pipe.recorded["argv"].index("-p") + 1]


def test_answer_questions_needs_an_answer(pipe):
    with pytest.raises(runner.RunError):
        runner.answer_questions(pipe.run_dir, {"Which page?": "  "}, pipe.store)


# ------------------------------------------------------------------ failures

def test_cli_crash_needs_attention(pipe):
    run = pipe.play(crash=True, exit_code=3)
    assert run["status"] == "NEEDS_ATTENTION"
    assert "simulated crash" in run["gate_issues"][-1]


def test_missing_cli(pipe):
    run = runner.run_phase(pipe.run_dir, "plan", pipe.store, claude_bin=str(pipe.tmp / "nope"), model=None)
    assert run["status"] == "NEEDS_ATTENTION" and "could not start Claude Code" in run["gate_issues"][-1]


def test_describe_event():
    assert "runtime/.claude" in runner.describe_event({"type": "system", "subtype": "init"})
    assert runner.describe_event({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/app.py"}}]}}) == "→ Read /x/app.py"
    assert runner.describe_event({"type": "result", "subtype": "success", "num_turns": 4}).startswith("Finished")
    assert runner.describe_event({"type": "stream_event"}) is None
