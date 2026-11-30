"""Package the approved, gate-checked code for the user (FR-016, FR-017, FR-018).

Built only after the Stop gate marked the run DELIVERED. The diff/patch builder is the SAME one the
Stop gate used to verify the change (`_plan_rules.build_patch` + `git apply --check`), so what
the user downloads is exactly what was checked. Nothing is ever applied to the user's repository.
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from specforge import planfile
from specforge.hooklib import plan_rules


class DeliveryError(Exception):
    pass


@dataclass
class FileChange:
    path: str
    change: str                        # modify | create | delete
    requirement_ids: list[str]
    summary: str
    diff: str
    new_content: str | None            # None for deletes
    old_content: str | None            # None for creates


@dataclass
class Delivery:
    files: list[FileChange] = field(default_factory=list)
    patch: str = ""
    patch_path: Path | None = None
    zip_path: Path | None = None


def _read(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def build(run_dir: Path) -> Delivery:
    """Per-file diffs + full contents, one combined patch and a zip, under output/delivery/."""
    run_dir = Path(run_dir)
    run = json.loads((run_dir / "run.json").read_text())
    if run.get("status") != "DELIVERED":
        raise DeliveryError(f"Code is only packaged after the Stop gate approves it (status is {run.get('status')}).")
    snapshot = Path(run["snapshot_dir"])
    out = run_dir / "output"
    files_dir = out / "files"
    manifest = json.loads((out / "changes.json").read_text())
    plan = planfile.load(run_dir) or {}

    files: list[FileChange] = []
    for c in manifest.get("changes", []):
        rel = plan_rules.safe_rel_path(c.get("path"))
        if rel is None:
            raise DeliveryError(f"Unsafe path in changes.json: {c.get('path')!r}")
        change = c.get("change")
        old = _read(snapshot / rel) if change in ("modify", "delete") else None
        new = _read(files_dir / rel) if change in ("modify", "create") else None
        files.append(FileChange(rel, change, list(c.get("requirement_ids") or []), str(c.get("summary") or ""),
                                plan_rules.file_diff(rel, old, new), new, old))

    patch = plan_rules.build_patch(snapshot, files_dir, [{"path": f.path, "change": f.change} for f in files])
    err = plan_rules.patch_applies(snapshot, patch)   # disposable copy; the snapshot is never touched
    if err:
        raise DeliveryError(err)

    dest = out / "delivery"
    dest.mkdir(exist_ok=True)
    patch_path = dest / "changes.patch"
    patch_path.write_text(patch)
    zip_path = dest / "changes.zip"
    zip_path.write_bytes(make_zip(files, patch, plan, run))
    return Delivery(files, patch, patch_path, zip_path)


def make_zip(files: list[FileChange], patch: str, plan: dict, run: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            if f.new_content is not None:
                z.writestr(f"files/{f.path}", f.new_content)
        z.writestr("changes.patch", patch)
        z.writestr("PLAN.md", planfile.to_markdown(plan, run) if plan else "")
        deletes = [f.path for f in files if f.change == "delete"]
        z.writestr("README.txt", readme(files, run, deletes))
    return buf.getvalue()


def readme(files: list[FileChange], run: dict, deletes: list[str]) -> str:
    lines = [
        "SpecForge suggested changes",
        f"Repository: {run.get('repo_url')} @ {run.get('commit')}",
        f"Approved plan sha256: {run.get('plan_sha256') or ''}",
        "",
        "Nothing was changed in your repository. To apply, from your repo root (on a new branch):",
        "  git apply --check changes.patch && git apply changes.patch",
        "Or copy the files under files/ over your repo.",
        "",
        "Files:",
        *[f"  {f.change:<7} {f.path}  ({', '.join(f.requirement_ids)})" for f in files],
    ]
    if deletes:
        lines += ["", "Delete these files (the patch does it for you):", *[f"  {d}" for d in deletes]]
    return "\n".join(lines) + "\n"
