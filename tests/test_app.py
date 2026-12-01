"""T037: the Streamlit window end to end (AppTest + fake Claude CLI): connect → plan → approve → code → logs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from specforge import config
from tests.pipeline import EXPLORE, REVIEW, ROOT, generate_steps, make_origin, write_plan

APP = str(ROOT / "app.py")


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{ROOT / 'tests' / 'fake_claude.py'}' \"$@\"\n")
    fake.chmod(0o755)
    monkeypatch.setenv("SPECFORGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SPECFORGE_CLAUDE_BIN", str(fake))
    monkeypatch.setenv("GITHUB_TOKEN", "")             # never fall back to the developer's real .env
    monkeypatch.setenv("FAKE_CLAUDE_SCRIPT", str(tmp_path / "script.json"))
    monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(tmp_path / "record.json"))
    return tmp_path


def script(tmp: Path, turns) -> None:
    (tmp / "script.json").write_text(json.dumps({"turns": turns}))


def click(at: AppTest, label: str) -> AppTest:
    [btn] = [b for b in at.button if b.label == label]
    return btn.click().run()


def texts(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [s.value for s in at.success] + [i.value for i in at.info] \
        + [w.value for w in at.warning] + [e.value for e in at.error] + [c.value for c in at.caption]
    return "\n".join(str(p) for p in parts)


def test_full_flow(env):
    at = AppTest.from_file(APP, default_timeout=90).run()
    assert not at.exception
    at.text_input[0].input(make_origin(env))
    at = click(at, "Connect")
    assert not at.exception and "read-only" in texts(at)

    script(env, [EXPLORE + [write_plan(), REVIEW]])
    at.text_area[0].input("Add a remember me checkbox to the login page")
    at = click(at, "Create plan")
    assert not at.exception, at.exception
    t = texts(at)
    assert "Plan ready for your review" in t and "## Impacted files" in t and "## Security & data-leak risks" in t

    at = click(at, "✅ Approve plan")
    assert not at.exception and "Plan approved" in texts(at)

    [run_dir] = list((env / "data" / "runs").iterdir())
    run = json.loads((run_dir / "run.json").read_text())
    snapshot = Path(run["snapshot_dir"])
    script(env, [generate_steps(snapshot, run["plan_sha256"])])
    at = click(at, "⚙️ Generate code")
    assert not at.exception, at.exception
    assert "Suggested code is ready" in texts(at)
    assert any("app.py" in e.label for e in at.expander)
    assert any("Remember me" in c.value for c in at.code)       # a diff/full file is shown

    logs = AppTest.from_file(APP, default_timeout=60)
    logs.query_params["view"] = "logs"
    logs.query_params["run"] = run["run_id"]
    logs.run()
    assert not logs.exception, logs.exception
    assert "Hook log" in [t.value for t in logs.title]
    metrics = {m.label: m.value for m in logs.metric}
    assert int(metrics["Checks"]) > 0
    assert len(logs.dataframe) == 1


def test_request_changes_and_discard(env):
    at = AppTest.from_file(APP, default_timeout=90).run()
    at.text_input[0].input(make_origin(env))
    at = click(at, "Connect")
    script(env, [[write_plan(), REVIEW]])
    at.text_area[0].input("Add remember me")
    at = click(at, "Create plan")
    at.text_area(key="feedback").input("Also add a logout button")
    at = click(at, "Send back to Claude")
    assert not at.exception, at.exception
    rec = json.loads((env / "record.json").read_text())
    assert "Also add a logout button" in rec["argv"][rec["argv"].index("-p") + 1]
    assert "Plan ready for your review" in texts(at)
    at = click(at, "🗑️ Discard")
    assert "discarded" in texts(at)


def test_bad_url_shows_error(env):
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.text_input[0].input("https://example.com/not/github")
    at = click(at, "Connect")
    assert not at.exception
    assert "GitHub repository URL" in texts(at)


def test_empty_logs(env):
    at = AppTest.from_file(APP, default_timeout=30)
    at.query_params["view"] = "logs"
    at.run()
    assert not at.exception and "No hook activity yet" in texts(at)


def test_github_token_reads_only_that_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    f = tmp_path / ".env"
    f.write_text("OTHER_KEY=nope\nexport GITHUB_TOKEN='tok-123'\n")
    assert config.github_token(f) == "tok-123"
    f.write_text("OTHER_KEY=nope\n")
    assert config.github_token(f) is None
    assert config.github_token(tmp_path / "missing") is None
    monkeypatch.setenv("GITHUB_TOKEN", "")
    f.write_text("GITHUB_TOKEN=tok-123\n")
    assert config.github_token(f) is None              # an explicit (empty) env var wins
