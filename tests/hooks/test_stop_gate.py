"""T011 — Stop gate (H5): the automatic fix loop for both phases. Covers FR-008, FR-013, FR-017."""

from __future__ import annotations

import json

from conftest import fake_secret, valid_plan


def stop(sb, active=False):
    return sb.hook("stop_gate.py", {"hook_event_name": "Stop", "stop_hook_active": active,
                                    "last_assistant_message": "done"})


# ------------------------------------------------------------------ plan phase

def test_missing_plan_blocks_and_counts(sb):
    r = stop(sb)
    assert r.blocked and "plan.json" in r.reason
    assert sb.load()["gate_blocks"]["plan"] == 1


def test_gives_up_after_three_blocks(sb):
    for i in range(3):
        assert stop(sb, active=i > 0).blocked
    r = stop(sb, active=True)
    assert not r.blocked
    run = sb.load()
    assert run["status"] == "NEEDS_ATTENTION" and run["gate_issues"]


def test_missing_security_review_blocks(sb):
    sb.write_plan(review=None)
    r = stop(sb)
    assert r.blocked and "security_review.md" in r.reason


def test_valid_plan_moves_to_awaiting_approval(sb):
    sb.write_plan()
    r = stop(sb)
    assert not r.blocked and r.code == 0
    assert sb.load()["status"] == "AWAITING_APPROVAL"


def test_questions_instead_of_plan_needs_input(sb):
    (sb.run_dir / "plan" / "questions.json").write_text(json.dumps({"questions": ["Which page?"]}))
    assert not stop(sb).blocked
    assert sb.load()["status"] == "NEEDS_INPUT"


# -------------------------------------------------------------- generate phase

def setup_generate(sb, files=None, manifest_changes=None):
    sb.write_plan()
    sha = sb.approve()
    sb.set_phase("generate")
    out = sb.run_dir / "output"
    files = files if files is not None else {
        "templates/login.html": (sb.snapshot / "templates/login.html").read_text().replace(
            "<button", '<label><input type="checkbox" name="remember"> Remember me</label>\n      <button'),
        "app.py": (sb.snapshot / "app.py").read_text().replace(
            'session["user_id"] = user["id"]',
            'session["user_id"] = user["id"]\n            session.permanent = "remember" in request.form'),
        "tests/test_remember_me.py": "def test_req_fr_01():\n    assert True\n",
    }
    for rel, text in files.items():
        (out / "files" / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / "files" / rel).write_text(text)
    plan = valid_plan()
    changes = manifest_changes if manifest_changes is not None else [
        {"path": f["path"], "change": f["change"], "requirement_ids": f["requirement_ids"], "summary": f["reason"]}
        for f in plan["impacted_files"]]
    (out / "changes.json").write_text(json.dumps({"plan_sha256": sha, "changes": changes}))
    return sha


def test_valid_generation_delivers(sb):
    setup_generate(sb)
    r = stop(sb)
    assert not r.blocked, r.reason
    assert sb.load()["status"] == "DELIVERED"
    assert (sb.run_dir / "output" / "changes.patch").is_file()


def test_missing_planned_file_blocks(sb):
    setup_generate(sb)
    (sb.run_dir / "output" / "files" / "app.py").unlink()
    r = stop(sb)
    assert r.blocked and "app.py" in r.reason


def test_out_of_plan_file_blocks(sb):
    setup_generate(sb)
    (sb.run_dir / "output" / "files" / "models.py").write_text("x = 1\n")
    r = stop(sb)
    assert r.blocked and "models.py" in r.reason and "not in the approved plan" in r.reason


def test_manifest_mismatch_blocks(sb):
    plan = valid_plan()
    changes = [{"path": f["path"], "change": f["change"], "requirement_ids": ["FR-09"], "summary": "x"}
               for f in plan["impacted_files"]]
    setup_generate(sb, manifest_changes=changes)
    r = stop(sb)
    assert r.blocked and "FR-09" in r.reason


def test_secret_in_generated_code_blocks(sb):
    setup_generate(sb)
    f = sb.run_dir / "output" / "files" / "app.py"
    f.write_text(f.read_text() + f'\nAWS_KEY = "{fake_secret("aws")}"\n')
    r = stop(sb)
    assert r.blocked and "aws_access_key" in r.reason and fake_secret("aws") not in r.stdout


def test_syntax_error_blocks(sb):
    setup_generate(sb)
    (sb.run_dir / "output" / "files" / "app.py").write_text("def broken(:\n")
    r = stop(sb)
    assert r.blocked and "syntax" in r.reason.lower()


def test_edited_plan_after_approval_fails_run(sb):
    setup_generate(sb)
    plan_file = sb.run_dir / "plan" / "plan.json"
    plan_file.write_text(plan_file.read_text() + "\n")
    r = stop(sb)
    assert not r.blocked  # the agent cannot fix this — a human must re-approve
    assert sb.load()["status"] == "FAILED"


def test_no_run_allows_stop(sb):
    r = sb.hook("stop_gate.py", {"hook_event_name": "Stop", "stop_hook_active": False}, with_run=False)
    assert r.code == 0 and not r.blocked


def test_preexisting_secret_does_not_block_but_new_one_does(sb):
    """sample_repo/app.py already hard-codes secret_key: that's a plan finding, not a new leak."""
    setup_generate(sb)
    assert 'secret_key = "dev-only-change-me"' in (sb.run_dir / "output" / "files" / "app.py").read_text()
    assert not stop(sb).blocked
