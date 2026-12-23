"""The push check, run for real: git, a bare remote, the shipped pre-push hook, and the agent gates.

A push that publishes a stale graph is stopped. A push that publishes nothing stale passes the git hook.
The hook answers from git's own stdin, so each case pushes for real and reads git's exit code. The hook
files and the setup snippets are the shipped ones, not copies written here.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from codebase_kg import push_gate
from codebase_kg.models import Anchor, Meta, Node
from codebase_kg.writer import build

ROOT = Path(__file__).resolve().parents[2]
GIT_HOOKS = ROOT / "git-hooks"
GATE = ROOT / "hooks" / "kg_push_gate.py"
SETUP = ROOT / "skills" / "setup" / "SKILL.md"
README = GIT_HOOKS / "README.md"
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


def _install_hook(root: Path, wrapper: str | None = None) -> None:
    """The shipped wrapper and checker, or `wrapper` as the hook beside the shipped checker."""
    hooks = root / ".git" / "hooks"
    shutil.copy(GIT_HOOKS / "kg_pre_push.py", hooks / "kg_pre_push.py")
    hook = hooks / "pre-push"
    if wrapper is None:
        shutil.copy(GIT_HOOKS / "pre-push", hook)
    else:
        hook.write_bytes(wrapper.encode("utf-8"))
    hook.chmod(0o755)


def _snippets() -> list[str]:
    """The blocks that setup and the README tell a repo to add to its own pre-push."""
    found = []
    for doc in (SETUP, README):
        fences = re.findall(r"^([ \t]*)```sh\n(.*?)^\1```$", doc.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
        found += [textwrap.dedent(body) for _, body in fences if '$PY "$(dirname "$0")/kg_pre_push.py"' in body]
    assert len(found) == 3
    return found


def _gate_reasons(root: Path, command: str) -> list[str]:
    """What each agent gate says: the hook script, then the server. `""` is no deny."""
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(root)}
    script = subprocess.run(
        [sys.executable, str(GATE)], input=json.dumps(payload), capture_output=True, text=True, check=True
    ).stdout
    server = push_gate.call({"tool_name": "Bash", "command": command, "cwd": str(root)})["content"][0]["text"]
    reasons = []
    for raw in (script, server):
        out = json.loads(raw or "{}").get("hookSpecificOutput", {})
        reasons.append(out.get("permissionDecisionReason", "") if out.get("permissionDecision") == "deny" else "")
    return reasons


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


def test_a_push_that_publishes_nothing_passes_the_shipped_hook_while_head_is_stale(repo: Path) -> None:
    result = _push(repo, "origin", "HEAD~1:refs/heads/main")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("which", range(3))
def test_a_setup_snippet_stops_a_stale_push(repo: Path, which: int) -> None:
    _install_hook(repo, "#!/bin/sh\n" + _snippets()[which])
    result = _push(repo, "origin", "HEAD:refs/heads/main")
    assert result.returncode != 0, result.stderr
    assert "PUSH BLOCKED" in result.stderr


@pytest.mark.parametrize("remote", ["origin", "fork"])
@pytest.mark.parametrize("which", range(3))
def test_a_setup_snippet_behind_a_stdin_reader_stops_a_stale_push(
    repo: Path, tmp_path: Path, which: int, remote: str
) -> None:
    """The refs are gone before the check runs, so it checks HEAD. `fork` leaves no
    `origin` and no upstream, so there is no range to compare either."""
    if remote == "fork":
        _git(tmp_path, "init", "-q", "--bare", str(tmp_path / "fork.git"))
        _git(repo, "remote", "remove", "origin")
        _git(repo, "remote", "add", "fork", str(tmp_path / "fork.git"))
    _install_hook(repo, "#!/bin/sh\ncat >/dev/null\n" + _snippets()[which])
    result = _push(repo, remote, "HEAD:refs/heads/main")
    assert result.returncode != 0, result.stderr
    assert "No refs reached this check on stdin" in result.stderr


def test_a_shipped_wrapper_without_a_graph_change_allows_a_clean_branch(repo: Path) -> None:
    result = _push(repo, "origin", "HEAD~1:refs/heads/release")
    assert result.returncode == 0, result.stderr


OLD_CALLS = [
    '$PY "$DIR/kg_pre_push.py"',
    '"$PY" "$DIR/kg_pre_push.py" || exit 1',
    '  $PY "$(dirname "$0")/kg_pre_push.py" || exit $?',
    '  $PY "$(dirname "$0")/kg_pre_push.py" || kg_status=$?',
    'python3 .githooks/kg_pre_push.py',
]
UNTOUCHED = [
    "# NOTE: kg_pre_push.py reads stdin; see kg_pre_push.py",
    '[ -f "$DIR/kg_pre_push.py" ] || exit 0',
    'CHECK="$DIR/kg_pre_push.py"',
    'if [ -n "$PY" ] && [ -f "$(dirname "$0")/kg_pre_push.py" ]; then',
]


def test_the_setup_command_adds_the_arguments_to_an_installed_call(tmp_path: Path) -> None:
    fences = re.findall(r"^([ \t]*)```sh\n(.*?)^\1```$", SETUP.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    (command,) = [textwrap.dedent(body) for _, body in fences if "sed -E" in body]
    hook = tmp_path / "pre-push"
    hook.write_bytes(("\n".join(["#!/bin/sh", *UNTOUCHED, *OLD_CALLS]) + "\n").encode("utf-8"))
    hook.chmod(0o755)
    command = command.replace("<hooks dir>", tmp_path.as_posix())

    for _ in range(2):
        subprocess.run(["sh", "-c", command], check=True, capture_output=True)

    lines = hook.read_text(encoding="utf-8").splitlines()
    assert lines[1 : 1 + len(UNTOUCHED)] == UNTOUCHED
    assert lines[1 + len(UNTOUCHED) :] == [
        call.replace('kg_pre_push.py"', 'kg_pre_push.py" "$@"') if 'py"' in call else call + ' "$@"'
        for call in OLD_CALLS
    ]
    assert hook.stat().st_mode & 0o100
    assert not list(tmp_path.glob("pre-push.*"))


def _configure_graph(repo: Path, value: str) -> None:
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / ".claude" / "codebase-kg.local.md").write_text(f"---\ngraph_path: {value}\n---\n", encoding="utf-8")


@pytest.mark.parametrize("spelling", ["absolute", "through a link", "outside the repo"])
def test_an_absolute_graph_path_still_stops_a_stale_push(repo: Path, tmp_path: Path, spelling: str) -> None:
    graph = repo / "knowledge" / "code_graph.db"
    if spelling == "through a link":
        (tmp_path / "link").symlink_to(repo, target_is_directory=True)
        graph = tmp_path / "link" / "knowledge" / "code_graph.db"
    elif spelling == "outside the repo":
        graph = Path(shutil.copy(graph, tmp_path / "elsewhere.db"))
    _configure_graph(repo, graph.as_posix())

    result = _push(repo, "origin", "HEAD:refs/heads/main")

    assert result.returncode != 0, result.stderr
    assert all("push blocked" in reason for reason in _gate_reasons(repo, "git push"))


def test_an_absolute_graph_path_is_read_from_the_pushed_commit(repo: Path) -> None:
    """A graph rebuilt in the working tree and not committed does not clear the block."""
    _configure_graph(repo, (repo / "knowledge" / "code_graph.db").as_posix())
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [Node(id="known", kind="K", anchors=[Anchor(KNOWN, "Known")])],
        source_root=repo / "src",
    )
    assert _push(repo, "origin", "HEAD:refs/heads/main").returncode != 0
    assert all("push blocked" in reason for reason in _gate_reasons(repo, "git push"))


SAME_COMMAND = "This command also commits."


@pytest.mark.parametrize(
    "command",
    [
        "git push origin fix/commit-text",
        "git push origin commit",
        "echo commit && git push",
        "git push && git commit --allow-empty -m later",
    ],
)
def test_the_word_commit_alone_adds_no_commit_warning(repo: Path, command: str) -> None:
    reasons = _gate_reasons(repo, command)
    assert all("push blocked" in reason for reason in reasons), reasons
    assert not any(SAME_COMMAND in reason for reason in reasons), reasons


@pytest.mark.parametrize(
    "command",
    [
        "git commit --allow-empty -m wip && git push",
        "git -C . -c user.name=t commit --allow-empty -m wip && git push",
        "bash -c 'git commit --allow-empty -m wip && git push'",
    ],
)
def test_a_commit_before_the_push_adds_the_commit_warning(repo: Path, command: str) -> None:
    reasons = _gate_reasons(repo, command)
    assert all(SAME_COMMAND in reason for reason in reasons), reasons


def test_the_hook_readme_says_every_branch_is_gated() -> None:
    section = README.read_text(encoding="utf-8").split("## The one thing that blocks")[1].split("\n## ")[0]
    assert "master" not in section
    assert "every branch" in section
