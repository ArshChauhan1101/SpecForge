"""T031: approval bound to the plan hash; request changes; discard (FR-012, FR-015)."""

from __future__ import annotations

import json

import pytest

from specforge import planfile, runner
from specforge.repo import tree_hash
from tests.helpers import valid_plan
from tests.pipeline import EXPLORE, REVIEW, generate_steps, write_plan


@pytest.fixture
def planned(pipe):
    run = pipe.play([EXPLORE + [write_plan(), REVIEW]])
    assert run["status"] == "AWAITING_APPROVAL"
    return pipe


def test_approve_writes_hash_and_records_it(planned):
    run = runner.approve(planned.run_dir, planned.store)
    approval = json.loads((planned.run_dir / "approval.json").read_text())
    assert approval["plan_sha256"] == planfile.sha256(planned.run_dir) == run["plan_sha256"]
    assert approval["approved_by"] == "local-user" and approval["edited"] is False
    assert run["status"] == "APPROVED"
    with planned.store.connect() as conn:
        rows = conn.execute("SELECT plan_sha256, edited FROM approvals").fetchall()
    assert [tuple(r) for r in rows] == [(approval["plan_sha256"], 0)]


def test_cannot_approve_without_a_ready_plan(pipe):
    with pytest.raises(runner.RunError, match="Nothing to approve"):
        runner.approve(pipe.run_dir, pipe.store)


def test_approve_edited_plan_keeps_original_version(planned):
    edited = valid_plan()
    edited["summary"] = "Reviewer-edited summary."
    run = runner.approve(planned.run_dir, planned.store, edited_plan=edited)
    assert planfile.load(planned.run_dir)["summary"] == "Reviewer-edited summary."
    assert json.loads((planned.run_dir / "approval.json").read_text())["edited"] is True
    assert run["plan_sha256"] == planfile.sha256(planned.run_dir)
    original = json.loads((planned.run_dir / "history" / "plan-1" / "plan.json").read_text())
    assert original["summary"] != "Reviewer-edited summary."


def test_invalid_edit_is_rejected_and_nothing_written(planned):
    before = planfile.sha256(planned.run_dir)
    bad = valid_plan()
    bad["impacted_files"][0]["path"] = "nope.html"
    with pytest.raises(runner.RunError, match="does not exist"):
        runner.approve(planned.run_dir, planned.store, edited_plan=bad)
    assert planfile.sha256(planned.run_dir) == before and not (planned.run_dir / "approval.json").exists()


def test_approved_plan_generates_and_delivers(planned):
    sha = runner.approve(planned.run_dir, planned.store)["plan_sha256"]
    run = planned.play([generate_steps(planned.snapshot.path, sha)], phase="generate")
    assert run["status"] == "DELIVERED", run["gate_issues"]
    assert (planned.run_dir / "output" / "delivery" / "changes.patch").is_file()
    assert (planned.run_dir / "output" / "delivery" / "changes.zip").is_file()
    assert tree_hash(planned.snapshot.path) == planned.snapshot.snapshot_hash
    rows = planned.hook_rows()
    assert any(r["event"] == "Stop" and "DELIVERED" in (r["reason"] or "") for r in rows)


def test_plan_edited_after_approval_blocks_generation_in_the_hook(planned):
    """Approval is valid when the run starts; the plan changes mid-run → H3 denies code output."""
    sha = runner.approve(planned.run_dir, planned.store)["plan_sha256"]
    steps = [{"tool": "Edit", "input": {"file_path": "{run_dir}/plan/plan.json", "old_string": "Remember",
                                        "new_string": "Forget"}},            # agent may not touch the plan
             {"tamper": "{run_dir}/plan/plan.json"}]                          # plan changes anyway
    run = planned.play([steps + generate_steps(planned.snapshot.path, sha)], phase="generate")
    pre = [(r["tool"], r["decision"], r["reason"]) for r in planned.hook_rows() if r["event"] == "PreToolUse"
           and r["tool"] in ("Edit", "Write")][-5:]
    assert pre[0][1] == "deny" and "frozen" in pre[0][2]
    assert all(d == "deny" and "no valid approval" in reason for _, d, reason in pre[1:])
    assert run["status"] == "FAILED"
    assert not list((planned.run_dir / "output" / "files").rglob("*.py"))


def test_generate_refused_up_front_when_plan_changed(planned):
    runner.approve(planned.run_dir, planned.store)
    p = planfile.plan_path(planned.run_dir)
    p.write_text(p.read_text().replace("Remember", "Forget"))
    with pytest.raises(runner.RunError, match="not approved"):
        planned.play(phase="generate")


def test_request_changes_replans_with_feedback(planned):
    runner.approve(planned.run_dir, planned.store)
    run = runner.request_changes(planned.run_dir, "Also add a logout button", planned.store)
    assert run["status"] == "CONNECTED" and not (planned.run_dir / "approval.json").exists()
    assert "Changes requested by the reviewer:\nAlso add a logout button" in run["request"]
    assert (planned.run_dir / "history" / "plan-1" / "plan.json").is_file()
    assert not planfile.plan_path(planned.run_dir).exists()
    run = planned.play([[write_plan(), REVIEW]])
    assert run["status"] == "AWAITING_APPROVAL"
    prompt = planned.recorded["argv"][planned.recorded["argv"].index("-p") + 1]
    assert "Also add a logout button" in prompt and "history/plan-1/plan.json" in prompt


def test_request_changes_needs_feedback(planned):
    with pytest.raises(runner.RunError):
        runner.request_changes(planned.run_dir, "  ", planned.store)


def test_discard(planned):
    run = runner.discard(planned.run_dir, planned.store)
    assert run["status"] == "DISCARDED"
    with pytest.raises(runner.RunError):
        runner.approve(planned.run_dir, planned.store)
