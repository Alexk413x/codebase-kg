"""Graph-path resolution (`resolve.py`), caching, and the tool definitions in `server.py`."""

from __future__ import annotations

import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import migrate, resolve, server, tools
from codebase_kg.models import Meta, Node
from codebase_kg.store import CodeGraph
from codebase_kg.writer import build

FIX = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def reset_server_state() -> Iterator[None]:
    """The server remembers a resolved path; each test starts from cold."""
    server._graph_path = None
    yield
    server._graph_path = None


def _repo(tmp_path: Path) -> Path:
    """A repo-shaped tree with a built graph at knowledge/code_graph.db."""
    shutil.copytree(FIX / "android", tmp_path / "android")
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    migrate.convert(tmp_path / "android" / "KNOWLEDGE_GRAPH.md", knowledge / "code_graph.db")
    return tmp_path


def _resolved() -> Path | None:
    return resolve.resolve(resolve.from_process(sys.argv))


@contextmanager
def _graph() -> Iterator[CodeGraph]:
    g = CodeGraph(server._graph_file())
    try:
        yield g
    finally:
        g.close()


# --- path resolution ---------------------------------------------------------
def test_cli_arg_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    target = repo / "knowledge" / "code_graph.db"
    monkeypatch.setattr("sys.argv", ["server", str(target)])
    assert _resolved() == target.resolve()


def test_env_var_used_when_no_cli_arg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    target = repo / "knowledge" / "code_graph.db"
    monkeypatch.setattr("sys.argv", ["server"])
    monkeypatch.setenv("CODEBASE_KG_PATH", str(target))
    assert _resolved() == target.resolve()


def test_walks_up_to_knowledge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    deep = repo / "android" / "src" / "ui"
    monkeypatch.setattr("sys.argv", ["server"])
    monkeypatch.delenv("CODEBASE_KG_PATH", raising=False)
    monkeypatch.chdir(deep)
    assert _resolved() == (repo / "knowledge" / "code_graph.db").resolve()


