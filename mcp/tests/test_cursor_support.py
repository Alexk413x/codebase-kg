"""Cursor adapter stays on the shared local gates."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from codebase_kg.models import Anchor, Meta, Node
from codebase_kg.writer import build

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "hooks" / "kg_cursor.py"
KNOWN = "ui/Known.kt"
RANKER = "domain/Ranker.kt"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout


def _graph(repo: Path) -> None:
    src = repo / "src"
    (src / "ui").mkdir(parents=True)
    (src / "domain").mkdir(parents=True)
    (src / KNOWN).write_text("class Known { fun a() {} }", encoding="utf-8")
    (src / RANKER).write_text("class Ranker { fun b() {} }", encoding="utf-8")
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="cursor", root="src", generated="2026-12-27"),
        [
            Node(id="known", kind="K", anchors=[Anchor(KNOWN, "Known")]),
            Node(id="ranker", kind="K", anchors=[Anchor(RANKER, "Ranker")]),
        ],
        source_root=src,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv("SKIP_KG", raising=False)
    monkeypatch.delenv("KG_STALE_ACK", raising=False)
    proj = tmp_path / "repo"
    _graph(proj)
    return proj


@pytest.fixture
def stale_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv("SKIP_KG", raising=False)
    monkeypatch.delenv("KG_STALE_ACK", raising=False)
    proj = tmp_path / "repo"
    _graph(proj)
    _git(proj.parent, "init", "-q", str(proj))
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "base")
    (proj / "src" / KNOWN).write_text("class Rewritten { fun changed() {} }", encoding="utf-8")
    _git(proj, "commit", "-q", "-am", "drift")
    return proj


def invoke(mode: str, payload: Any, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(SCRIPT), mode],
        check=False, input=raw, text=True, capture_output=True, timeout=30, cwd=cwd or ROOT,
    )


def parsed(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert proc.returncode == 0, proc.stderr
    text = proc.stdout.strip()
    if not text:
        return {}
    data = json.loads(text)
    assert isinstance(data, dict)
    return data


def cursor_payload(repo: Path, tool: str, tool_input: dict[str, Any], session: str = "cursor-session") -> dict[str, Any]:
    return {
        "conversation_id": session,
        "hook_event_name": "preToolUse",
        "cwd": str(repo),
        "workspace_roots": [str(repo)],
        "tool_name": tool,
        "tool_input": tool_input,
    }


def test_manifest_points_at_cursor_files() -> None:
    manifest = json.loads((ROOT / ".cursor-plugin" / "plugin.json").read_text())
    claude = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["version"] == claude["version"]
    assert manifest["skills"] == "./skills/"
    assert manifest["hooks"] == "./hooks/cursor-hooks.json"
    assert manifest["mcpServers"] == "./mcp/cursor.mcp.json"
    mcp = json.loads((ROOT / "mcp" / "cursor.mcp.json").read_text())
    assert mcp["mcpServers"]["codebase-kg"]["command"] == "${CURSOR_PLUGIN_ROOT}/mcp/launch/kg-shim"
    hooks = json.loads((ROOT / "hooks" / "cursor-hooks.json").read_text())
    assert hooks["version"] == 1
    assert set(hooks["hooks"]) == {"sessionStart", "preToolUse", "postToolUse"}
    assert hooks["hooks"]["preToolUse"][0]["matcher"] == "Shell|Grep|Glob|MCP:.*"


def test_grep_of_mapped_code_is_denied(repo: Path) -> None:
    out = parsed(invoke("pre", cursor_payload(repo, "Grep", {"pattern": "Known", "path": "src"})))
    assert out["permission"] == "deny"
    assert "graph" in out["agent_message"]
    assert out["user_message"] == out["agent_message"]


def test_repeat_of_a_denied_search_is_allowed(repo: Path) -> None:
    payload = cursor_payload(repo, "Grep", {"pattern": "Known", "path": "src"})
    assert parsed(invoke("pre", payload))["permission"] == "deny"
    assert parsed(invoke("pre", payload)) == {}


def test_graph_query_grants_search_credit(repo: Path) -> None:
    assert parsed(invoke("pre", cursor_payload(repo, "MCP:kg_search", {}))) == {}
    for index in range(3):
        assert parsed(invoke("pre", cursor_payload(repo, "Grep", {"pattern": f"Term{index}", "path": "src"}))) == {}
    denied = parsed(invoke("pre", cursor_payload(repo, "Grep", {"pattern": "Later", "path": "src"})))
    assert denied["permission"] == "deny"


def test_stale_push_is_denied_and_skip_allows_it(stale_repo: Path) -> None:
    denied = parsed(invoke("pre", cursor_payload(stale_repo, "Shell", {"command": "git push"})))
    assert denied["permission"] == "deny"
    assert "push blocked" in denied["agent_message"]
    assert parsed(invoke("pre", cursor_payload(stale_repo, "Shell", {"command": "SKIP_KG=1 git push"}))) == {}
    assert parsed(invoke("pre", cursor_payload(stale_repo, "Shell", {"command": "KG_STALE_ACK=1 git push"}))) == {}


def test_clean_push_is_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKIP_KG", raising=False)
    proj = tmp_path / "repo"
    _graph(proj)
    _git(proj.parent, "init", "-q", str(proj))
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "base")
    assert parsed(invoke("pre", cursor_payload(proj, "Shell", {"command": "git push"}))) == {}


def test_commit_check_reports_unmapped_source(tmp_path: Path) -> None:
    proj = tmp_path / "repo"
    _graph(proj)
    _git(proj.parent, "init", "-q", "-b", "main", str(proj))
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "base")
    (proj / "src" / "ui" / "Extra.kt").write_text("class Extra {}", encoding="utf-8")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "extra")
    payload = cursor_payload(proj, "Shell", {"command": "git commit -m extra"})
    payload["hook_event_name"] = "postToolUse"
    out = parsed(invoke("post", payload))
    assert "additional_context" in out
    assert "Extra.kt" in out["additional_context"]
    assert "permission" not in out


def test_post_ignores_a_command_that_is_not_a_commit(repo: Path) -> None:
    payload = cursor_payload(repo, "Shell", {"command": "git status"})
    assert parsed(invoke("post", payload)) == {}


def test_session_exits_zero_and_prints_json_or_nothing(repo: Path) -> None:
    proc = invoke("session", {"session_id": "cursor-session", "workspace_roots": [str(repo)]})
    assert proc.returncode == 0
    text = proc.stdout.strip()
    if text:
        data = json.loads(text)
        assert set(data) <= {"additional_context"}


@pytest.mark.parametrize("raw", ["", "not json", "[]", "null"])
def test_malformed_or_empty_stdin_fails_open(raw: str) -> None:
    for mode in ("pre", "post", "session"):
        proc = invoke(mode, raw)
        assert proc.returncode == 0
        assert proc.stdout.strip() == ""
