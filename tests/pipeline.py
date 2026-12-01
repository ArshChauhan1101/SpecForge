"""Offline pipeline harness: a sample snapshot, a store and tests/fake_claude.py standing in for `claude`."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from specforge import runner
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


# ----------------------------------------------------- generated code for valid_plan()

def generated_files(snapshot: Path) -> dict[str, str]:
    """New contents for each file in valid_plan(): a working 'remember me' change."""
    login = (snapshot / "templates" / "login.html").read_text().replace(
        '      <button type="submit">Sign in</button>',
        '      <label><input name="remember" type="checkbox"> Remember me</label>\n'
        '      <button type="submit">Sign in</button>')
    app = (snapshot / "app.py").read_text().replace(
        'app.secret_key = "dev-only-change-me"  # intentionally hard-coded: SpecForge should flag this\n',
        'app.secret_key = "dev-only-change-me"  # intentionally hard-coded: SpecForge should flag this\n'
        'REMEMBER_ME_DAYS = int(os.environ.get("REMEMBER_ME_DAYS", "30"))\n'
        'app.permanent_session_lifetime = timedelta(days=REMEMBER_ME_DAYS)\n').replace(
        '            session["user_id"] = user["id"]\n',
        '            session["user_id"] = user["id"]\n'
        '            session.permanent = request.form.get("remember") == "on"\n').replace(
        '"""Tiny Flask app used as SpecForge\'s sample target repository."""\n',
        '"""Tiny Flask app used as SpecForge\'s sample target repository."""\nimport os\n'
        'from datetime import timedelta\n\n')
    test = ("from app import app\n\n\ndef test_login_has_checkbox():\n"
            "    assert b'name=\"remember\"' in app.test_client().get('/login').data\n")
    return {"templates/login.html": login, "app.py": app, "tests/test_remember_me.py": test}


def generate_steps(snapshot: Path, plan_sha: str, files: dict[str, str] | None = None) -> list[dict]:
    files = files if files is not None else generated_files(snapshot)
    steps = [{"tool": "Write", "input": {"file_path": "{run_dir}/output/files/" + rel, "content": content}}
             for rel, content in files.items()]
    plan = valid_plan()
    manifest = {"plan_sha256": plan_sha, "changes": [
        {"path": f["path"], "change": f["change"], "requirement_ids": f["requirement_ids"], "summary": f["reason"]}
        for f in plan["impacted_files"]]}
    steps.append({"tool": "Write", "input": {"file_path": "{run_dir}/output/changes.json",
                                             "content": json.dumps(manifest)}})
    return steps


def make_origin(tmp: Path) -> str:
    """A local bare git repo holding sample_repo; returns its file:// URL (stands in for GitHub)."""
    import subprocess

    work = tmp / "origin-work"
    shutil.copytree(SAMPLE_REPO, work)

    def git(*args: str, cwd: Path = work) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "-A", "-f")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    bare = tmp / "sample.git"
    git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp)
    return f"file://{bare}"
