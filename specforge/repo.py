"""Connect a GitHub repository: shallow clone → read-only local snapshot + a repository overview.

FR-001 (connect by URL, private via token), FR-002 (fixed commit), FR-003 (overview).
Nothing here ever pushes, branches or commits: the user's repository is only ever cloned.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from specforge.config import REPOS_DIR
from specforge.hooklib import lib

GITHUB_HTTPS = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
GITHUB_SSH = re.compile(r"^git@github\.com:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?$")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".next", ".tox",
             "vendor", "target", ".idea", ".vscode", ".claude.disabled", ".mypy_cache", ".pytest_cache"}
MAX_SCAN_BYTES = 200_000
OVERVIEW_LIMIT = 12_000


class RepoError(Exception):
    """A user-facing problem connecting a repository (bad URL, clone failed)."""


@dataclass
class Snapshot:
    repo_url: str          # tokenless
    owner: str
    name: str
    commit: str
    path: Path
    snapshot_hash: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["path"] = str(self.path)
        return d


# --------------------------------------------------------------------------- URLs

def parse_repo_url(url: str) -> tuple[str, str, str]:
    """→ (owner, name, clean_url). Accepts GitHub https/ssh URLs, plus file:// for local testing."""
    url = (url or "").strip()
    for rx in (GITHUB_HTTPS, GITHUB_SSH):
        m = rx.match(url)
        if m:
            owner, name = m.group(1), m.group(2)
            return owner, name, f"https://github.com/{owner}/{name}"
    if url.startswith("file://"):
        path = Path(url[len("file://"):])
        name = re.sub(r"\.git$", "", path.name) or "repo"
        return "local", re.sub(r"[^A-Za-z0-9_.-]", "_", name), url
    raise RepoError("Enter a GitHub repository URL like https://github.com/owner/name")


# ------------------------------------------------------------------------ hashing

def iter_files(root: Path):
    """Every regular file under root, skipping .git, sorted (stable order for hashing)."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for f in sorted(filenames):
            p = Path(dirpath) / f
            if p.is_file() and not p.is_symlink():
                yield p


def tree_hash(root: Path) -> str:
    """SHA-256 over every file's relative path and bytes (excluding .git). Used for SC-003."""
    h = hashlib.sha256()
    for p in iter_files(root):
        h.update(p.relative_to(root).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


# -------------------------------------------------------------------------- clone

def _git(args: list[str], cwd: Path | None = None, env: dict | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RepoError(f"git {args[0]} failed: {lib.redact(proc.stderr.strip())[-500:]}")
    return proc.stdout.strip()


def _clone_env(token: str | None) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"  # never hang on a password prompt
    if token:
        # The token travels as a one-off HTTP header via env config: it is never in argv,
        # the remote URL, or .git/config.
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
                    "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}"})
    return env