def test_no_repo_root_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A graph sitting loose at the repo root is deliberately not found.
    build(tmp_path / "code_graph.db", Meta(codebase="x"), [Node(id="a", kind="K")])
    monkeypatch.setattr("sys.argv", ["server"])
    monkeypatch.delenv("CODEBASE_KG_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    assert _resolved() is None


# --- .local.md override ------------------------------------------------------
def _write_local(base: Path, body: str) -> None:
    (base / ".claude").mkdir(parents=True, exist_ok=True)
    (base / ".claude" / "codebase-kg.local.md").write_text(body, encoding="utf-8")


def test_local_graph_path_override(tmp_path: Path) -> None:
    build(tmp_path / "custom.db", Meta(codebase="x"), [Node(id="a", kind="K")])
    _write_local(tmp_path, "---\ngraph_path: custom.db\n---\n")
    assert resolve.local_graph_path(tmp_path) == tmp_path / "custom.db"


def test_legacy_kg_path_key_still_honored(tmp_path: Path) -> None:
    # Existing checkouts configured before the rename must keep working.
    build(tmp_path / "custom.db", Meta(codebase="x"), [Node(id="a", kind="K")])
    _write_local(tmp_path, "---\nkg_path: custom.db\n---\n")
    assert resolve.local_graph_path(tmp_path) == tmp_path / "custom.db"


def test_graph_path_wins_over_legacy_key(tmp_path: Path) -> None:
    _write_local(tmp_path, "---\nkg_path: old.db\ngraph_path: new.db\n---\n")
    assert resolve.local_graph_path(tmp_path) == tmp_path / "new.db"


def test_local_placeholder_is_ignored(tmp_path: Path) -> None:
    _write_local(tmp_path, "---\ngraph_path: <path to the db>\n---\n")
    assert resolve.local_graph_path(tmp_path) is None


def test_local_without_frontmatter_is_ignored(tmp_path: Path) -> None:
    _write_local(tmp_path, "graph_path: custom.db\n")
    assert resolve.local_graph_path(tmp_path) is None


def test_local_comment_tail_is_stripped(tmp_path: Path) -> None:
    _write_local(tmp_path, "---\ngraph_path: custom.db   # per-clone\n---\n")
    assert resolve.local_graph_path(tmp_path) == tmp_path / "custom.db"


# --- errors ------------------------------------------------------------------
def test_missing_graph_error_points_at_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["server"])
    monkeypatch.delenv("CODEBASE_KG_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError, match="/codebase-kg:build"):
        server._graph_file()


def test_unmigrated_repo_gets_migration_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The three consumer repos will hit this exact path before they migrate;
    # a bare "not found" would be a dead end.
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    shutil.copy(FIX / "android" / "KNOWLEDGE_GRAPH.md", knowledge / "KNOWLEDGE_GRAPH.md")
    monkeypatch.setattr("sys.argv", ["server"])
    monkeypatch.delenv("CODEBASE_KG_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError, match='kg_cli.py" migrate'):
        server._graph_file()


# --- opening -----------------------------------------------------------------
def test_a_rebuild_while_the_server_runs_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses to replace a file that anyone holds open. Caching the
    # connection across calls would therefore make /codebase-kg:refresh fail to
    # write its own output whenever the MCP server was running.
    repo = _repo(tmp_path)
    db = repo / "knowledge" / "code_graph.db"
    monkeypatch.setattr("sys.argv", ["server", str(db)])
    assert server._read("kg_stats", {})["nodes"] == 4
    build(db, Meta(codebase="rebuilt", root="src"), [Node(id="only", kind="K")])
    assert server._read("kg_stats", {})["codebase"] == "rebuilt"


def test_every_call_sees_the_current_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    db = repo / "knowledge" / "code_graph.db"
    monkeypatch.setattr("sys.argv", ["server", str(db)])
    build(db, Meta(codebase="second", root="src"), [Node(id="only", kind="K")])
    assert server._read("kg_stats", {})["nodes"] == 1


def test_peer_is_none_without_a_counterpart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "code_graph.db"
    build(db, Meta(codebase="solo", root="src"), [Node(id="a", kind="K")])
    monkeypatch.setattr("sys.argv", ["server", str(db)])
    with _graph() as g, tools.open_peer(g) as peer:
        assert peer is None


def test_peer_resolves_relative_to_the_graph(
    built_fixtures: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = built_fixtures / "android" / "code_graph.db"
    monkeypatch.setattr("sys.argv", ["server", str(db)])
    with _graph() as g, tools.open_peer(g) as peer:
        assert peer is not None and peer.meta.codebase == "ios"


def test_missing_peer_file_degrades_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "code_graph.db"
    build(db, Meta(codebase="x", root="src", counterpart="../gone/code_graph.db"),
          [Node(id="a", kind="K")])
    monkeypatch.setattr("sys.argv", ["server", str(db)])
    with _graph() as g, tools.open_peer(g) as peer:
        assert peer is None


# --- tool surface ------------------------------------------------------------
def test_every_tool_is_registered_and_no_others() -> None:
    import asyncio

    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert names == {
        "kg_search", "kg_node", "kg_neighborhood", "kg_find_by_kind",
        "kg_find_by_path", "kg_find_by_link", "kg_find_by_reference",
        "kg_upsert_node", "kg_delete_node", "kg_add_link", "kg_remove_link",
        "kg_add_reference", "kg_remove_reference",
        "kg_requirement", "kg_requirements_for", "kg_overlaps", "kg_known_issues",
        "kg_upsert_requirement", "kg_delete_requirement", "kg_confirm_requirement",
        "kg_upsert_known_issue", "kg_delete_known_issue", "kg_confirm_known_issue",
    }


def _mcp_tools() -> list[Any]:
    import asyncio

    return [t.to_mcp_tool() for t in asyncio.run(server.mcp.list_tools())]


QUERY_TOOLS = {
    "kg_search", "kg_node", "kg_neighborhood", "kg_find_by_kind", "kg_find_by_path",
    "kg_find_by_link", "kg_find_by_reference", "kg_requirement", "kg_requirements_for",
    "kg_overlaps", "kg_known_issues",
}
DESTRUCTIVE_TOOLS = {
    "kg_delete_node", "kg_remove_link", "kg_remove_reference", "kg_delete_requirement",
    "kg_delete_known_issue",
}
REPEATABLE_TOOLS = {
    "kg_upsert_node", "kg_add_link", "kg_add_reference", "kg_upsert_requirement",
    "kg_upsert_known_issue",
}
CONFIRM_TOOLS = {"kg_confirm_requirement", "kg_confirm_known_issue"}


def _properties(schema: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    yield from schema.get("properties", {}).items()


def test_descriptions_fit_the_client_limit_and_every_parameter_is_described() -> None:
    # Parameters of the tool, not the self-explanatory fields of a node patch.
    # Claude Code truncates a tool description at 2,048 characters.
    for tool in _mcp_tools():
        assert tool.description and len(tool.description) <= 2048, tool.name
        undescribed = [n for n, p in _properties(tool.input_schema) if not p.get("description")]
        assert undescribed == [], tool.name


def test_upsert_description_leads_with_atomicity() -> None:
    upsert = next(t for t in _mcp_tools() if t.name == "kg_upsert_node")
    assert upsert.description.startswith("Atomic")
    item = upsert.input_schema["properties"]["nodes"]["items"]
    assert {"id", "kind", "anchors", "edges", "rebaseline"} <= set(item["properties"])
    assert item["required"] == ["id"] and item["additionalProperties"] is False


def test_annotations_mark_queries_read_only_and_writes_closed_world() -> None:
    hints = {
        t.name: t.annotations.model_dump(by_alias=True, exclude_none=True)
        for t in _mcp_tools()
        if t.annotations is not None
    }
    assert set(hints) == QUERY_TOOLS | DESTRUCTIVE_TOOLS | REPEATABLE_TOOLS | CONFIRM_TOOLS
    for name in QUERY_TOOLS:
        assert hints[name] == {"readOnlyHint": True, "openWorldHint": False}, name
    for name in DESTRUCTIVE_TOOLS:
        assert hints[name] == {
            "readOnlyHint": False, "destructiveHint": True, "openWorldHint": False,
        }, name
    for name in REPEATABLE_TOOLS:
        assert hints[name] == {
            "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
            "openWorldHint": False,
        }, name
    for name in CONFIRM_TOOLS:
        assert hints[name] == {
            "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False,
        }, name


def test_server_instructions_are_short_and_name_the_graph_file() -> None:
    text = server.mcp.instructions or ""
    assert 0 < len(text) <= 600
    assert "knowledge/code_graph.db" in text and "kg_search" in text


def test_the_eval_mocks_carry_the_served_tool_list() -> None:
    """`claude plugin eval` gives mocked tools the descriptions and schemas in
    `_tools.json`; a stale copy evaluates descriptions the server no longer sends.
    `mcp/scripts/gen_catalog.py` rewrites it with the catalog."""
    import json

    from codebase_kg import core

    saved = Path(__file__).resolve().parents[2] / "evals" / "mocks" / "codebase-kg" / "_tools.json"
    assert json.loads(saved.read_text(encoding="utf-8"))["tools"] == core.CATALOG["tools"]
