"""The served tool catalog against the fastmcp registrations it is generated from.

The server never imports fastmcp: it serves `catalog.json` and checks
arguments itself (`core.validate`). These tests fail when the catalog and the
registrations in `server.py` differ, or when the core accepts, refuses or
coerces an argument differently from fastmcp's pydantic validation.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import core, edits, resolve, server
from fastmcp import Client

ROOT = Path(__file__).resolve().parents[2]


def test_the_catalog_matches_the_registrations() -> None:
    """Regenerate with `uv run --frozen python scripts/gen_catalog.py` from `mcp/`."""
    committed = json.loads((ROOT / "mcp" / "src" / "codebase_kg" / "catalog.json").read_text(encoding="utf-8"))
    assert committed == server.catalog()
    assert core.CATALOG == committed
    assert core.INSTRUCTIONS == server.INSTRUCTIONS


def test_the_catalog_carries_no_fastmcp_metadata() -> None:
    assert "fastmcp" not in json.dumps(core.CATALOG)


def test_only_the_entry_point_is_always_loaded() -> None:
    """A deferred `kg_search` costs a tool search before the first graph query, and the search gate
    denies text searches until that query runs. Every other tool stays deferrable."""
    flagged = {tool["name"]: tool["_meta"] for tool in core.CATALOG["tools"] if "_meta" in tool}
    assert flagged == {"kg_search": {"anthropic/alwaysLoad": True}}


def test_every_tool_has_a_written_title_and_repeat_safe_writes_say_so() -> None:
    tools = {tool["name"]: tool for tool in core.CATALOG["tools"]}
    for name, tool in tools.items():
        assert tool["title"] and tool["title"] != name.replace("_", " ").title(), name
    repeatable = {name for name, tool in tools.items() if tool["annotations"].get("idempotentHint")}
    assert repeatable == {
        "kg_upsert_node", "kg_add_link", "kg_add_reference", "kg_upsert_requirement", "kg_upsert_known_issue",
    }


NODE = "feed_ranker"
# The seeded rows sit on another node, so they never block a delete of `NODE`.
SEEDED_NODE = "saved_article"
REQ = "RULE-1"
ISSUE = "KI-1"


@pytest.fixture(scope="module")
def seeded_graph(built_fixtures: Path, tmp_path_factory: pytest.TempPathFactory) -> bytes:
    path = tmp_path_factory.mktemp("seeded") / "code_graph.db"
    path.write_bytes((built_fixtures / "android" / "code_graph.db").read_bytes())
    edits.upsert_requirement(path, [{
        "id": REQ,
        "title": "A saved article appears once",
        "requirement": "Saving an article that is already saved keeps one row.",
        "origin": "stated",
        "links": [{"kind": "implemented-by", "node": SEEDED_NODE}],
    }])
    edits.upsert_known_issue(path, [{"id": ISSUE, "node": SEEDED_NODE, "symptom": "A saved article can repeat."}])
    return path.read_bytes()


@pytest.fixture
def graph(built_fixtures: Path, seeded_graph: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "android" / "code_graph.db"
    shutil.copytree(built_fixtures / "android" / "src", path.parent / "src")
    path.write_bytes(seeded_graph)
    monkeypatch.setattr("sys.argv", ["codebase-kg", str(path)])
    monkeypatch.setattr(server, "_graph_path", None)
    return path


def _reference(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    async def run() -> Any:
        async with Client(server.mcp) as client:
            return await client.call_tool(name, args, raise_on_error=False)

    result = asyncio.run(run())
    return result.is_error, json.loads(json.dumps(result.structured_content))


def _core(graph: Path, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
    result = core.Core(None).call_tool(resolve.Connection(cwd=graph.parent, explicit=graph), name, args)
    return result["isError"], result.get("structuredContent")


NEW_REQUIREMENT = {
    "id": "RULE-2",
    "title": "The feed ranks fresh articles first",
    "requirement": "Of two articles with equal weight, the fresher one ranks higher.",
    "acceptance": "A ranking test orders them by freshness.",
    "why": "Readers expect recent items.",
    "status": "partial",
    "gap": "No test covers ties.",
    "origin": "inferred",
    "section": "Feed",
    "links": [{"kind": "tested-by", "node": NODE}],
}
NEW_ISSUE = {
    "id": "KI-2",
    "node": NODE,
    "symptom": "Equal scores order randomly.",
    "workaround": "Sort by id afterwards.",
    "url": "https://example.com/issues/ranking",
}
DELETE_FLAGS = (True, "true", "yes", 1, 1.0, False, "false", "off", 0, "maybe", 2, None)
VALID_ROW_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("kg_requirement", {"id": REQ}),
    ("kg_requirements_for", {"node_or_path": SEEDED_NODE}),
    ("kg_overlaps", {}),
    ("kg_known_issues", {}),
    ("kg_upsert_requirement", {"requirements": [NEW_REQUIREMENT]}),
    ("kg_delete_requirement", {"ids": [REQ]}),
    ("kg_confirm_requirement", {"id": REQ, "reason": "Read the code."}),
    ("kg_upsert_known_issue", {"known_issues": [NEW_ISSUE]}),
    ("kg_delete_known_issue", {"ids": [ISSUE]}),
    ("kg_confirm_known_issue", {"id": ISSUE, "reason": "Reproduced."}),
]

CASES: list[tuple[str, dict[str, Any]]] = [
    *[("kg_neighborhood", {"id": NODE, "depth": depth}) for depth in (
        2, "2", " 2 ", "+2", "2.0", 2.0, 2.5, "2.5", "two", "1e1", "", True, False, None, [2], "1_0",
    )],
    *[("kg_find_by_kind", {"kind": "", "limit": limit}) for limit in (
        0, 1, "3", 3.0, 1000, 1001, "1001", -1, None,
    )],
    ("kg_find_by_kind", {"kind": "", "offset": -1}),
    ("kg_find_by_kind", {"kind": "", "offset": "2"}),
    ("kg_find_by_kind", {}),
    ("kg_find_by_kind", {"kind": 3}),
    ("kg_search", {"query": "feed"}),
    ("kg_search", {"query": "feed", "kind": None}),
    ("kg_search", {"query": "feed", "kind": 3}),
    ("kg_search", {"query": 5}),
    ("kg_search", {"query": None}),
    ("kg_search", {"query": "feed", "extra": 1}),
    ("kg_node", {"id": NODE}),
    ("kg_node", {"id": ["x"]}),
    ("kg_find_by_kind", {"kind": "", "limit": "2"}),
    ("kg_find_by_kind", {"kind": "", "limit": True}),
    ("kg_find_by_reference", {"query": None}),
    *[("kg_delete_node", {"ids": [NODE], "dry_run": flag}) for flag in (
        True, "true", "True", "yes", "on", "t", "y", "1", 1, 1.0, "maybe", 2, None, 0.5,
    )],
    *[("kg_delete_node", {"ids": ["no_such_node"], "dry_run": flag}) for flag in (
        False, "false", "off", "no", "n", "f", "0", 0, 0.0,
    )],
    ("kg_delete_node", {"ids": [NODE, 1]}),
    ("kg_delete_node", {"ids": "x"}),
    ("kg_delete_node", {"ids": [NODE], "cascade_inbound": "yes"}),
    ("kg_upsert_node", {"nodes": [{"kind": "K"}]}),
    ("kg_upsert_node", {"nodes": "x"}),
    ("kg_upsert_node", {"nodes": [1]}),
    ("kg_upsert_node", {"nodes": [{"id": NODE, "section": 5}]}),
    ("kg_upsert_node", {"nodes": [{"id": NODE, "note": "kept", "section": "S"}]}),
    ("kg_upsert_node", {"nodes": [{"id": NODE, "rebaseline": "yes"}]}),
    ("kg_upsert_node", {"nodes": [{"id": NODE, "anchorz": ["x"]}]}),
    ("kg_upsert_node", {"nodes": [{"id": NODE, "references": [{"urll": "https://example.com"}]}]}),
    ("kg_upsert_node", {"nodes": []}),
    ("kg_add_link", {"node_id": NODE, "target": "peer.db#x"}),
    ("kg_add_link", {"node_id": NODE, "target": "peer.db#x", "kind": None}),
    ("kg_add_link", {"node_id": 1, "target": "peer.db#x"}),
    ("kg_add_reference", {"node_id": NODE, "url": "https://example.com", "path": None}),
    ("kg_add_reference", {"node_id": NODE, "url": "https://example.com", "title": 3}),
    ("kg_remove_reference", {"node_id": NODE, "url": "https://example.com", "symbol": None}),
    *VALID_ROW_CALLS,
    ("kg_requirement", {"id": "NO-SUCH"}),
    ("kg_requirement", {"id": [REQ]}),
    ("kg_requirement", {"id": 1}),
    ("kg_requirement", {}),
    ("kg_requirement", {"id": REQ, "extra": 1}),
    ("kg_requirements_for", {"node_or_path": "room/SavedArticleEntity.kt"}),
    ("kg_requirements_for", {"node_or_path": 3}),
    ("kg_requirements_for", {"node_or_path": None}),
    ("kg_requirements_for", {}),
    ("kg_requirements_for", {"node_or_path": SEEDED_NODE, "extra": 1}),
    *[("kg_overlaps", {"threshold": threshold}) for threshold in (
        0.4, 0, 1, "0.5", " 0.5 ", "1", "two", True, False, None, [0.4], 1.5, -0.1,
    )],
    ("kg_overlaps", {"extra": 1}),
    ("kg_known_issues", {"node_or_path": None}),
    ("kg_known_issues", {"node_or_path": SEEDED_NODE}),
    ("kg_known_issues", {"node_or_path": 3}),
    ("kg_known_issues", {"extra": 1}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "section": "Saved"}]}),
    ("kg_upsert_requirement", {"requirements": []}),
    ("kg_upsert_requirement", {"requirements": "x"}),
    ("kg_upsert_requirement", {"requirements": [1]}),
    ("kg_upsert_requirement", {"requirements": [{"title": "No id"}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": 1}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "title": 5}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "status": "finished"}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "links": "x"}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "links": [1]}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "titel": "x"}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "fingerprint": None}]}),
    ("kg_upsert_requirement", {"requirements": [{"id": REQ, "links": [{"kind": "tested-by", "nod": NODE}]}]}),
    ("kg_upsert_requirement", {}),
    ("kg_upsert_requirement", {"requirements": [NEW_REQUIREMENT], "extra": 1}),
    *[("kg_delete_requirement", {"ids": [REQ], "dry_run": flag}) for flag in DELETE_FLAGS],
    ("kg_delete_requirement", {"ids": ["NO-SUCH"]}),
    ("kg_delete_requirement", {"ids": REQ}),
    ("kg_delete_requirement", {"ids": [REQ, 1]}),
    ("kg_delete_requirement", {}),
    ("kg_delete_requirement", {"ids": [REQ], "extra": 1}),
    ("kg_confirm_requirement", {"id": REQ, "reason": "Read the code.", "links": None}),
    ("kg_confirm_requirement", {"id": REQ, "reason": "Read the code.", "links": [SEEDED_NODE]}),
    ("kg_confirm_requirement", {"id": REQ, "reason": "Read the code.", "links": SEEDED_NODE}),
    ("kg_confirm_requirement", {"id": REQ, "reason": "Read the code.", "links": [1]}),
    ("kg_confirm_requirement", {"id": 1, "reason": "Read the code."}),
    ("kg_confirm_requirement", {"id": REQ, "reason": 1}),
    ("kg_confirm_requirement", {"id": REQ}),
    ("kg_confirm_requirement", {"reason": "Read the code."}),
    ("kg_confirm_requirement", {"id": REQ, "reason": "Read the code.", "extra": 1}),
    ("kg_upsert_known_issue", {"known_issues": [{"id": ISSUE, "workaround": "Dedupe on read."}]}),
    ("kg_upsert_known_issue", {"known_issues": []}),
    ("kg_upsert_known_issue", {"known_issues": "x"}),
    ("kg_upsert_known_issue", {"known_issues": [1]}),
    ("kg_upsert_known_issue", {"known_issues": [{"symptom": "No id"}]}),
    ("kg_upsert_known_issue", {"known_issues": [{"id": 1}]}),
    ("kg_upsert_known_issue", {"known_issues": [{"id": ISSUE, "symptom": 5}]}),
    ("kg_upsert_known_issue", {"known_issues": [{"id": ISSUE, "symptomm": "x"}]}),
    ("kg_upsert_known_issue", {"known_issues": [{"id": ISSUE, "checked_reason": "x"}]}),
    ("kg_upsert_known_issue", {}),
    ("kg_upsert_known_issue", {"known_issues": [NEW_ISSUE], "extra": 1}),
    *[("kg_delete_known_issue", {"ids": [ISSUE], "dry_run": flag}) for flag in DELETE_FLAGS],
    ("kg_delete_known_issue", {"ids": ["NO-SUCH"]}),
    ("kg_delete_known_issue", {"ids": ISSUE}),
    ("kg_delete_known_issue", {"ids": [ISSUE, 1]}),
    ("kg_delete_known_issue", {}),
    ("kg_delete_known_issue", {"ids": [ISSUE], "extra": 1}),
    ("kg_confirm_known_issue", {"id": 1, "reason": "Reproduced."}),
    ("kg_confirm_known_issue", {"id": ISSUE, "reason": 1}),
    ("kg_confirm_known_issue", {"id": ISSUE}),
    ("kg_confirm_known_issue", {"reason": "Reproduced."}),
    ("kg_confirm_known_issue", {"id": ISSUE, "reason": "Reproduced.", "extra": 1}),
]


@pytest.mark.parametrize(("name", "args"), CASES, ids=[f"{n}-{json.dumps(a)}" for n, a in CASES])
def test_the_core_checks_arguments_as_fastmcp_does(graph: Path, name: str, args: dict[str, Any]) -> None:
    original = graph.read_bytes()
    expected = _reference(name, args)
    graph.write_bytes(original)
    assert _core(graph, name, args) == expected


# Parity also holds when both sides crash, so each valid call must be shown to succeed.
@pytest.mark.parametrize(("name", "args"), VALID_ROW_CALLS, ids=[name for name, _ in VALID_ROW_CALLS])
def test_a_valid_row_call_succeeds(graph: Path, name: str, args: dict[str, Any]) -> None:
    is_error, result = _core(graph, name, args)
    assert not is_error, result
    assert result is not None


def test_a_validation_error_names_the_tool_and_argument(graph: Path) -> None:
    result = core.Core(None).call_tool(resolve.Connection(cwd=graph.parent, explicit=graph),
                                       "kg_neighborhood", {"id": NODE, "depth": "two"})
    assert result["isError"] is True and "structuredContent" not in result
    text = result["content"][0]["text"]
    assert text.startswith("1 validation error for call[kg_neighborhood]\ndepth")