def connect(url: str, token: str | None = None, repos_dir: Path = REPOS_DIR) -> Snapshot:
    """Shallow-clone `url` into repos_dir/<owner>__<name>/<commit>/ and neutralize its .claude/ folder."""
    owner, name, clean_url = parse_repo_url(url)
    parent = Path(repos_dir) / f"{owner}__{name}"
    parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".clone-", dir=parent))
    try:
        target = tmp / "repo"
        _git(["clone", "--depth", "1", "--quiet", "--no-tags", "--", url, str(target)], env=_clone_env(token))
        _git(["remote", "set-url", "origin", clean_url], cwd=target)
        commit = _git(["rev-parse", "HEAD"], cwd=target)
        final = parent / commit
        if final.is_dir():          # this commit was already connected: reuse it
            shutil.rmtree(tmp)
        else:
            _neutralize(target)
            target.rename(final)
            shutil.rmtree(tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return Snapshot(clean_url, owner, name, commit, final, tree_hash(final))


def _neutralize(snapshot: Path) -> None:
    """Rename the repo's own .claude/ so its hooks/settings can never be loaded (research R2).

    This edits only SpecForge's private local copy, never the user's repository.
    """
    for p in sorted(snapshot.rglob(".claude"), key=lambda x: len(x.parts), reverse=True):
        if p.is_dir() and ".git" not in p.relative_to(snapshot).parts:
            p.rename(p.with_name(".claude.disabled"))


# ----------------------------------------------------------------------- overview

FRAMEWORK_HINTS = {
    # dependency name (lowercase) → label
    "flask": "Flask", "django": "Django", "fastapi": "FastAPI", "sqlalchemy": "SQLAlchemy",
    "streamlit": "Streamlit", "pydantic": "Pydantic", "celery": "Celery", "alembic": "Alembic",
    "react": "React", "next": "Next.js", "vue": "Vue", "nuxt": "Nuxt", "svelte": "Svelte",
    "@angular/core": "Angular", "express": "Express", "@nestjs/core": "NestJS", "prisma": "Prisma",
    "@prisma/client": "Prisma", "mongoose": "Mongoose", "sequelize": "Sequelize", "typeorm": "TypeORM",
    "tailwindcss": "Tailwind CSS", "vite": "Vite", "rails": "Rails", "laravel/framework": "Laravel",
}
LANG_BY_EXT = {
    ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript (JSX)", ".ts": "TypeScript", ".tsx": "TypeScript (TSX)",
    ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".vue": "Vue", ".svelte": "Svelte", ".go": "Go", ".rb": "Ruby",
    ".java": "Java", ".kt": "Kotlin", ".php": "PHP", ".rs": "Rust", ".cs": "C#", ".sql": "SQL", ".swift": "Swift",
}
UI_EXT = {".html", ".jinja", ".jinja2", ".j2", ".jsx", ".tsx", ".vue", ".svelte", ".erb", ".hbs", ".ejs"}
ROUTE_PATTERNS = [
    re.compile(r"@\w+\.(?:route|get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]"),           # Flask/FastAPI
    re.compile(r"\b(?:app|router|server)\.(?:get|post|put|patch|delete|all)\(\s*['\"`]([^'\"`]+)"),  # Express
    re.compile(r"\b(?:re_)?path\(\s*r?['\"]([^'\"]*)['\"]"),                                    # Django
]
ENV_USE = re.compile(r"(?:os\.environ(?:\.get)?\(\s*|os\.environ\[\s*|os\.getenv\(\s*)['\"]([A-Z][A-Z0-9_]+)['\"]"
                     r"|process\.env\.([A-Z][A-Z0-9_]+)|import\.meta\.env\.([A-Z][A-Z0-9_]+)")
MODEL_HINT = re.compile(r"class\s+(\w+)\((?:[\w.]*Model|Base|db\.Model|models\.Model|SQLModel)\b"
                        r"|CREATE TABLE(?: IF NOT EXISTS)?\s+[`\"]?(\w+)", re.I)


def _walk(snapshot: Path):
    for dirpath, dirnames, filenames in os.walk(snapshot):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for f in sorted(filenames):
            yield Path(dirpath) / f


def _read(p: Path) -> str | None:
    """Text of a non-secret, not-too-large file; None otherwise. Secret files are never opened."""
    if lib.is_secret_path(p):
        return None
    try:
        if p.stat().st_size > MAX_SCAN_BYTES:
            return None
        data = p.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


def _deps(rel: str, text: str) -> set[str]:
    name = rel.rsplit("/", 1)[-1]
    found: set[str] = set()
    if name == "package.json":
        try:
            pkg = json.loads(text)
            for key in ("dependencies", "devDependencies"):
                found |= {d.lower() for d in (pkg.get(key) or {})}
        except ValueError:
            pass
    elif name in ("requirements.txt", "pyproject.toml", "Pipfile", "setup.py", "Gemfile", "composer.json", "go.mod"):
        found |= {m.lower() for m in re.findall(r"[A-Za-z0-9_@/.-]+", text)}
    return found


def build_overview(snapshot: Path, limit: int = OVERVIEW_LIMIT) -> str:
    """A compact Markdown map of the repository for the agent's context. Never includes secret values."""
    snapshot = Path(snapshot)
    files = [p for p in _walk(snapshot) if p.is_file()]
    rels = [p.relative_to(snapshot).as_posix() for p in files]
    langs: Counter[str] = Counter()
    deps: set[str] = set()
    routes: list[str] = []
    ui: list[str] = []
    models: list[str] = []
    env_names: set[str] = set()

    for p, rel in zip(files, rels):
        if lang := LANG_BY_EXT.get(p.suffix.lower()):
            langs[lang] += 1
        if p.suffix.lower() in UI_EXT or rel.startswith(("templates/", "src/components/", "components/", "pages/")):
            ui.append(rel)
        low = rel.lower()
        if any(k in low for k in ("model", "schema", "migration", "entity")) or low.endswith((".sql", ".prisma")):
            models.append(rel)
        name = p.name
        if name.startswith(".env") and name in lib.SECRET_NAME_ALLOW:
            text = _read(p) or ""
            env_names |= {m.group(1) for m in re.finditer(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", text, re.M)}
            continue
        text = _read(p)
        if text is None:
            continue
        deps |= _deps(rel, text)
        for rx in ROUTE_PATTERNS:
            for m in rx.finditer(text):
                routes.append(f"`{m.group(1)}` — {rel}")
        for m in ENV_USE.finditer(text):
            env_names.add(next(g for g in m.groups() if g))
        for m in MODEL_HINT.finditer(text):
            label = m.group(1) or m.group(2)
            models.append(f"{rel} ({label})")

    frameworks = sorted({label for dep, label in FRAMEWORK_HINTS.items() if dep in deps})
    secret_files = sorted(r for r in rels if lib.is_secret_path(r))

    top: Counter[str] = Counter(r.split("/", 1)[0] + ("/" if "/" in r else "") for r in rels)
    out = [
        "# Repository overview",
        f"- Files: {len(rels)}",
        f"- Languages: {', '.join(f'{k} ({v})' for k, v in langs.most_common()) or 'unknown'}",
        f"- Frameworks/libraries detected: {', '.join(frameworks) or 'none detected'}",
        "",
        "## Layout",
        *[f"- {name} ({n} file{'s' if n > 1 else ''})" if name.endswith("/") else f"- {name}"
          for name, n in sorted(top.items())],
        "",
        "## Routes / endpoints",
        *([f"- {r}" for r in _dedupe(routes)[:60]] or ["- none detected"]),
        "",
        "## UI files (templates/components)",
        *([f"- {u}" for u in _dedupe(ui)[:60]] or ["- none detected"]),
        "",
        "## Data models / migrations",
        *([f"- {m}" for m in _dedupe(models)[:60]] or ["- none detected"]),
        "",
        "## Environment variable names (values are never read)",
        *([f"- {n}" for n in sorted(env_names)] or ["- none found"]),
        "",
        "## Secret-bearing files (blocked from reading — use the names above)",
        *([f"- {s}" for s in secret_files[:30]] or ["- none"]),
        "",
        "## All files",
        *[f"- {r}" for r in rels],
    ]
    text = "\n".join(out)
    if len(text) > limit:
        text = text[: limit - 60].rsplit("\n", 1)[0] + "\n- … (truncated; use Glob/Grep for the rest)"
    return text


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))
