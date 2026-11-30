"""Deterministic validation shared by the PostToolUse and Stop hooks. Standard library only.

- validate_plan():         data-model.md "plan.json validation" rules
- check_security_report(): required sections + severities for the security-reviewer report
- validate_generation():   data-model.md "changes.json validation" rules, incl. `git apply --check`
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from _lib import find_new_secrets, find_secrets, is_secret_path

REQ_RE = re.compile(r"^FR-(\d{2,})$")
SR_RE = re.compile(r"^SR-\d{2,}$")
CHANGE_TYPES = {"modify", "create", "delete"}
LAYERS = ("ui", "frontend", "backend", "database")
RISK_CATEGORIES = {"data_leak", "authz", "authn", "input_validation", "secrets", "injection", "privacy",
                   "dependency", "none"}
SEVERITIES = {"low", "medium", "high", "critical"}
RECOMMENDATIONS = {"env", "config", "derived", "feature_flag"}
REQUIRED_KEYS = ("title", "summary", "request", "assumptions", "requirements", "impacted_files", "impact",
                 "new_variables", "dynamic_values", "security_risks", "tests", "rollout")


def _text(v: Any) -> bool:
    return isinstance(v, str) and v.strip() != ""


def safe_rel_path(p: Any) -> Optional[str]:
    """Return a normalized repo-relative POSIX path, or None if it is absolute / escapes the repo."""
    if not _text(p):
        return None
    pp = PurePosixPath(p.strip().replace("\\", "/"))
    if pp.is_absolute() or ".." in pp.parts or str(pp) in ("", "."):
        return None
    return str(pp)


# --------------------------------------------------------------------------- plan


def validate_plan(plan: Any, snapshot: Optional[Path]) -> list[str]:
    issues: list[str] = []
    if not isinstance(plan, dict):
        return ["plan.json must be a JSON object."]

    for key in REQUIRED_KEYS:
        if key not in plan:
            issues.append(f"Missing required section '{key}'.")
    for key in ("title", "summary"):
        if key in plan and not _text(plan[key]):
            issues.append(f"'{key}' must be a non-empty string.")

    # requirements
    reqs = plan.get("requirements") if isinstance(plan.get("requirements"), list) else []
    if "requirements" in plan and not reqs:
        issues.append("'requirements' must list at least one requirement.")
    req_ids: list[str] = []
    for i, r in enumerate(reqs, 1):
        rid = r.get("id") if isinstance(r, dict) else None
        if not isinstance(rid, str) or not REQ_RE.match(rid):
            issues.append(f"requirements[{i}] id {rid!r} must look like FR-01.")
            continue
        if rid in req_ids:
            issues.append(f"Duplicate requirement id {rid}.")
        req_ids.append(rid)
        if not _text(r.get("text")):
            issues.append(f"{rid} needs a 'text' description.")
    nums = [int(REQ_RE.match(r).group(1)) for r in req_ids]
    if nums and nums != list(range(1, len(nums) + 1)):
        issues.append(f"Requirement ids must be sequential from FR-01; got {', '.join(req_ids)}.")
    known = set(req_ids)

    # impacted files
    files = plan.get("impacted_files") if isinstance(plan.get("impacted_files"), list) else []
    if "impacted_files" in plan and not files:
        issues.append("'impacted_files' must list at least one file.")
    mapped: set[str] = set()
    seen_paths: set[str] = set()
    for i, f in enumerate(files, 1):
        if not isinstance(f, dict):
            issues.append(f"impacted_files[{i}] must be an object.")
            continue
        rel = safe_rel_path(f.get("path"))
        label = f"impacted_files[{i}] ({f.get('path')!r})"
        if rel is None:
            issues.append(f"{label}: path must be relative to the repository root without '..'.")
            continue
        if rel in seen_paths:
            issues.append(f"{label}: listed more than once.")
        seen_paths.add(rel)
        if is_secret_path(rel):
            issues.append(f"{label}: plans must not touch secret files; document new variables in "
                          f".env.example instead.")
        change = f.get("change")
        if change not in CHANGE_TYPES:
            issues.append(f"{label}: change must be one of modify/create/delete.")
        elif snapshot is not None:
            exists = (snapshot / rel).is_file()
            if change in ("modify", "delete") and not exists:
                issues.append(f"{label}: file does not exist in the repository snapshot "
                              f"(use change='create' for new files).")
            if change == "create" and (snapshot / rel).exists():
                issues.append(f"{label}: file already exists; use change='modify'.")
        for key in ("location", "reason"):
            if not _text(f.get(key)):
                issues.append(f"{label}: '{key}' is required (where in the file / why).")
        rids = f.get("requirement_ids")
        if not isinstance(rids, list) or not rids:
            issues.append(f"{label}: requirement_ids must list at least one FR id.")
            continue
        for rid in rids:
            if rid not in known:
                issues.append(f"{label}: references unknown requirement {rid}.")
            mapped.add(rid)
    for rid in req_ids:
        if rid not in mapped:
            issues.append(f"{rid} has no impacted file (every requirement must map to a file change).")

    # impact layers
    impact = plan.get("impact")
    if "impact" in plan:
        if not isinstance(impact, dict):
            issues.append("'impact' must be an object with ui/frontend/backend/database.")
        else:
            for layer in LAYERS:
                v = impact.get(layer)
                if not isinstance(v, dict):
                    issues.append(f"impact.{layer} is missing (write 'No impact: <reason>' if none).")
                elif not _text(v.get("summary")) or not isinstance(v.get("details", []), list):
                    issues.append(f"impact.{layer} needs a non-empty 'summary' and a 'details' list.")

    # variables
    for i, v in enumerate(plan.get("new_variables") or [], 1):
        for key in ("name", "type", "scope", "defined_in", "purpose"):
            if not isinstance(v, dict) or not _text(v.get(key)):
                issues.append(f"new_variables[{i}] needs '{key}'.")
                break
    for i, v in enumerate(plan.get("dynamic_values") or [], 1):
        if not isinstance(v, dict) or v.get("recommendation") not in RECOMMENDATIONS or not _text(v.get("name")):
            issues.append(f"dynamic_values[{i}] needs a 'name' and recommendation env/config/derived/feature_flag.")

    # security
    risks = plan.get("security_risks") if isinstance(plan.get("security_risks"), list) else []
    if "security_risks" in plan and not risks:
        issues.append("'security_risks' must contain at least one entry (or one 'none' entry with a reason).")
    cats = []
    for i, r in enumerate(risks, 1):
        if not isinstance(r, dict):
            issues.append(f"security_risks[{i}] must be an object.")
            continue
        label = f"security_risks[{i}] ({r.get('id')})"
        if not isinstance(r.get("id"), str) or not SR_RE.match(r["id"]):
            issues.append(f"{label}: id must look like SR-01.")
        if r.get("category") not in RISK_CATEGORIES:
            issues.append(f"{label}: category must be one of {', '.join(sorted(RISK_CATEGORIES))}.")
        if r.get("category") != "none" and r.get("severity") not in SEVERITIES:
            issues.append(f"{label}: severity must be low/medium/high/critical.")
        for key in ("description", "mitigation"):
            if not _text(r.get(key)):
                issues.append(f"{label}: '{key}' is required.")
        cats.append(r.get("category"))
    if "none" in cats and len(cats) > 1:
        issues.append("A 'none' security risk entry must be the only entry.")

    # tests
    tests = plan.get("tests") if isinstance(plan.get("tests"), list) else []
    if "tests" in plan and not tests:
        issues.append("'tests' must list at least one test.")
    tested = {t.get("requirement_id") for t in tests if isinstance(t, dict)}
    for rid in req_ids:
        if rid not in tested:
            issues.append(f"{rid} has no test in 'tests'.")
    for t in tests:
        if isinstance(t, dict) and t.get("requirement_id") not in known:
            issues.append(f"tests entry references unknown requirement {t.get('requirement_id')}.")

    # rollout
    rollout = plan.get("rollout")
    if "rollout" in plan and (not isinstance(rollout, dict) or not rollout.get("steps")
                              or not _text(rollout.get("rollback"))):
        issues.append("'rollout' needs at least one step and a 'rollback' description.")

    # never copy secrets into the plan
    kinds = find_secrets(json.dumps(plan))
    if kinds:
        issues.append(f"The plan contains secret-like values ({', '.join(kinds)}); describe them, never copy them.")
    return issues


# ---------------------------------------------------------------- security report

REPORT_SECTIONS = (
    ("Data leak risks", re.compile(r"data[\s_-]*leak", re.I)),
    ("Authentication & authorization", re.compile(r"\bauth", re.I)),
    ("Input validation", re.compile(r"input[\s_-]*validation", re.I)),
    ("Secrets", re.compile(r"secret", re.I)),
)
SEVERITY_RE = re.compile(r"severity\s*[:=-]\s*(low|medium|high|critical|none)\b", re.I)
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*(.+?)\s*$", re.M)


def check_security_report(text: str) -> list[str]:
    text = text or ""
    heads = list(HEADING_RE.finditer(text))
    sections = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        sections.append((m.group(1), text[m.end():end]))
    issues = []
    for label, rx in REPORT_SECTIONS:
        match = next((body for head, body in sections if rx.search(head)), None)
        if match is None:
            issues.append(f"Security report is missing the '{label}' section (as a Markdown heading).")
        elif not SEVERITY_RE.search(match):
            issues.append(f"Security report section '{label}' has no severity "
                          f"(write 'Severity: low|medium|high|critical', or 'Severity: none').")
    return issues


# --------------------------------------------------------------------- generation


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def file_diff(rel: str, old: Optional[str], new: Optional[str]) -> str:
    """git-compatible unified diff for one file (handles create / delete / missing final newline)."""
    a = old.splitlines(keepends=True) if old is not None else []
    b = new.splitlines(keepends=True) if new is not None else []
    header = f"diff --git a/{rel} b/{rel}\n"
    if old is None:
        header += "new file mode 100644\n"
    elif new is None:
        header += "deleted file mode 100644\n"
    lines = list(difflib.unified_diff(a, b, "/dev/null" if old is None else f"a/{rel}",
                                      "/dev/null" if new is None else f"b/{rel}", n=3))
    if not lines:
        return ""
    out = [header]
    for ln in lines:
        if ln.endswith("\n"):
            out.append(ln)
        else:
            out.append(ln + "\n")
            out.append("\\ No newline at end of file\n")
    return "".join(out)


def build_patch(snapshot: Path, files_dir: Path, changes: list[dict]) -> str:
    parts = []
    for c in changes:
        rel = safe_rel_path(c.get("path"))
        if rel is None:
            continue
        old = _read_text(snapshot / rel) if c.get("change") in ("modify", "delete") else None
        new = _read_text(files_dir / rel) if c.get("change") in ("modify", "create") else None
        parts.append(file_diff(rel, old, new))
    return "".join(parts)


def patch_applies(snapshot: Path, patch: str) -> Optional[str]:
    """Run `git apply --check` on a disposable copy of the snapshot. Returns an error or None."""
    if not patch.strip():
        return "The change set produces an empty patch."
    with tempfile.TemporaryDirectory(prefix="specforge-apply-") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(snapshot, work, ignore=shutil.ignore_patterns(".git"), symlinks=True)
        (Path(tmp) / "changes.patch").write_text(patch)
        proc = subprocess.run(["git", "apply", "--check", "-p1", str(Path(tmp) / "changes.patch")],
                              cwd=work, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            return f"Patch does not apply cleanly: {proc.stderr.strip()[:400]}"
    return None


def validate_generation(plan: dict, manifest: Any, approval_sha: str, snapshot: Path,
                        out_dir: Path) -> tuple[list[str], str]:
    """Return (issues, combined_patch). The patch is only meaningful when issues is empty."""
    issues: list[str] = []
    files_dir = out_dir / "files"
    planned = {}
    for f in plan.get("impacted_files", []):
        rel = safe_rel_path(f.get("path"))
        if rel:
            planned[rel] = f
    plan_reqs = {r.get("id") for r in plan.get("requirements", [])}

    if not isinstance(manifest, dict) or not isinstance(manifest.get("changes"), list):
        return [f"Write {out_dir / 'changes.json'} with plan_sha256 and a 'changes' list."], ""
    if manifest.get("plan_sha256") != approval_sha:
        issues.append("changes.json plan_sha256 does not match the approved plan's hash.")

    listed = {}
    for c in manifest["changes"]:
        rel = safe_rel_path(c.get("path") if isinstance(c, dict) else None)
        if rel is None:
            issues.append(f"changes.json entry has an invalid path: {c!r:.80}.")
            continue
        listed[rel] = c
        if rel not in planned:
            issues.append(f"changes.json lists {rel}, which is not in the approved plan.")
            continue
        if c.get("change") != planned[rel].get("change"):
            issues.append(f"{rel}: change type {c.get('change')!r} differs from the plan "
                          f"({planned[rel].get('change')!r}).")
        rids = c.get("requirement_ids") or []
        if not rids:
            issues.append(f"{rel}: requirement_ids is empty.")
        for rid in rids:
            if rid not in plan_reqs:
                issues.append(f"{rel}: references {rid}, which is not a requirement in the approved plan.")
    for rel in planned:
        if rel not in listed:
            issues.append(f"changes.json is missing planned file {rel}.")

    on_disk = sorted(str(p.relative_to(files_dir).as_posix()) for p in files_dir.rglob("*") if p.is_file()) \
        if files_dir.is_dir() else []
    for rel in on_disk:
        if rel not in planned:
            issues.append(f"output/files/{rel} is not in the approved plan; remove it (out of scope).")
    for rel, f in planned.items():
        path = files_dir / rel
        if f.get("change") == "delete":
            if path.exists():
                issues.append(f"{rel} is planned for deletion; do not write output/files/{rel}.")
            continue
        if not path.is_file():
            issues.append(f"Missing output/files/{rel} (full new contents of the file).")
            continue
        text = _read_text(path)
        if text is None:
            issues.append(f"output/files/{rel} is not UTF-8 text (binary output is not supported).")
            continue
        original = _read_text(snapshot / rel) if f.get("change") == "modify" else None
        kinds = find_new_secrets(text, original)
        if kinds:
            issues.append(f"output/files/{rel} adds secret-like values ({', '.join(kinds)}); "
                          f"read them from environment/config instead.")
        if rel.endswith(".py"):
            try:
                compile(text, rel, "exec")
            except SyntaxError as exc:
                issues.append(f"output/files/{rel} has a Python syntax error at line {exc.lineno}: {exc.msg}.")
        elif rel.endswith(".json"):
            try:
                json.loads(text)
            except ValueError as exc:
                issues.append(f"output/files/{rel} is not valid JSON: {exc}.")
        if f.get("change") == "modify" and _read_text(snapshot / rel) == text:
            issues.append(f"output/files/{rel} is identical to the original; it is planned as 'modify'.")

    if issues:
        return issues, ""
    changes = [{"path": rel, "change": f.get("change")} for rel, f in planned.items()]
    patch = build_patch(snapshot, files_dir, changes)
    err = patch_applies(snapshot, patch)
    if err:
        issues.append(err)
    return issues, patch
