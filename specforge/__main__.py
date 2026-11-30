"""Terminal entry point (until the Streamlit window lands):

    python -m specforge plan <github-url> "<change request>"
"""

from __future__ import annotations

import os
import sys

from specforge import planfile, runner
from specforge.repo import RepoError, connect
from specforge.store import Store


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] != "plan":
        print(__doc__)
        return 2
    _, url, request = argv
    try:
        snap = connect(url, token=os.environ.get("GITHUB_TOKEN"))
    except RepoError as exc:
        print(f"error: {exc}")
        return 1
    print(f"Snapshot {snap.repo_url} @ {snap.commit[:12]} → {snap.path}")
    store = Store()
    run_dir = runner.new_run(snap, request, store)
    print(f"Run folder: {run_dir}\n")

    def show(event: dict) -> None:
        if line := runner.describe_event(event):
            print(line, flush=True)

    run = runner.run_phase(run_dir, "plan", store, on_event=show)
    print(f"\nStatus: {run['status']}")
    for issue in run.get("gate_issues") or []:
        print(f"  - {issue}")
    for q in run.get("questions") or []:
        print(f"  ? {q}")
    if plan := planfile.load(run_dir):
        out = run_dir / "plan_review.md"
        out.write_text(planfile.to_markdown(plan, run))
        print(f"Plan for review: {out}")
    return 0 if run["status"] in ("AWAITING_APPROVAL", "NEEDS_INPUT") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
