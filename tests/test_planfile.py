"""T028: plan file load / validate / hash / render (FR-006, FR-015)."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from specforge import planfile
from tests.helpers import valid_plan

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def write(run_dir: Path, plan) -> Path:
    (run_dir / "plan").mkdir(parents=True, exist_ok=True)
    p = run_dir / "plan" / "plan.json"
    p.write_text(plan if isinstance(plan, str) else json.dumps(plan))
    return p


def test_load_validate_and_hash(tmp_path):
    snap = tmp_path / "snap"
    shutil.copytree(SAMPLE_REPO, snap)
    p = write(tmp_path / "run", valid_plan())
    plan = planfile.load(tmp_path / "run")
    assert plan["title"] and planfile.validate(plan, snap) == []
    assert planfile.sha256(tmp_path / "run") == hashlib.sha256(p.read_bytes()).hexdigest()


def test_invalid_plan_uses_hook_rules(tmp_path):
    plan = valid_plan()
    del plan["impact"]["database"]
    plan["impacted_files"][0]["path"] = "templates/nope.html"
    issues = planfile.validate(plan, SAMPLE_REPO)
    assert any("impact.database" in i for i in issues)
    assert any("does not exist in the repository snapshot" in i for i in issues)


def test_missing_or_broken_plan(tmp_path):
    assert planfile.load(tmp_path) is None and planfile.sha256(tmp_path) is None
    write(tmp_path, "{not json")
    assert planfile.load(tmp_path) is None


def test_questions(tmp_path):
    (tmp_path / "plan").mkdir()
    assert planfile.load_questions(tmp_path) == []
    (tmp_path / "plan" / "questions.json").write_text(json.dumps({"questions": ["Which page?", " "]}))
    assert planfile.load_questions(tmp_path) == ["Which page?"]


def test_markdown_has_every_section():
    plan = valid_plan()
    plan["security_risks"][0]["description"] = "a | pipe"
    md = planfile.to_markdown(plan, {"repo_url": "https://github.com/o/r", "commit": "a" * 40, "request": "x"})
    for heading in ("## Summary", "## Requirements", "## Impacted files", "### UI", "### Frontend", "### Backend",
                    "### Database", "## Security & data-leak risks", "## New variables",
                    "## Values that should be dynamic", "## Tests", "## Rollout", "**Rollback**", "## Assumptions"):
        assert heading in md, heading
    assert "| FR-01 |" in md and "`templates/login.html`" in md and "HIGH" in md
    assert "a \\| pipe" in md                       # table cells escaped
    assert "`REMEMBER_ME_DAYS`" in md


def test_markdown_tolerates_partial_plan():
    md = planfile.to_markdown({"title": "T"})
    assert md.startswith("# T") and "_None._" in md
