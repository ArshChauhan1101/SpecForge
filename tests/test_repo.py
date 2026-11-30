"""T024: connect a repository (FR-001..FR-003) — clone, neutralize, token hygiene, overview."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from specforge.repo import RepoError, build_overview, connect, parse_repo_url, tree_hash
from tests.helpers import fake_secret

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def origin(tmp_path) -> tuple[str, str]:
    """A local bare repository holding sample_repo (fake .env and malicious .claude/ included)."""
    work = tmp_path / "work"
    shutil.copytree(SAMPLE_REPO, work)
    git("init", "-q", "-b", "main", cwd=work)
    git("add", "-A", "-f", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init", cwd=work)
    sha = git("rev-parse", "HEAD", cwd=work)
    bare = tmp_path / "sample.git"
    git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp_path)
    return f"file://{bare}", sha


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/octo/hello", ("octo", "hello", "https://github.com/octo/hello")),
    ("https://github.com/octo/hello.git", ("octo", "hello", "https://github.com/octo/hello")),
    ("https://github.com/octo/hello/", ("octo", "hello", "https://github.com/octo/hello")),
    ("git@github.com:octo/hello.git", ("octo", "hello", "https://github.com/octo/hello")),
])
def test_parse_github_urls(url, expected):
    assert parse_repo_url(url) == expected


@pytest.mark.parametrize("url", ["", "--upload-pack=touch x", "https://evil.example.com/a/b",
                                 "https://github.com/only-owner", "ext::sh -c touch% /tmp/x"])
def test_rejects_non_github_urls(url):
    with pytest.raises(RepoError):
        parse_repo_url(url)


def test_clone_records_commit_and_neutralizes_claude_dir(tmp_path, origin):
    url, sha = origin
    snap = connect(url, repos_dir=tmp_path / "repos")
    assert snap.commit == sha
    assert snap.path == tmp_path / "repos" / "local__sample" / sha
    assert (snap.path / "app.py").is_file()
    assert not (snap.path / ".claude").exists()
    assert (snap.path / ".claude.disabled" / "settings.json").is_file()
    assert not list((tmp_path / "repos" / "local__sample").glob(".clone-*"))  # temp dir cleaned up


def test_token_never_stored(tmp_path, origin):
    url, _ = origin
    token = fake_secret("github")
    snap = connect(url, token=token, repos_dir=tmp_path / "repos")
    config = (snap.path / ".git" / "config").read_text()
    assert token not in config
    assert git("remote", "get-url", "origin", cwd=snap.path) == url
    for p in snap.path.rglob("*"):
        if p.is_file():
            assert token.encode() not in p.read_bytes(), p


def test_snapshot_hash_stable_and_reconnect_reuses(tmp_path, origin):
    url, _ = origin
    a = connect(url, repos_dir=tmp_path / "repos")
    b = connect(url, repos_dir=tmp_path / "repos")
    assert a.path == b.path and a.snapshot_hash == b.snapshot_hash == tree_hash(a.path)
    (a.path / "app.py").write_text("changed")
    assert tree_hash(a.path) != a.snapshot_hash


def test_clone_failure_is_friendly(tmp_path):
    with pytest.raises(RepoError, match="git clone failed"):
        connect(f"file://{tmp_path}/missing.git", repos_dir=tmp_path / "repos")
    assert not list((tmp_path / "repos").rglob(".clone-*"))


def test_overview_lists_stack_routes_ui_models_and_env_names_only(tmp_path, origin):
    url, _ = origin
    snap = connect(url, repos_dir=tmp_path / "repos")
    ov = build_overview(snap.path)
    assert "Flask" in ov and "Python" in ov
    assert "`/login` — app.py" in ov and "`/` — app.py" in ov
    assert "templates/login.html" in ov
    assert "models.py" in ov and "(users)" in ov
    assert "- SECRET_KEY" in ov and "- DATABASE_URL" in ov      # names from .env.example
    assert "- .env" in ov                                       # listed as blocked
    assert "fixture-only-not-a-real-secret" not in ov           # .env VALUES never read
    assert len(ov) <= 12_000


def test_overview_truncates(tmp_path):
    for i in range(800):
        (tmp_path / f"file_{i:04d}.py").write_text("x = 1\n")
    ov = build_overview(tmp_path, limit=3000)
    assert len(ov) <= 3000 and ov.endswith("(truncated; use Glob/Grep for the rest)")
