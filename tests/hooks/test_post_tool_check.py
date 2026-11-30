"""T010 — PostToolUse checks (H4): plan lint on write, secret scan on outputs and tool results."""

from __future__ import annotations

import json

from conftest import fake_secret, valid_plan


def post(sb, tool, tool_input, tool_response=None):
    return sb.hook("post_tool_check.py", {"hook_event_name": "PostToolUse", "tool_name": tool,
                                          "tool_input": tool_input, "tool_response": tool_response or {},
                                          "tool_use_id": "t1"})


def test_valid_plan_passes_silently(sb):
    p = sb.write_plan()
    r = post(sb, "Write", {"file_path": str(p), "content": p.read_text()})
    assert r.code == 0 and r.out is None


def test_invalid_plan_is_sent_back_with_every_problem(sb):
    plan = valid_plan()
    del plan["impact"]["database"]                                   # missing section
    plan["impacted_files"][0]["path"] = "templates/signin.html"      # file does not exist
    plan["requirements"].append({"id": "FR-03", "text": "Unmapped requirement here"})  # no file, no test
    p = sb.write_plan(plan)
    r = post(sb, "Write", {"file_path": str(p), "content": p.read_text()})
    assert r.blocked
    assert "impact.database" in r.reason
    assert "templates/signin.html" in r.reason and "does not exist" in r.reason
    assert "FR-03" in r.reason and "no impacted file" in r.reason
    assert "FR-03" in r.reason and "no test" in r.reason


def test_unparseable_plan(sb):
    p = sb.run_dir / "plan" / "plan.json"
    p.write_text("{oops")
    r = post(sb, "Write", {"file_path": str(p), "content": "{oops"})
    assert r.blocked and "not valid JSON" in r.reason


def test_secret_in_output_file_blocked(sb):
    f = sb.run_dir / "output" / "files" / "config.py"
    f.write_text(f'STRIPE = "{fake_secret("stripe")}"\n')
    r = post(sb, "Write", {"file_path": str(f), "content": f.read_text()})
    assert r.blocked and "stripe_key" in r.reason and fake_secret("stripe") not in r.stdout


def test_secret_in_tool_output_flagged(sb):
    r = post(sb, "Bash", {"command": "git log -p"}, {"stdout": f"+AWS={fake_secret('aws')}", "stderr": ""})
    assert r.blocked and "aws_access_key" in r.reason
    assert fake_secret("aws") not in r.stdout


def test_clean_tool_output_passes(sb):
    assert post(sb, "Read", {"file_path": str(sb.snapshot / "app.py")}, {"content": "print('hi')"}).out is None


def test_plan_rules_catch_secret_paths_and_create_conflicts(sb):
    plan = valid_plan()
    plan["impacted_files"].append({"path": ".env", "change": "modify", "location": "top",
                                   "reason": "add var", "requirement_ids": ["FR-02"]})
    plan["impacted_files"].append({"path": "app.py", "change": "create", "location": "new",
                                   "reason": "dup", "requirement_ids": ["FR-02"]})
    p = sb.write_plan(plan)
    r = post(sb, "Write", {"file_path": str(p), "content": json.dumps(plan)})
    assert r.blocked and ".env.example" in r.reason and "already exists" in r.reason
