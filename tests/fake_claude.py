#!/usr/bin/env python3
"""A stand-in for `claude -p` that replays a scripted session through the REAL SpecForge hooks.

It behaves like Claude Code where it matters for the pipeline:
  - loads hooks only from <cwd>/.claude/settings.json (what `--setting-sources project` does)
  - runs SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, SubagentStop and Stop hooks as
    subprocesses with JSON on stdin and $CLAUDE_PROJECT_DIR set, honouring deny/block decisions
  - when Stop blocks, plays the next scripted turn (or idles) and tries to stop again
  - prints stream-json events like `claude -p --output-format stream-json --verbose`

Env:
  FAKE_CLAUDE_SCRIPT  JSON file: {"turns": [[step, ...], ...], "exit_code": 0, "crash": false}
  FAKE_CLAUDE_RECORD  where to write {"argv", "cwd", "env"} for assertions

Steps: {"tool": "Write"|"Read"|"Edit"|"Bash"|..., "input": {...}}
       {"subagent": "security-reviewer", "report": "...", "save_to": "<path>"}
       {"tamper": "<path>"}   # writes WITHOUT going through hooks (simulates a hook bypass)
Strings may use {run_dir} and {snapshot}.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

STOP_HOOK_CAP = 8  # Claude Code's own cap on consecutive Stop-hook continuations
SESSION = "fake-" + uuid.uuid4().hex[:8]


def emit(event: dict) -> None:
    print(json.dumps(event), flush=True)


def load_hooks(cwd: Path) -> dict:
    settings = cwd / ".claude" / "settings.json"
    return json.loads(settings.read_text()).get("hooks", {}) if settings.is_file() else {}


def run_hooks(hooks: dict, cwd: Path, event: str, payload: dict, match: str | None = None) -> list[dict]:
    """Run every matching hook command; return parsed results [{code, out, stderr}]."""
    results = []
    for group in hooks.get(event, []):
        matcher = group.get("matcher") or ""
        if match is not None and matcher and matcher != "*" and not re.fullmatch(matcher, match):
            continue
        for h in group.get("hooks", []):
            data = {"session_id": SESSION, "transcript_path": "/dev/null", "cwd": str(cwd),
                    "permission_mode": "acceptEdits", "hook_event_name": event, **payload}
            proc = subprocess.run(["sh", "-c", h["command"]], input=json.dumps(data), capture_output=True, text=True,
                                  cwd=cwd, env={**os.environ, "CLAUDE_PROJECT_DIR": str(cwd)},
                                  timeout=h.get("timeout", 60))
            out = None
            if proc.stdout.strip():
                try:
                    out = json.loads(proc.stdout)
                except ValueError:
                    out = None
            results.append({"code": proc.returncode, "out": out, "stderr": proc.stderr})
    return results


def blocked(results: list[dict]) -> str | None:
    for r in results:
        if r["code"] == 2:
            return r["stderr"] or "blocked"
        out = r["out"] or {}
        if out.get("decision") == "block":
            return out.get("reason", "blocked")
        if (out.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny":
            return out["hookSpecificOutput"].get("permissionDecisionReason", "denied")
    return None


def execute(tool: str, inp: dict) -> str:
    """Actually perform the (allowed) tool call."""
    if tool == "Write":
        p = Path(inp["file_path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(inp["content"])
        return f"File created successfully at: {p}"
    if tool == "Edit":
        p = Path(inp["file_path"])
        p.write_text(p.read_text().replace(inp["old_string"], inp["new_string"], 1))
        return f"The file {p} has been updated."
    if tool == "Read":
        return Path(inp["file_path"]).read_text()
    return "(fake: tool not executed)"


def subst(obj, mapping: dict):
    if isinstance(obj, str):
        for k, v in mapping.items():
            obj = obj.replace("{" + k + "}", v)
        return obj
    if isinstance(obj, list):
        return [subst(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: subst(v, mapping) for k, v in obj.items()}
    return obj


def main() -> int:
    cwd = Path.cwd()
    argv = sys.argv[1:]
    if rec := os.environ.get("FAKE_CLAUDE_RECORD"):
        Path(rec).write_text(json.dumps({"argv": argv, "cwd": str(cwd), "env": {
            k: os.environ.get(k) for k in ("SPECFORGE_RUN_DIR", "SPECFORGE_DB", "SPECFORGE_MAX_GATE_BLOCKS",
                                           "ANTHROPIC_API_KEY", "GITHUB_TOKEN")}}))
    script = json.loads(Path(os.environ["FAKE_CLAUDE_SCRIPT"]).read_text())
    if script.get("crash"):
        print("fake claude: simulated crash", file=sys.stderr)
        return script.get("exit_code", 1)

    run_dir = os.environ.get("SPECFORGE_RUN_DIR", "")
    snapshot = ""
    if run_dir and (Path(run_dir) / "run.json").is_file():
        snapshot = json.loads((Path(run_dir) / "run.json").read_text()).get("snapshot_dir", "")
    turns = subst(script.get("turns", []), {"run_dir": run_dir, "snapshot": snapshot})
    prompt = argv[argv.index("-p") + 1] if "-p" in argv else ""
    hooks = load_hooks(cwd)

    emit({"type": "system", "subtype": "init", "session_id": SESSION, "cwd": str(cwd)})
    run_hooks(hooks, cwd, "SessionStart", {"source": "startup"}, match="startup")
    reason = blocked(run_hooks(hooks, cwd, "UserPromptSubmit", {"prompt": prompt}))
    if reason:
        emit({"type": "result", "subtype": "success", "is_error": False, "num_turns": 0, "session_id": SESSION,
              "result": f"Prompt blocked by hook: {reason}"})
        return 0

    num_turns = 0
    stop_active = False
    continuations = 0
    turn_index = 0
    while True:
        steps = turns[turn_index] if turn_index < len(turns) else []
        turn_index += 1
        num_turns += 1
        for step in steps:
            if "tamper" in step:
                Path(step["tamper"]).write_text("tampered")
                continue
            if "subagent" in step:
                reason = blocked(run_hooks(hooks, cwd, "SubagentStop", {
                    "agent_type": step["subagent"], "agent_id": "a1", "stop_hook_active": False,
                    "last_assistant_message": step["report"]}, match=step["subagent"]))
                emit({"type": "assistant", "message": {"content": [{"type": "text",
                      "text": f"subagent {step['subagent']} " + ("sent back" if reason else "done")}]}})
                if step.get("save_to"):
                    step = {"tool": "Write", "input": {"file_path": step["save_to"], "content": step["report"]}}
                else:
                    continue
            tool, inp = step["tool"], step["input"]
            tid = "toolu_" + uuid.uuid4().hex[:8]
            emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": tool,
                                                                "input": inp}]}})
            deny = blocked(run_hooks(hooks, cwd, "PreToolUse", {"tool_name": tool, "tool_input": inp,
                                                                 "tool_use_id": tid}, match=tool))
            if deny:
                emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                               "is_error": True, "content": deny}]}})
                continue
            try:
                output = execute(tool, inp)
                is_error = False
            except OSError as exc:
                output, is_error = str(exc), True
            emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                           "is_error": is_error, "content": output[:2000]}]}})
            run_hooks(hooks, cwd, "PostToolUse", {"tool_name": tool, "tool_input": inp, "tool_use_id": tid,
                                                  "tool_response": {"output": output[:2000]}}, match=tool)
        reason = blocked(run_hooks(hooks, cwd, "Stop", {"stop_hook_active": stop_active,
                                                        "last_assistant_message": "done"}))
        if not reason or continuations >= STOP_HOOK_CAP:
            break
        stop_active = True
        continuations += 1

    emit({"type": "result", "subtype": "success", "is_error": False, "num_turns": num_turns,
          "session_id": SESSION, "duration_ms": 1, "result": "done"})
    return script.get("exit_code", 0)


if __name__ == "__main__":
    sys.exit(main())
