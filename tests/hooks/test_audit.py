"""T015 — every hook writes exactly one audit row, and no secret value ever lands in the log."""

from __future__ import annotations

from conftest import fake_secret


def test_each_hook_writes_one_row(sb):
    sb.tool("Read", file_path=str(sb.snapshot / "app.py"))
    sb.tool("Write", file_path=str(sb.snapshot / "app.py"), content="x")
    sb.hook("prompt_guard.py", {"hook_event_name": "UserPromptSubmit", "prompt": "Add remember me"})
    sb.hook("session_start_context.py", {"hook_event_name": "SessionStart", "source": "startup"})
    sb.hook("post_tool_check.py", {"hook_event_name": "PostToolUse", "tool_name": "Read",
                                   "tool_input": {"file_path": "x"}, "tool_response": {"content": "ok"}})
    sb.hook("stop_gate.py", {"hook_event_name": "Stop", "stop_hook_active": False})
    sb.hook("subagent_gate.py", {"hook_event_name": "SubagentStop", "agent_type": "Explore"})
    rows = sb.events()
    assert [r["event"] for r in rows] == ["PreToolUse", "PreToolUse", "UserPromptSubmit", "SessionStart",
                                          "PostToolUse", "Stop", "SubagentStop"]
    assert [r["decision"] for r in rows[:2]] == ["allow", "deny"]
    assert all(r["run_id"] == "run1" and r["session_id"] == "sess1" for r in rows)
    assert all(r["latency_ms"] >= 0 for r in rows)
    assert rows[1]["tool"] == "Write" and "read-only" in rows[1]["reason"]


def test_no_secret_values_in_log(sb):
    s = fake_secret("aws")
    sb.hook("prompt_guard.py", {"hook_event_name": "UserPromptSubmit", "prompt": f"key {s}"})
    sb.tool("Bash", command=f"echo {s} > /tmp/x")
    sb.hook("post_tool_check.py", {"hook_event_name": "PostToolUse", "tool_name": "Bash",
                                   "tool_input": {"command": "git log -p"}, "tool_response": {"stdout": s}})
    dump = repr(sb.events())
    assert s not in dump and "[REDACTED]" in dump
