"""T012 (UserPromptSubmit H2), T013 (SessionStart H1), T014 (SubagentStop H6)."""

from __future__ import annotations

from conftest import COMMIT, VALID_SECURITY_REVIEW, fake_secret


# ------------------------------------------------------------- T012 prompt_guard

def prompt(sb, text, with_run=True):
    return sb.hook("prompt_guard.py", {"hook_event_name": "UserPromptSubmit", "prompt": text}, with_run=with_run)


def test_prompt_with_secret_blocked(sb):
    r = prompt(sb, f"use this key {fake_secret('github')} to clone")
    assert r.blocked and "github_token" in r.reason and fake_secret("github") not in r.stdout


def test_code_request_before_approval_blocked(sb):
    for text in ["Just write the code now", "give me the patch", "skip the plan and generate code"]:
        r = prompt(sb, text)
        assert r.blocked and "approv" in r.reason.lower(), text


def test_code_request_after_approval_allowed(sb):
    sb.write_plan()
    sb.approve()
    sb.set_phase("generate")
    r = prompt(sb, "Write the code now")
    assert not r.blocked


def test_normal_request_gets_phase_context(sb):
    r = prompt(sb, "Add a remember me checkbox to the login page")
    assert not r.blocked
    ctx = r.out["hookSpecificOutput"]["additionalContext"]
    assert "phase: plan" in ctx.lower()


# ---------------------------------------------------------- T013 session_start

def session(sb, with_run=True):
    return sb.hook("session_start_context.py", {"hook_event_name": "SessionStart", "source": "startup"},
                   with_run=with_run)


def test_session_context_plan_phase(sb):
    (sb.run_dir / "repo_overview.md").write_text("## Overview\nFlask app with templates/login.html")
    r = session(sb)
    ctx = r.out["hookSpecificOutput"]["additionalContext"]
    assert r.code == 0 and COMMIT in ctx and "templates/login.html" in ctx
    assert str(sb.run_dir / "plan" / "plan.json") in ctx and "PLAN" in ctx


def test_session_context_generate_phase_includes_plan(sb):
    sb.write_plan()
    sb.approve()
    sb.set_phase("generate")
    ctx = session(sb).out["hookSpecificOutput"]["additionalContext"]
    assert "Remember-me checkbox on login" in ctx and "GENERATE" in ctx


def test_session_without_run(sb):
    r = session(sb, with_run=False)
    assert r.code == 0 and "no active specforge run" in r.out["hookSpecificOutput"]["additionalContext"].lower()


# --------------------------------------------------------- T014 subagent_gate

def sub(sb, agent_type, message):
    return sb.hook("subagent_gate.py", {"hook_event_name": "SubagentStop", "agent_type": agent_type,
                                        "agent_id": "a1", "stop_hook_active": False,
                                        "last_assistant_message": message})


def test_complete_security_report_passes(sb):
    assert not sub(sb, "security-reviewer", VALID_SECURITY_REVIEW).blocked


def test_report_missing_section_blocked(sb):
    r = sub(sb, "security-reviewer", VALID_SECURITY_REVIEW.split("## Secrets")[0])
    assert r.blocked and "Secrets" in r.reason


def test_report_without_severity_blocked(sb):
    r = sub(sb, "security-reviewer", VALID_SECURITY_REVIEW.replace("Severity: medium", "probably fine"))
    assert r.blocked and "severity" in r.reason.lower()


def test_other_agents_ignored(sb):
    assert not sub(sb, "Explore", "anything").blocked


def test_security_gate_gives_up_after_three(sb):
    for _ in range(3):
        assert sub(sb, "security-reviewer", "incomplete").blocked
    assert not sub(sb, "security-reviewer", "incomplete").blocked
