"""SpecForge window: Connect → Request → Plan review/approve → Code → Hook log.

    streamlit run app.py            (hook log: /?view=logs)

The window only prepares runs and shows results. Every guardrail is a Claude Code hook in
runtime/.claude/ — nothing here re-implements a check (constitution III).
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from specforge import config, delivery, planfile, runner
from specforge.repo import RepoError, Snapshot, build_overview, connect, tree_hash
from specforge.store import DECISION_LABELS, Store

st.set_page_config(page_title="SpecForge", page_icon="🛠️", layout="wide")

CSS = """
<style>
  .block-container {padding-top: 2rem; max-width: 1200px;}
  h1, h2, h3 {letter-spacing: -0.01em;}
  .sf-muted {color: #6b7280; font-size: 0.85rem;}
  .sf-pill {display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.75rem;
            font-weight: 600; background: #eef2ff; color: #3730a3;}
  .sf-pill.ok {background: #ecfdf5; color: #065f46;}
  .sf-pill.warn {background: #fffbeb; color: #92400e;}
  .sf-pill.bad {background: #fef2f2; color: #991b1b;}
</style>
"""
STATUS_STYLE = {"AWAITING_APPROVAL": "", "APPROVED": "ok", "DELIVERED": "ok", "NEEDS_INPUT": "warn",
                "NEEDS_ATTENTION": "warn", "FAILED": "bad", "DISCARDED": "bad"}
STATUS_TEXT = {
    "CONNECTED": "Ready to plan",
    "PLANNING": "Planning…",
    "NEEDS_INPUT": "Claude has questions",
    "AWAITING_APPROVAL": "Plan ready for your review",
    "NEEDS_ATTENTION": "Plan needs your attention",
    "APPROVED": "Approved — ready to generate code",
    "GENERATING": "Generating code…",
    "DELIVERED": "Code ready",
    "FAILED": "Failed",
    "DISCARDED": "Discarded",
}


# ------------------------------------------------------------------------- helpers

def store() -> Store:
    return Store(config.data_dirs()[2])


def runs_dir() -> Path:
    return config.data_dirs()[1]


def current_run_dir() -> Path | None:
    rid = st.session_state.get("run_id")
    return runs_dir() / rid if rid and (runs_dir() / rid / "run.json").is_file() else None


def pill(status: str) -> str:
    return (f"<span class='sf-pill {STATUS_STYLE.get(status, '')}'>{STATUS_TEXT.get(status, status)}</span>")


def run_with_progress(run_dir: Path, phase: str) -> None:
    """Run a phase while streaming what Claude does (and what the hooks blocked) into the page."""
    label = "Claude is planning the change…" if phase == "plan" else "Claude is writing the approved code…"
    lines: list[str] = []
    with st.status(label, expanded=True) as box:
        feed = st.empty()

        def on_event(event: dict) -> None:
            if line := runner.describe_event(event):
                lines.append(line)
                feed.code("\n".join(lines[-40:]), language=None)

        try:
            run = runner.run_phase(run_dir, phase, store(), on_event=on_event, claude_bin=config.claude_bin())
        except runner.RunError as exc:
            box.update(label=str(exc), state="error")
            return
        ok = run["status"] in ("AWAITING_APPROVAL", "NEEDS_INPUT", "DELIVERED")
        box.update(label=STATUS_TEXT.get(run["status"], run["status"]), state="complete" if ok else "error",
                   expanded=False)
    st.rerun()


def show_issues(run: dict) -> None:
    if run.get("gate_issues"):
        st.warning("**Open problems** (from the hooks / runner):\n\n" +
                   "\n".join(f"- {i}" for i in run["gate_issues"]))


# ---------------------------------------------------------------------- workbench

def sidebar() -> None:
    with st.sidebar:
        st.markdown("### 🛠️ SpecForge")
        st.caption("Spec-first change planner. Guardrails are Claude Code hooks.")
        if st.button("➕ New request", width="stretch"):
            st.session_state.pop("run_id", None)
            st.rerun()
        runs = store().list_runs(limit=30)
        if runs:
            st.markdown("**Recent runs**")
        for r in runs:
            label = f"{r['request'][:38]}{'…' if len(r['request']) > 38 else ''}"
            if st.button(label, key=f"open_{r['run_id']}", help=f"{r['status']} · {r['repo_url']}",
                         width="stretch"):
                st.session_state["run_id"] = r["run_id"]
                st.query_params.clear()
                st.rerun()


def connect_section() -> None:
    st.subheader("1 · Connect a repository")
    snap: dict | None = st.session_state.get("snapshot")
    with st.form("connect"):
        url = st.text_input("GitHub repository URL", value=snap["repo_url"] if snap else "",
                            placeholder="https://github.com/owner/repo")
        submitted = st.form_submit_button("Connect")
    if submitted:
        try:
            with st.spinner("Cloning a read-only snapshot…"):
                s = connect(url, token=config.github_token(), repos_dir=config.data_dirs()[0])
        except RepoError as exc:
            st.error(str(exc))
            return
        st.session_state["snapshot"] = s.to_dict()
        st.rerun()
    if snap:
        st.markdown(f"<span class='sf-muted'>Snapshot of <b>{snap['repo_url']}</b> @ "
                    f"<code>{snap['commit'][:12]}</code> — read-only; SpecForge never writes to your repo.</span>",
                    unsafe_allow_html=True)
        with st.expander("Repository overview (what Claude is given)"):
            st.markdown(build_overview(Path(snap["path"])))


def request_section() -> None:
    snap = st.session_state.get("snapshot")
    if not snap:
        return
    st.subheader("2 · Describe the change")
    with st.form("request"):
        text = st.text_area("What should change, and where?", height=110,
                            placeholder="e.g. Add a 'remember me' checkbox to the login page")
        go = st.form_submit_button("Create plan", type="primary")
    if go:
        s = Snapshot(snap["repo_url"], snap["owner"], snap["name"], snap["commit"], Path(snap["path"]),
                     snap["snapshot_hash"])
        if tree_hash(s.path) != s.snapshot_hash:
            st.error("The local snapshot changed since it was cloned. Reconnect the repository.")
            return
        try:
            run_dir = runner.new_run(s, text, store(), runs_dir=runs_dir())
        except runner.RunError as exc:
            st.error(str(exc))
            return
        st.session_state["run_id"] = run_dir.name
        run_with_progress(run_dir, "plan")


def questions_view(run_dir: Path, run: dict) -> None:
    st.info("The request was too vague to plan. Answer what you can, then Claude plans again.")
    with st.form("answers"):
        answers = {q: st.text_input(q, key=f"q_{i}") for i, q in enumerate(run.get("questions") or [])}
        go = st.form_submit_button("Send answers and plan", type="primary")
    if go:
        try:
            runner.answer_questions(run_dir, answers, store())
        except runner.RunError as exc:
            st.error(str(exc))
            return
        run_with_progress(run_dir, "plan")


def plan_view(run_dir: Path, run: dict) -> None:
    plan = planfile.load(run_dir)
    if plan is None:
        show_issues(run)
        if st.button("Try planning again"):
            run_with_progress(run_dir, "plan")
        return
    show_issues(run)
    doc, raw, review = st.tabs(["📄 Review document", "{ } Edit plan (JSON)", "🔒 Security review"])
    with doc:
        md = planfile.to_markdown(plan, run)
        st.markdown(md)
        st.download_button("Download plan (.md)", md, file_name=f"plan-{run['run_id']}.md", mime="text/markdown")
    with raw:
        st.caption("Edit before approving if you like. Your edit is re-checked with the same rules the hooks "
                   "use, and the original is kept in the run history.")
        original = json.dumps(plan, indent=2)
        st.text_area("plan.json", value=original, height=420, key=f"plan_edit_{run.get('plan_sha256')}")
    with review:
        p = run_dir / "plan" / "security_review.md"
        st.markdown(p.read_text() if p.is_file() else "_No security review saved._")

    st.divider()
    c1, c2, c3 = st.columns([1, 2, 1])
    with c1:
        if st.button("✅ Approve plan", type="primary", width="stretch"):
            edited_text = st.session_state.get(f"plan_edit_{run.get('plan_sha256')}", original)
            edited = None
            if edited_text.strip() != original.strip():
                try:
                    edited = json.loads(edited_text)
                except ValueError as exc:
                    st.error(f"Your JSON edit is not valid JSON: {exc}")
                    return
            try:
                runner.approve(run_dir, store(), edited_plan=edited)
            except runner.RunError as exc:
                st.error(str(exc))
                return
            st.rerun()
    with c2:
        with st.popover("✏️ Request changes", width="stretch"):
            fb = st.text_area("What should change in the plan?", key="feedback")
            if st.button("Send back to Claude", key="send_feedback"):
                try:
                    runner.request_changes(run_dir, fb, store())
                except runner.RunError as exc:
                    st.error(str(exc))
                    return
                run_with_progress(run_dir, "plan")
    with c3:
        if st.button("🗑️ Discard", width="stretch"):
            runner.discard(run_dir, store())
            st.rerun()


def approved_view(run_dir: Path, run: dict) -> None:
    st.success(f"Plan approved (sha256 `{str(run.get('plan_sha256'))[:16]}…`). Code can now be generated — "
               "Claude may only write the files in this plan.")
    show_issues(run)
    if st.button("⚙️ Generate code", type="primary"):
        run_with_progress(run_dir, "generate")
    with st.expander("Approved plan"):
        st.markdown(planfile.to_markdown(planfile.load(run_dir) or {}, run))


def code_view(run_dir: Path, run: dict) -> None:
    try:
        d = delivery.build(run_dir)
    except delivery.DeliveryError as exc:
        st.error(str(exc))
        return
    st.success("Suggested code is ready. Nothing was changed in your repository — apply it yourself.")
    c1, c2, _ = st.columns([1, 1, 2])
    c1.download_button("⬇️ changes.patch", d.patch, file_name="changes.patch", mime="text/x-diff",
                       width="stretch")
    c2.download_button("⬇️ changes.zip", d.zip_path.read_bytes() if d.zip_path else b"", file_name="changes.zip",
                       mime="application/zip", width="stretch")
    st.code("git apply --check changes.patch && git apply changes.patch", language="bash")
    for f in d.files:
        icon = {"modify": "✏️", "create": "🆕", "delete": "🗑️"}.get(f.change, "•")
        with st.expander(f"{icon} {f.path}  ·  {', '.join(f.requirement_ids)}"):
            if f.summary:
                st.caption(f.summary)
            t_diff, t_full = st.tabs(["Diff", "Full new file"])
            with t_diff:
                st.code(f.diff or "(no textual change)", language="diff")
            with t_full:
                if f.new_content is None:
                    st.info("This file is deleted by the change.")
                else:
                    st.code(f.new_content, language=_lang(f.path))
                    st.download_button("Download file", f.new_content, file_name=Path(f.path).name,
                                       key=f"dl_{f.path}")


def _lang(path: str) -> str | None:
    return {".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "tsx", ".jsx": "jsx", ".html": "html",
            ".css": "css", ".json": "json", ".md": "markdown", ".sql": "sql", ".yml": "yaml", ".yaml": "yaml",
            ".sh": "bash"}.get(Path(path).suffix.lower())


def run_section() -> None:
    run_dir = current_run_dir()
    if not run_dir:
        return
    run = runner.load_run(run_dir)
    st.subheader("3 · Plan & code")
    st.markdown(f"{pill(run['status'])} <span class='sf-muted'>run <code>{run['run_id']}</code> · "
                f"{run['repo_url']} @ <code>{run['commit'][:12]}</code></span>", unsafe_allow_html=True)
    st.markdown(f"> {run['request'].splitlines()[0]}")
    stats = store().run_stats(run["run_id"])
    if stats["total"]:
        st.markdown(f"<span class='sf-muted'>Hooks: {stats['total']} checks · {stats['blocked']} blocked · "
                    f"{stats['sent_back']} sent back to fix — <a href='?view=logs&run={run['run_id']}' "
                    f"target='_self'>open hook log</a></span>", unsafe_allow_html=True)

    status = run["status"]
    if status == "NEEDS_INPUT":
        questions_view(run_dir, run)
    elif status in ("AWAITING_APPROVAL", "NEEDS_ATTENTION"):
        plan_view(run_dir, run)
    elif status == "APPROVED":
        approved_view(run_dir, run)
    elif status == "DELIVERED":
        code_view(run_dir, run)
    elif status == "FAILED":
        show_issues(run)
        if (run_dir / "approval.json").is_file() and st.button("Retry code generation"):
            run_with_progress(run_dir, "generate")
    elif status == "DISCARDED":
        st.info("This plan was discarded. Start a new request from the sidebar.")
    elif status == "CONNECTED":
        if st.button("Create plan", type="primary"):
            run_with_progress(run_dir, "plan")
    else:
        st.info(f"Status: {status}. (A run that was interrupted can be restarted.)")
        if st.button("Restart planning"):
            run_with_progress(run_dir, "plan")


def workbench() -> None:
    st.title("SpecForge")
    st.markdown("<span class='sf-muted'>Ask for a change → get an impact plan → approve → get the code. "
                "Your repository is never modified.</span>", unsafe_allow_html=True)
    if not current_run_dir():
        connect_section()
        request_section()
    run_section()


# ---------------------------------------------------------------------- hook log

def logs_view() -> None:
    st.title("Hook log")
    st.markdown("<span class='sf-muted'>Every decision made by SpecForge's six Claude Code hooks.</span>",
                unsafe_allow_html=True)
    s = store()
    runs = s.runs_with_events()
    if not runs:
        st.info("No hook activity yet. Create a plan first.")
        return
    ids = [r["run_id"] for r in runs]
    wanted = st.query_params.get("run") or st.session_state.get("run_id")
    run_id = st.selectbox("Run", ids, index=ids.index(wanted) if wanted in ids else 0,
                          format_func=lambda r: f"{r} · {_run_label(s, r)}")
    stats = s.run_stats(run_id)
    m = st.columns(5)
    m[0].metric("Checks", stats["total"])
    m[1].metric("Blocked", stats["blocked"])
    m[2].metric("Sent back to fix", stats["sent_back"])
    m[3].metric("Hook errors", stats["errors"])
    m[4].metric("Avg decision time", f"{stats['avg_ms']:.1f} ms")

    counts = pd.DataFrame(s.event_counts(run_id))
    if not counts.empty:
        counts["decision"] = counts["decision"].map(DECISION_LABELS)
        st.bar_chart(counts.pivot_table(index="event", columns="decision", values="n", fill_value=0),
                     horizontal=True, height=260)

    f1, f2 = st.columns(2)
    events = f1.multiselect("Hook", sorted({c["event"] for c in s.event_counts(run_id)}))
    decisions = f2.multiselect("Decision", list(DECISION_LABELS), format_func=lambda d: DECISION_LABELS[d])
    rows = s.list_events(run_id=run_id, events=events or None, decisions=decisions or None)
    df = pd.DataFrame(rows)
    if df.empty:
        st.info("No events match these filters.")
        return
    df["decision"] = df["decision"].map(DECISION_LABELS)
    df["time"] = pd.to_datetime(df["ts"]).dt.strftime("%H:%M:%S")
    st.markdown("**Timeline** (in order)")
    st.dataframe(df[["time", "event", "tool", "decision", "reason", "latency_ms", "summary"]], hide_index=True,
                 width="stretch", column_config={"latency_ms": st.column_config.NumberColumn("ms", format="%.1f"),
                                                 "reason": st.column_config.TextColumn(width="large")})


def _run_label(s: Store, run_id: str) -> str:
    r = s.get_run(run_id)
    return f"{r['status']} · {r['request'][:50]}" if r else "(started outside the window)"


# --------------------------------------------------------------------------- main

def main() -> None:
    st.markdown(CSS, unsafe_allow_html=True)
    sidebar()
    view = st.query_params.get("view", "work")
    nav = st.segmented_control("View", ["Workbench", "Hook log"], default="Hook log" if view == "logs" else "Workbench",
                               label_visibility="collapsed", key="nav")
    if nav == "Hook log":
        st.query_params["view"] = "logs"
        logs_view()
    else:
        if view == "logs":
            st.query_params.clear()
        workbench()


main()
