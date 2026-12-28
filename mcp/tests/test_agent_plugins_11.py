"""Agent Plugins 1.1 root package: manifests, portable hooks and the 1.1 output contract."""

from __future__ import annotations

import itertools
import json
import os
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from codebase_kg.models import Anchor, Meta, Node
from codebase_kg.writer import build

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "hooks" / "kg_agent_plugins.py"
WRAPPER = ROOT / "hooks" / "kg-agent-plugins"
SCHEMA = "https://agent-plugins.org/schemas/1.1.0/"
KNOWN = "ui/Known.kt"
RANKER = "domain/Ranker.kt"

PLUGIN_FIELDS = {
    "$schema",
    "name",
    "version",
    "displayName",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
    "privacyPolicyUrl",
    "termsOfServiceUrl",
    "keywords",
    "extensions",
}


def _load(path: str) -> dict[str, Any]:
    data = json.loads((ROOT / path).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _graph(repo: Path) -> None:
    src = repo / "src"
    (src / "ui").mkdir(parents=True)
    (src / "domain").mkdir(parents=True)
    (src / KNOWN).write_text("class Known { fun a() {} }", encoding="utf-8")
    (src / RANKER).write_text("class Ranker { fun b() {} }", encoding="utf-8")
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="ap11", root="src", generated="2026-12-27"),
        [
            Node(id="known", kind="K", anchors=[Anchor(KNOWN, "Known")]),
            Node(id="ranker", kind="K", anchors=[Anchor(RANKER, "Ranker")]),
        ],
        source_root=src,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("CLAUDE_PROJECT_DIR", "SKIP_KG", "KG_STALE_ACK"):
        monkeypatch.delenv(name, raising=False)
    proj = tmp_path / "repo"
    _graph(proj)
    return proj


@pytest.fixture
def stale_repo(repo: Path) -> Path:
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    (repo / "src" / KNOWN).write_text(
        "class Rewritten { fun changed() {} }", encoding="utf-8"
    )
    _git(repo, "commit", "-q", "-am", "drift")
    return repo


