"""The impact plan file: load, validate (with the hooks' own rules), hash, and render for review (FR-006, FR-015)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from specforge.hooklib import plan_rules


def plan_path(run_dir: Path) -> Path:
    return Path(run_dir) / "plan" / "plan.json"


def load(run_dir: Path) -> dict[str, Any] | None:
    p = plan_path(run_dir)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text())
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def validate(plan: Any, snapshot: Path | None) -> list[str]:
    """Same rules the PostToolUse/Stop hooks enforce (one implementation, shared)."""
    return plan_rules.validate_plan(plan, Path(snapshot) if snapshot else None)


def sha256(run_dir: Path) -> str | None:
    p = plan_path(run_dir)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def load_questions(run_dir: Path) -> list[str]:
    p = Path(run_dir) / "plan" / "questions.json"
    try:
        qs = json.loads(p.read_text()).get("questions") if p.is_file() else []
    except (ValueError, AttributeError):
        return []
    return [str(q) for q in qs or [] if str(q).strip()]


# ------------------------------------------------------------------------- render

def _cell(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        v = ", ".join(str(x) for x in v)
    elif isinstance(v, dict):
        v = json.dumps(v)
    return str("" if v is None else v).replace("|", "\\|").replace("\n", "<br>")


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    if not rows:
        return ["_None._", ""]
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out + [""]


def _items(xs: Any) -> list[dict]:
    return [x for x in xs if isinstance(x, dict)] if isinstance(xs, list) else []


def to_markdown(plan: dict[str, Any], run: dict[str, Any] | None = None) -> str:
    """A human-readable review document with every FR-006 section."""
    p = plan
    out = [f"# {p.get('title', 'Impact plan')}", ""]
    if run:
        out += [f"- **Repository**: {run.get('repo_url')} @ `{str(run.get('commit', ''))[:12]}`",
                f"- **Request**: {run.get('request')}", ""]
    out += ["## Summary", str(p.get("summary", "")), ""]

    out += ["## Requirements"]
    out += _table(["ID", "Requirement"], [[r.get("id"), r.get("text")] for r in _items(p.get("requirements"))])

    out += ["## Impacted files"]
    out += _table(["File", "Change", "Where", "Why", "Requirements"],
                  [[f"`{f.get('path')}`", f.get("change"), f.get("location"), f.get("reason"), f.get("requirement_ids")]
                   for f in _items(p.get("impacted_files"))])

    out += ["## Impact by layer"]
    impact = p.get("impact") if isinstance(p.get("impact"), dict) else {}
    for layer, label in (("ui", "UI"), ("frontend", "Frontend"), ("backend", "Backend"), ("database", "Database")):
        sec = impact.get(layer) if isinstance(impact.get(layer), dict) else {}
        out += [f"### {label}", str(sec.get("summary", "_missing_"))]
        out += [f"- {d}" for d in sec.get("details") or []]
        out.append("")

    out += ["## Security & data-leak risks"]
    out += _table(["ID", "Category", "Severity", "Risk", "Mitigation"],
                  [[r.get("id"), r.get("category"), str(r.get("severity", "")).upper(), r.get("description"),
                    r.get("mitigation")] for r in _items(p.get("security_risks"))])

    out += ["## New variables"]
    out += _table(["Name", "Type", "Scope", "Defined in", "Purpose"],
                  [[f"`{v.get('name')}`", v.get("type"), v.get("scope"), v.get("defined_in"), v.get("purpose")]
                   for v in _items(p.get("new_variables"))])

    out += ["## Values that should be dynamic"]
    out += _table(["Value", "Currently", "Recommendation", "Name"],
                  [[d.get("value"), d.get("currently"), d.get("recommendation"), f"`{d.get('name')}`"]
                   for d in _items(p.get("dynamic_values"))])

    out += ["## Tests"]
    out += _table(["Requirement", "Test", "File"],
                  [[t.get("requirement_id"), t.get("description"), f"`{t.get('file')}`"] for t in _items(p.get("tests"))])

    rollout = p.get("rollout") if isinstance(p.get("rollout"), dict) else {}
    out += ["## Rollout"]
    out += [f"{i}. {s}" for i, s in enumerate(rollout.get("steps") or [], 1)]
    out += ["", f"**Rollback**: {rollout.get('rollback', '_missing_')}", ""]

    out += ["## Assumptions"]
    out += [f"- {a}" for a in p.get("assumptions") or []] or ["_None._"]
    out.append("")
    if p.get("open_questions"):
        out += ["## Open questions"]
        out += [f"- {q}" for q in p["open_questions"]]
        out.append("")
    return "\n".join(out)
