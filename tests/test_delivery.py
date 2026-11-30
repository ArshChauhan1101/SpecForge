"""T030: diffs, combined patch, zip (FR-016..FR-018)."""

from __future__ import annotations

import json
import shutil
import subprocess
import zipfile

import pytest

from specforge import delivery, runner
from specforge.repo import tree_hash
from tests.helpers import valid_plan
from tests.pipeline import REVIEW, generate_steps, generated_files, write_plan


def deliver(pipe, plan=None, files=None):
    run = pipe.play([[write_plan(plan), REVIEW]])
    assert run["status"] == "AWAITING_APPROVAL", run["gate_issues"]
    sha = runner.approve(pipe.run_dir, pipe.store)["plan_sha256"]
    steps = generate_steps(pipe.snapshot.path, sha, files)
    if plan is not None:   # manifest must follow the custom plan
        manifest = {"plan_sha256": sha, "changes": [
            {"path": f["path"], "change": f["change"], "requirement_ids": f["requirement_ids"], "summary": "x"}
            for f in plan["impacted_files"]]}
        steps[-1]["input"]["content"] = json.dumps(manifest)
    run = pipe.play([steps], phase="generate")
    assert run["status"] == "DELIVERED", run["gate_issues"]
    return delivery.build(pipe.run_dir)


def test_per_file_diffs_and_contents(pipe):
    d = deliver(pipe)
    by_path = {f.path: f for f in d.files}
    assert set(by_path) == {"templates/login.html", "app.py", "tests/test_remember_me.py"}
    html = by_path["templates/login.html"]
    assert html.change == "modify" and html.requirement_ids == ["FR-01"]
    assert '+      <label><input name="remember" type="checkbox"> Remember me</label>' in html.diff
    assert html.new_content == generated_files(pipe.snapshot.path)["templates/login.html"]
    new = by_path["tests/test_remember_me.py"]
    assert new.old_content is None and "new file mode" in new.diff


def test_patch_applies_and_reproduces_the_files(pipe, tmp_path):
    d = deliver(pipe)
    work = tmp_path / "apply"
    shutil.copytree(pipe.snapshot.path, work)
    subprocess.run(["git", "apply", "-p1", str(d.patch_path)], cwd=work, check=True)
    for rel, content in generated_files(pipe.snapshot.path).items():
        assert (work / rel).read_text() == content
    assert tree_hash(pipe.snapshot.path) == pipe.snapshot.snapshot_hash   # FR-018: snapshot untouched


def test_zip_contents(pipe):
    d = deliver(pipe)
    with zipfile.ZipFile(d.zip_path) as z:
        names = set(z.namelist())
        assert {"files/app.py", "files/templates/login.html", "files/tests/test_remember_me.py",
                "changes.patch", "PLAN.md", "README.txt"} <= names
        assert z.read("changes.patch").decode() == d.patch
        assert "git apply" in z.read("README.txt").decode()
        assert not any(n.endswith(".env") for n in names)


def test_delete_is_handled(pipe):
    plan = valid_plan()
    plan["impacted_files"].append({"path": "static/app.js", "change": "delete", "location": "whole file",
                                   "reason": "Button disabling moves to the template", "requirement_ids": ["FR-01"]})
    d = deliver(pipe, plan=plan)
    gone = next(f for f in d.files if f.path == "static/app.js")
    assert gone.new_content is None and "deleted file mode" in gone.diff
    with zipfile.ZipFile(d.zip_path) as z:
        assert "files/static/app.js" not in z.namelist()
        assert "static/app.js" in z.read("README.txt").decode()


def test_build_refuses_before_delivery(pipe):
    with pytest.raises(delivery.DeliveryError, match="only packaged after"):
        delivery.build(pipe.run_dir)