def invoke(
    payload: Any, wrapper: bool = False, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    cmd = [str(WRAPPER)] if wrapper else [sys.executable, str(SCRIPT)]
    return subprocess.run(
        cmd,
        check=False,
        input=raw,
        text=True,
        capture_output=True,
        timeout=30,
        cwd=ROOT,
        env={**os.environ, **(env or {})},
    )


def event(repo: Path, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "hook_event_name": name,
        "session_id": "ap11-session",
        "cwd": str(repo),
        **fields,
    }


_RUN = uuid.uuid4().hex
_IDS = itertools.count()


def pre(
    repo: Path, tool: str, tool_input: Any, profile: dict[str, Any] | None = None
) -> dict[str, Any]:
    # A fresh tool_use_id per call: the shell search gate treats a repeated id as a duplicate handler.
    data = event(
        repo,
        "PreToolUse",
        tool_use_id=f"{_RUN}-{next(_IDS)}",
        tool_name=tool,
        tool_input=tool_input,
    )
    if profile is not None:
        data["tool_profile"] = profile
    return data


def test_root_manifests_follow_the_closed_1_1_schema() -> None:
    plugin = _load("plugin.json")
    assert plugin["$schema"] == SCHEMA + "plugin.schema.json"
    assert plugin["name"] == "codebase-kg"
    assert set(plugin) <= PLUGIN_FIELDS
    assert set(plugin["author"]) <= {"name", "email", "url"}
    mcp = _load("mcp.json")
    assert mcp["$schema"] == SCHEMA + "mcp.schema.json"
    assert set(mcp) == {"$schema", "mcpServers"}
    server = mcp["mcpServers"]["codebase-kg"]
    assert server == {"type": "stdio", "command": "./mcp/launch/kg-shim"}
    assert (ROOT / "mcp" / "launch" / "kg-shim").is_file()


def test_the_three_root_documents_agree_on_version_and_plugin_version() -> None:
    schemas = {
        _load(name)["$schema"] for name in ("plugin.json", "mcp.json", "hooks.json")
    }
    assert schemas == {
        SCHEMA + "plugin.schema.json",
        SCHEMA + "mcp.schema.json",
        SCHEMA + "hooks.schema.json",
    }
    claude = _load(".claude-plugin/plugin.json")
    assert _load("plugin.json")["version"] == claude["version"]


def test_root_hooks_json_is_the_portable_1_1_file() -> None:
    hooks = _load("hooks.json")
    assert set(hooks) == {"$schema", "hooks"}
    assert hooks["$schema"] == SCHEMA + "hooks.schema.json"
    assert set(hooks["hooks"]) == {"SessionStart", "PreToolUse", "PostToolUse"}
    for handlers in hooks["hooks"].values():
        assert handlers
        for handler in handlers:
            assert set(handler) <= {"command", "args", "extensions"}
            assert handler["command"] == "./hooks/kg-agent-plugins"
            assert " " not in handler["command"]
    assert WRAPPER.stat().st_mode & stat.S_IXUSR
    # The Antigravity CLI hooks that used to sit at the root are kept beside the adapters.
    prior = _load("hooks/antigravity-hooks.json")
    assert list(prior) == ["codebase-kg"]


def test_grep_of_mapped_code_is_denied_with_flat_1_1_json(repo: Path) -> None:
    proc = invoke(pre(repo, "Grep", {"pattern": "Known", "path": "src"}))
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert set(out) == {"decision", "reason"}
    assert out["decision"] == "deny"
    assert "graph" in out["reason"]


def test_repeat_of_a_denied_search_prints_nothing(repo: Path) -> None:
    payload = pre(repo, "Grep", {"pattern": "Known", "path": "src"})
    assert json.loads(invoke(payload).stdout)["decision"] == "deny"
    again = invoke(payload)
    assert again.returncode == 0
    assert again.stdout == ""


def test_shell_profile_drives_the_search_gate_and_push_gate(
    repo: Path, stale_repo: Path
) -> None:
    search = pre(
        repo,
        "run_command",
        {},
        {"name": "shell", "input": {"command": "grep -rn Known src"}},
    )
    out = json.loads(invoke(search).stdout)
    assert out["decision"] == "deny"
    push = pre(
        stale_repo,
        "exec_command",
        {},
        {"name": "shell", "input": {"command": "git push"}},
    )
    denied = json.loads(invoke(push).stdout)
    assert denied["decision"] == "deny"
    assert "push blocked" in denied["reason"]


def test_mcp_profile_graph_query_grants_search_credit(repo: Path) -> None:
    query = pre(
        repo,
        "mcp__codebase-kg__kg_search",
        {},
        {
            "name": "mcp",
            "input": {"name": "kg_search", "arguments": {"query": "Known"}},
        },
    )
    credited = invoke(query)
    assert credited.returncode == 0
    assert credited.stdout == ""
    for index in range(3):
        allowed = invoke(pre(repo, "Grep", {"pattern": f"Term{index}", "path": "src"}))
        assert allowed.stdout == ""
    denied = json.loads(
        invoke(pre(repo, "Grep", {"pattern": "Later", "path": "src"})).stdout
    )
    assert denied["decision"] == "deny"


def test_native_shell_tool_without_a_profile_still_reaches_the_push_gate(
    stale_repo: Path,
) -> None:
    out = json.loads(invoke(pre(stale_repo, "Bash", {"command": "git push"})).stdout)
    assert out["decision"] == "deny"


def test_file_profiles_are_not_treated_as_searches(repo: Path) -> None:
    for profile in ("file.read", "file.modify"):
        view = (
            {"path": str(repo / "src" / KNOWN)}
            if profile == "file.read"
            else {
                "operations": [{"kind": "edit", "path": str(repo / "src" / KNOWN)}],
            }
        )
        proc = invoke(
            pre(
                repo,
                "Grep",
                {"pattern": "Known", "path": "src"},
                {"name": profile, "input": view},
            )
        )
        assert proc.returncode == 0
        assert proc.stdout == ""


def test_commit_check_returns_additional_context(tmp_path: Path) -> None:
    proj = tmp_path / "repo"
    _graph(proj)
    _git(proj.parent, "init", "-q", "-b", "main", str(proj))
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "base")
    (proj / "src" / "ui" / "Extra.kt").write_text("class Extra {}", encoding="utf-8")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "extra")
    payload = event(
        proj,
        "PostToolUse",
        tool_use_id="t2",
        tool_name="shell",
        tool_input={},
        tool_result={},
        tool_profile={
            "name": "shell",
            "input": {"command": "git commit -m extra"},
            "result": {"output": "", "exit_code": 0},
        },
    )
    proc = invoke(payload)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert set(out) == {"additional_context"}
    assert "Extra.kt" in out["additional_context"]


def test_post_of_a_non_commit_prints_nothing(repo: Path) -> None:
    payload = event(
        repo,
        "PostToolUse",
        tool_use_id="t3",
        tool_name="Bash",
        tool_input={"command": "git status"},
        tool_result="",
    )
    proc = invoke(payload)
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_session_start_prints_nothing_or_only_additional_context(repo: Path) -> None:
    proc = invoke(event(repo, "SessionStart"))
    assert proc.returncode == 0
    if proc.stdout.strip():
        assert set(json.loads(proc.stdout)) == {"additional_context"}


def test_wrapper_runs_the_adapter_and_plugin_root_is_honored(repo: Path) -> None:
    proc = invoke(
        pre(repo, "Grep", {"pattern": "Known", "path": "src"}),
        wrapper=True,
        env={"PLUGIN_ROOT": str(ROOT), "PLUGIN_DATA": str(repo / ".plugin-data")},
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["decision"] == "deny"


@pytest.mark.parametrize(
    "raw", ["", "not json", "[]", "null", '{"hook_event_name": "Stop"}']
)
def test_malformed_empty_or_unhandled_stdin_fails_open(raw: str) -> None:
    proc = invoke(raw)
    assert proc.returncode == 0
    assert proc.stdout == ""
