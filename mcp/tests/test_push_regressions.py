"""The push check, run for real: git, a bare remote, the installed pre-push hook, and the agent gate.

Each case asks the same question of both: does a push that publishes a stale graph get stopped? A push
that publishes nothing stale is not stopped. The hook answers from git's own stdin, so each case pushes
for real and reads git's exit code.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from codebase_kg import push_gate
from codebase_kg.models import Anchor, Meta, Node
from codebase_kg.writer import build

HOOK = Path(__file__).resolve().parents[2] / "git-hooks" / "kg_pre_push.py"
KNOWN = "ui/Known.kt"
RANKER = "domain/Ranker.kt"


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
         "-c", "core.autocrlf=false", *args],
        cwd=cwd, check=check, capture_output=True, text=True,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo with a graph that matches the committed source, origin holding that commit, and HEAD stale."""
    monkeypatch.delenv("SKIP_KG", raising=False)
    monkeypatch.delenv("KG_STALE_ACK", raising=False)
    root = tmp_path / "repo"
    src = root / "src"
    (src / "ui").mkdir(parents=True)
    (src / "domain").mkdir(parents=True)
    (src / KNOWN).write_text("class Known { fun a() {} }", encoding="utf-8")
    (src / RANKER).write_text("class Ranker { fun b() {} }", encoding="utf-8")
    build(
        root / "knowledge" / "code_graph.db",
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [
            Node(id="known", kind="K", anchors=[Anchor(KNOWN, "Known")]),
            Node(id="ranker", kind="K", anchors=[Anchor(RANKER, "Ranker")]),
        ],
        source_root=src,
    )
    _git(tmp_path, "init", "-q", str(root))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "clean")
    clean = _git(root, "rev-parse", "HEAD").stdout.strip()
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(root, "remote", "add", "origin", str(bare))
    _git(root, "push", "-q", "origin", "HEAD:refs/heads/main")
    _git(root, "push", "-q", "origin", "HEAD:refs/heads/feature")
    (src / KNOWN).write_text("class Rewritten { fun changed() {} }", encoding="utf-8")
    _git(root, "commit", "-q", "-am", "drift")
    _install_hook(root)
    assert clean
    return root


def _install_hook(root: Path) -> None:
    hook = root / ".git" / "hooks" / "pre-push"
    hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HOOK}" "$@"\n', encoding="utf-8")
    hook.chmod(0o755)


def _push(root: Path, *args: str) -> subprocess.CompletedProcess:
    return _git(root, "push", *args, check=False)


def _gate_denies(root: Path, command: str) -> bool:
    out = push_gate.call({"tool_name": "Bash", "command": command, "cwd": str(root)})
    return '"permissionDecision": "deny"' in out["content"][0]["text"]


def test_a_commit_then_no_verify_push_of_a_stale_head_is_denied(repo: Path) -> None:
    """Regression 1: the commit in the command runs after the gate reads HEAD, so the gate must still deny."""
    assert _gate_denies(repo, "git commit -q --allow-empty -m wip && git push --no-verify origin main")


def test_a_push_to_another_remote_of_a_stale_head_is_stopped_by_both(repo: Path, tmp_path: Path) -> None:
    """Regression 2: origin has HEAD, but the push goes to `fork`. The hook reads the pushed refs and blocks."""
    fork = tmp_path / "fork.git"
    _git(tmp_path, "init", "-q", "--bare", str(fork))
    _git(repo, "remote", "add", "fork", str(fork))
    result = _push(repo, "fork", "HEAD:refs/heads/main")
    assert result.returncode != 0, result.stderr
    assert _gate_denies(repo, "git push fork HEAD:refs/heads/main")


def test_a_deleted_remote_branch_does_not_clear_a_stale_push(repo: Path) -> None:
    """Regression 3: the remote branch is gone, but `refs/remotes/origin/main` still names the old commit."""
    subprocess.run(["git", "--git-dir", str(repo.parent / "origin.git"), "update-ref", "-d", "refs/heads/main"],
                   check=True, capture_output=True)
    result = _push(repo, "origin", "HEAD:refs/heads/main")
    assert result.returncode != 0, result.stderr
    assert _gate_denies(repo, "git push origin HEAD:refs/heads/main")


def test_the_hook_allows_a_clean_tag_while_the_gate_denies_it_because_head_is_stale(repo: Path) -> None:
    """Deliberate difference, not a bug: the git hook checks the commits a push publishes, so a tag on a
    clean commit passes. The agent gate checks HEAD on every push, as on main, so a stale HEAD is denied
    even when the push sends only the clean tag. A stale graph blocks every push; clearing the gate means
    refreshing and committing the graph."""
    _git(repo, "tag", "v1", "HEAD~1")
    hook_result = _push(repo, "origin", "v1")
    assert hook_result.returncode == 0, hook_result.stderr
    assert _gate_denies(repo, "git push origin v1")
