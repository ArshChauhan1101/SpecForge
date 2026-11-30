#!/usr/bin/env python3
"""H3 — PreToolUse guard. Fires before EVERY Read/Grep/Glob/Write/Edit/Bash/Web* call.

Rules (contracts/hooks.md, evaluated in order, first match wins):
 1. no network tools
 2. paths must stay inside {snapshot, run folder, runtime}
 3. no secret files / .git internals
 4. writes: never into the repo; plan phase → plan/ only; generate phase → output/ only with a
    valid approval (hash of the current plan.json)
 5. Bash: read-only allowlist, no redirection / substitution / destructive flags
 6. otherwise allow (Claude Code's normal permission flow continues)
"""

from __future__ import annotations

import fnmatch
import shlex
from pathlib import Path

import _lib
from _lib import Ctx, allow, approval_valid, deny, inside_any, is_inside, is_secret_path, resolve

NETWORK_TOOLS = {"WebFetch", "WebSearch"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read", "Grep", "Glob", "LS", "NotebookRead"}

ALLOWED_PROGRAMS = {"ls", "cat", "head", "tail", "wc", "grep", "find", "tree", "file", "stat", "du", "git"}
CONTENT_READERS = {"cat", "head", "tail", "grep", "wc"}
GIT_SUBCOMMANDS = {"log", "show", "diff", "ls-files", "status", "blame", "rev-parse"}
GIT_FORBIDDEN_OPTS = ("-c", "--git-dir", "--work-tree", "--exec-path", "--output", "--ext-diff", "--textconv")
FIND_FORBIDDEN = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
GREP_RECURSIVE = {"-r", "-R", "--recursive", "--dereference-recursive", "-d", "--directories"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&"}
SECRET_PROBES = (".env", ".env.local", ".env.production", "id_rsa", "server.pem", "prod.key",
                 "credentials.json", "secrets.yaml", ".npmrc")

PHASE_RULES = ("Plan phase: write only to the run folder's plan/. Code is produced only after approval.",)


def check(ctx: Ctx) -> _lib.Outcome:
    tool = ctx.inp.get("tool_name", "")
    ti = ctx.inp.get("tool_input") or {}

    if tool in NETWORK_TOOLS:  # rule 1
        return deny(f"{tool} is blocked by SpecForge: no network access — repository code stays local.")
    if tool in WRITE_TOOLS:
        return check_write(ctx, ti)
    if tool == "Bash":
        return check_bash(ctx, ti.get("command", ""))
    if tool in READ_TOOLS:
        return check_read(ctx, tool, ti)
    return allow()


# ----------------------------------------------------------------------------- reads


def check_read(ctx: Ctx, tool: str, ti: dict) -> _lib.Outcome:
    raw_paths = [ti[k] for k in ("file_path", "path", "notebook_path") if ti.get(k)]
    if tool == "Glob" and str(ti.get("pattern", "")).startswith("/"):
        prefix = str(ti["pattern"]).split("*")[0].split("?")[0].split("[")[0]
        raw_paths.append(prefix or "/")
    for raw in raw_paths:
        p = resolve(raw, ctx.cwd)
        if ctx.run and not inside_any(p, ctx.read_roots):  # rule 2
            return deny(f"{tool} of {raw} blocked: outside the repository snapshot and run folder.")
        if is_secret_path(p):  # rule 3
            return deny(f"{tool} of {raw} blocked: secret-bearing file (.env, keys, credentials, .git). "
                        f"Its contents must never reach the model; reference .env.example instead.")
    glob = ti.get("glob")
    if tool == "Grep" and glob and any(fnmatch.fnmatch(probe, glob) for probe in SECRET_PROBES):
        return deny(f"Grep with glob {glob!r} blocked: it would search inside secret files.")
    return allow()


# ---------------------------------------------------------------------------- writes


def check_write(ctx: Ctx, ti: dict) -> _lib.Outcome:
    raw = ti.get("file_path") or ti.get("notebook_path") or ""
    if not ctx.run or not ctx.run_dir:
        return deny("No active SpecForge run: all writes are denied (fail closed).")
    p = resolve(raw, ctx.cwd)
    if is_inside(p, ctx.snapshot):
        return deny("The target repository is read-only (constitution I). Never edit it; suggested "
                    "changes go to the run folder's output/files/ after the plan is approved.")
    if not is_inside(p, ctx.run_dir):
        return deny(f"Write to {raw} blocked: outside the run folder {ctx.run_dir}.")
    rel = p.relative_to(ctx.run_dir).parts
    area = rel[0] if rel else ""
    if area not in ("plan", "output"):
        return deny(f"Write to {raw} blocked: only plan/ and output/ are writable (run.json, approval.json "
                    f"and repo_overview.md are owned by the SpecForge app).")
    if ctx.phase == "plan":
        if area == "plan":
            return allow()
        return deny("No code before approval: this is the PLAN phase. Write the plan to plan/plan.json; "
                    "code can only be generated after a human approves it in the SpecForge window.")
    if ctx.phase == "generate":
        if area == "plan":
            return deny("The plan is frozen after approval; editing it would invalidate the approval.")
        if not approval_valid(ctx):
            return deny("Code output blocked: no valid approval. The plan is unapproved or was changed after "
                        "approval (its hash no longer matches approval.json).")
        return allow()
    return deny(f"Unknown phase {ctx.phase!r}: writes denied (fail closed).")


# ------------------------------------------------------------------------------ bash


def _path_like(tok: str) -> bool:
    return tok.startswith(("/", ".", "~")) or "/" in tok


def check_bash(ctx: Ctx, command: str) -> _lib.Outcome:
    if not ctx.run:
        return deny("No active SpecForge run: Bash is denied (fail closed).")
    if not command.strip():
        return deny("Empty command.")
    if "`" in command or "$" in command:
        return deny("Bash blocked: command/variable substitution ($, backticks) is not allowed.")
    try:
        lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError as exc:
        return deny(f"Bash blocked: could not parse command ({exc}).")

    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in SEPARATORS:
            segments.append([])
        elif set(tok) <= set("();<>|&"):
            return deny("Bash blocked: redirection or subshells (<, >, ( )) are not allowed.")
        else:
            segments[-1].append(tok)

    for seg in (s for s in segments if s):
        why = check_segment(ctx, seg)
        if why:
            return deny(f"Bash blocked: {why}. Only read-only inspection commands are allowed "
                        f"({', '.join(sorted(ALLOWED_PROGRAMS))}).")
    return allow()


def check_segment(ctx: Ctx, seg: list[str]) -> str | None:
    prog = seg[0]
    if "=" in prog and not prog.startswith(("-", "/")):
        return "environment-variable assignments are not allowed"
    name = Path(prog).name
    if name not in ALLOWED_PROGRAMS:
        return f"'{name}' is not on the read-only allowlist"
    args = seg[1:]

    if name == "git":
        i = 0
        while i < len(args) and args[i].startswith("-"):
            if args[i].startswith(GIT_FORBIDDEN_OPTS):
                return f"git option {args[i]} is not allowed"
            if args[i] == "-C" and i + 1 < len(args):
                i += 1  # its path is checked below with the other path-like args
            i += 1
        sub = args[i] if i < len(args) else ""
        if sub not in GIT_SUBCOMMANDS:
            return f"'git {sub}' is not a read-only git command"
        for a in args[i:]:
            if a.startswith(GIT_FORBIDDEN_OPTS):
                return f"git option {a} is not allowed"
    if name == "find":
        bad = FIND_FORBIDDEN.intersection(args)
        if bad:
            return f"find {sorted(bad)[0]} can modify files or run commands"
    if name == "grep" and any(a in GREP_RECURSIVE or (a.startswith("-") and not a.startswith("--")
                                                       and ("r" in a or "R" in a)) for a in args):
        return "recursive grep could read secret files; use the Grep tool on a path instead"

    for a in args:
        value = a.split("=", 1)[1] if a.startswith("-") and "=" in a else a
        if name in CONTENT_READERS and any(c in value for c in "*?[") and not a.startswith("-"):
            if name != "grep" or _path_like(value):
                return "wildcards are not allowed when reading file contents"
        for part in (value, value.split(":")[-1]):
            if part and is_secret_path(part):
                return f"'{a}' refers to a secret-bearing file"
        if _path_like(value) and not value.startswith("-"):
            p = resolve(value, ctx.cwd)
            if not inside_any(p, ctx.read_roots):
                return f"path {value} is outside the repository snapshot and run folder"
            if is_secret_path(p):
                return f"'{value}' refers to a secret-bearing file"
    return None


if __name__ == "__main__":
    _lib.main("PreToolUse", check, fail_closed=True)
