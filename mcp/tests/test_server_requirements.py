"""The requirement and known-issue tools through `core.Core.call_tool` (SCHEMA.md §14, §15).

`test_requirement_tools.py` and the `test_edit_*` files cover the functions beneath. These tests
cover the registrations in `server.py`, the catalog generated from them and the dispatch to the
functions.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import (
    core,
    edit_known_issues,
    edit_requirements,
    query,
    resolve,
    worker,
)
from codebase_kg.store import CodeGraph
from codebase_kg.writer import build

READ_TOOLS = ("kg_requirement", "kg_requirements_for", "kg_overlaps", "kg_known_issues")
WRITE_TOOLS = (
    "kg_upsert_requirement",
    "kg_delete_requirement",
    "kg_confirm_requirement",
    "kg_upsert_known_issue",
    "kg_delete_known_issue",
    "kg_confirm_known_issue",
)
NODE = "feed_ranker"
OTHER_NODE = "night_digest"
SOURCE = "domain/FeedRanker.kt"
HAS_FASTMCP = importlib.util.find_spec("fastmcp") is not None


def _requirement(req_id: str = "RULE-1", **changes: Any) -> dict[str, Any]:
    return {
        "id": req_id,
        "title": "The feed ranks fresh articles first",
        "requirement": "The feed ranking puts fresh articles ahead of stale articles.",
        "acceptance": "The ranking test passes.",
        "origin": "stated",
        "links": [{"kind": "implemented-by", "node": NODE}],
        **changes,
    }


def _issue(issue_id: str = "KI-1", **changes: Any) -> dict[str, Any]:
    return {
        "id": issue_id,
        "node": NODE,
        "symptom": "Two articles with one timestamp swap places.",
        "workaround": "Sort by id first.",
        **changes,
    }


@pytest.fixture
def served(built_fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The android fixture graph with its sources, copied, with the server pointed at it."""
    shutil.copytree(built_fixtures, tmp_path / "fixtures")
    path = tmp_path / "fixtures" / "android" / "code_graph.db"
    monkeypatch.setattr("sys.argv", ["codebase-kg"])
    monkeypatch.setenv("CODEBASE_KG_PATH", str(path))
    return path


@pytest.fixture
def v4(served: Path) -> Path:
    g = CodeGraph(served)
    try:
        meta, nodes = g.meta, g.all_nodes()
    finally:
        g.close()
    build(served, meta, nodes, source_root=served.parent / "src", version=4)
    assert _version(served) == 4
    return served


def _raw(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return core.Core(None).call_tool(resolve.from_process(sys.argv), name, arguments)


def call(name: str, **kwargs: Any) -> dict[str, Any]:
    """The structured result of a call that is not an error."""
    result = _raw(name, kwargs)
    assert result["isError"] is False, result["content"][0]["text"]
    return result["structuredContent"]


def refused(name: str, **kwargs: Any) -> str:
    """The error of a write the edit layer refused."""
    result = _raw(name, kwargs)
    assert result["isError"] is True, result["content"][0]["text"]
    body = result["structuredContent"]
    assert body["ok"] is False and body["written"] is False
    assert json.loads(result["content"][0]["text"]) == body
    return body["error"]


def rejected(name: str, **kwargs: Any) -> str:
    """The text of a call the argument check rejected."""
    result = _raw(name, kwargs)
    assert result["isError"] is True and "structuredContent" not in result
    return result["content"][0]["text"]


def cli(capsys: pytest.CaptureFixture[str], name: str) -> dict[str, Any]:
    assert query.main([name]) == 0
    return json.loads(capsys.readouterr().out)


def _version(path: Path) -> int:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0])


def _edit_source(graph: Path) -> None:
    source = graph.parent / "src" / SOURCE
    source.write_text(source.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")


def _link_states(req_id: str = "RULE-1") -> list[str]:
    return [link["state"] for link in call("kg_requirement", id=req_id)["links"]]


def _issue_states() -> list[str]:
    return [issue["state"] for issue in call("kg_known_issues")["known_issues"]]


# --- the published surface ---------------------------------------------------
@cache
def _registrations() -> dict[str, dict[str, Any]]:
    if not HAS_FASTMCP:
        return core.TOOLS
    from codebase_kg import server

    return {tool["name"]: tool for tool in server.catalog()["tools"]}


def _published(name: str) -> dict[str, Any]:
    tools = _registrations()
    assert name in tools, f"{name} is not registered"
    return tools[name]


@pytest.mark.parametrize("name", [*READ_TOOLS, *WRITE_TOOLS])
def test_the_committed_catalog_carries_the_registration(name: str) -> None:
    assert core.TOOLS.get(name) == _published(name)


@pytest.mark.parametrize("name", READ_TOOLS)
def test_a_read_tool_is_published_read_only(name: str) -> None:
    assert _published(name)["annotations"] == {"readOnlyHint": True, "openWorldHint": False}
    assert name not in worker.WRITE_TOOLS


@pytest.mark.parametrize("name", WRITE_TOOLS)
def test_a_write_tool_is_published_with_its_hints(name: str) -> None:
    expected = {
        "readOnlyHint": False,
        "openWorldHint": False,
        "destructiveHint": name.startswith("kg_delete_"),
    }
    if name.startswith("kg_upsert_"):
        expected["idempotentHint"] = True
    assert _published(name)["annotations"] == expected
    assert name in worker.WRITE_TOOLS


def test_the_new_tools_have_written_titles_and_described_parameters() -> None:
    for name in (*READ_TOOLS, *WRITE_TOOLS):
        tool = _published(name)
        assert tool["title"] and tool["title"] != name.replace("_", " ").title(), name
        assert "_meta" not in tool, name
        assert 0 < len(tool["description"]) <= 2048, name
        for param, schema in tool["inputSchema"]["properties"].items():
            assert schema.get("description"), f"{name}.{param}"


@pytest.mark.parametrize(
    ("name", "required", "defaults"),
    [
        ("kg_requirement", ["id"], {}),
        ("kg_requirements_for", ["node_or_path"], {}),
        ("kg_overlaps", [], {"threshold": 0.4}),
        ("kg_known_issues", [], {"node_or_path": None}),
        ("kg_upsert_requirement", ["requirements"], {}),
        ("kg_delete_requirement", ["ids"], {"dry_run": True}),
        ("kg_confirm_requirement", ["id", "reason"], {"links": None}),
        ("kg_upsert_known_issue", ["known_issues"], {}),
        ("kg_delete_known_issue", ["ids"], {"dry_run": True}),
        ("kg_confirm_known_issue", ["id", "reason"], {}),
    ],
)
def test_parameters_and_defaults_follow_the_schema_document(
    name: str, required: list[str], defaults: dict[str, Any]
) -> None:
    schema = _published(name)["inputSchema"]
    assert schema.get("required", []) == required
    assert set(schema["properties"]) == set(required) | set(defaults)
    assert {k: v["default"] for k, v in schema["properties"].items() if "default" in v} == defaults
    assert schema["additionalProperties"] is False


def _item(name: str, param: str) -> dict[str, Any]:
    return _published(name)["inputSchema"]["properties"][param]["items"]


def test_the_item_schemas_name_the_keys_the_edit_layer_accepts() -> None:
    requirement = _item("kg_upsert_requirement", "requirements")
    link = requirement["properties"]["links"]["items"]
    issue = _item("kg_upsert_known_issue", "known_issues")
    for schema, keys in [
        (requirement, edit_requirements.PATCH_KEYS),
        (link, edit_requirements.LINK_PATCH_KEYS),
        (issue, edit_known_issues.UPSERT_KEYS),
    ]:
        assert set(schema["properties"]) == set(keys)
        assert schema["additionalProperties"] is False
    assert requirement["required"] == ["id"] and issue["required"] == ["id"]


# --- each tool, success path -------------------------------------------------
def test_upsert_requirement_creates_the_row_and_returns_similar(served: Path) -> None:
    out = call("kg_upsert_requirement", requirements=[_requirement()])
    assert out["ok"] is True and out["written"] is True
    assert out["similar"] == {"RULE-1": []}
    assert any(c["table"] == "requirement" and c["action"] == "created" for c in out["changes"])


def test_requirement_returns_the_row_links_and_similar(served: Path) -> None:
    call(
        "kg_upsert_requirement",
        requirements=[_requirement(), _requirement("RULE-2", links=[])],
    )
    out = call("kg_requirement", id="RULE-1")
    assert out["requirement"]["id"] == "RULE-1" and out["requirement"]["state"] == "unconfirmed"
    (link,) = out["links"]
    assert link["node"] == NODE and link["description"]
    assert [hit["id"] for hit in out["similar"]] == ["RULE-2"]


def test_requirement_reports_an_unknown_id(served: Path) -> None:
    out = call("kg_requirement", id="RULE-404")
    assert out["found"] is False and "RULE-404" in out["error"]


@pytest.mark.parametrize("name", [NODE, SOURCE])
def test_requirements_for_takes_a_node_or_a_path(served: Path, name: str) -> None:
    call("kg_upsert_requirement", requirements=[_requirement()])
    out = call("kg_requirements_for", node_or_path=name)
    assert out["node_ids"] == [NODE]
    assert [(r["id"], r["kind"], r["state"]) for r in out["requirements"]] == [
        ("RULE-1", "implemented-by", "unconfirmed")
    ]


def test_overlaps_lists_similar_requirements_and_duplicate_implementations(served: Path) -> None:
    links = [{"kind": "implemented-by", "node": n} for n in (NODE, OTHER_NODE)]
    call(
        "kg_upsert_requirement",
        requirements=[_requirement(links=links), _requirement("RULE-2", links=[])],
    )
    out = call("kg_overlaps")
    assert out["threshold"] == 0.4
    assert [(p["a"], p["b"]) for p in out["requirement_pairs"]] == [("RULE-1", "RULE-2")]
    assert out["duplicate_implementations"] == [
        {"req_id": "RULE-1", "a": NODE, "b": OTHER_NODE}
    ]


def test_overlaps_forwards_the_threshold(served: Path) -> None:
    call(
        "kg_upsert_requirement",
        requirements=[
            _requirement(),
            _requirement("RULE-2", requirement="Fresh articles lead the feed.", links=[]),
        ],
    )
    assert call("kg_overlaps", threshold=1)["requirement_pairs"] == []
    assert call("kg_overlaps", threshold=0)["requirement_pairs"]
    assert "between 0 and 1" in call("kg_overlaps", threshold=2)["error"]
    assert "threshold" in rejected("kg_overlaps", threshold="high")


def test_known_issue_upsert_list_and_filter(served: Path) -> None:
    out = call(
        "kg_upsert_known_issue",
        known_issues=[_issue(), _issue("KI-2", node=OTHER_NODE, url="https://example.test/2")],
    )
    assert out["written"] is True
    every = call("kg_known_issues")["known_issues"]
    assert [(i["id"], i["node"], i["state"]) for i in every] == [
        ("KI-1", NODE, "unchecked"),
        ("KI-2", OTHER_NODE, "unchecked"),
    ]
    for name in (NODE, SOURCE):
        some = call("kg_known_issues", node_or_path=name)["known_issues"]
        assert [i["id"] for i in some] == ["KI-1"]


def test_an_explicit_null_clears_an_optional_column(served: Path) -> None:
    call("kg_upsert_known_issue", known_issues=[_issue()])
    call("kg_upsert_known_issue", known_issues=[{"id": "KI-1", "workaround": None}])
    (issue,) = call("kg_known_issues")["known_issues"]
    assert issue["workaround"] == "" and issue["symptom"] == _issue()["symptom"]


def test_delete_requirement_previews_by_default_then_deletes(served: Path) -> None:
    call("kg_upsert_requirement", requirements=[_requirement()])
    before = served.read_bytes()
    preview = call("kg_delete_requirement", ids=["RULE-1"])
    assert preview["dry_run"] is True and preview["written"] is False
    assert preview["would_delete"][0]["requirement"]["id"] == "RULE-1"
    assert served.read_bytes() == before
    applied = call("kg_delete_requirement", ids=["RULE-1"], dry_run=False)
    assert applied["dry_run"] is False and applied["written"] is True
    assert call("kg_requirement", id="RULE-1")["found"] is False


def test_delete_known_issue_previews_by_default_then_deletes(served: Path) -> None:
    call("kg_upsert_known_issue", known_issues=[_issue()])
    before = served.read_bytes()
    preview = call("kg_delete_known_issue", ids=["KI-1"])
    assert preview["dry_run"] is True and preview["written"] is False
    assert [row["id"] for row in preview["would_delete"]] == ["KI-1"]
    assert served.read_bytes() == before
    applied = call("kg_delete_known_issue", ids=["KI-1"], dry_run=False)
    assert applied["dry_run"] is False and applied["written"] is True
    assert call("kg_known_issues")["known_issues"] == []


def test_a_requirement_goes_suspect_when_its_source_changes(served: Path) -> None:
    call("kg_upsert_requirement", requirements=[_requirement()])
    assert _link_states() == ["unconfirmed"]
    first = call("kg_confirm_requirement", id="RULE-1", reason="Read the ranking code.")
    assert first["links"] == [
        {
            "kind": "implemented-by",
            "node": NODE,
            "state_before": "unconfirmed",
            "state_after": "confirmed",
        }
    ]
    assert _link_states() == ["confirmed"]
    _edit_source(served)
    assert _link_states() == ["suspect"]
    again = call("kg_confirm_requirement", id="RULE-1", reason="Read the changed code.")
    assert again["links"][0]["state_before"] == "suspect"
    (link,) = call("kg_requirement", id="RULE-1")["links"]
    assert link["state"] == "confirmed" and link["cleared_reason"] == "Read the changed code."


def test_confirm_requirement_changes_only_the_named_links(served: Path) -> None:
    links = [
        {"kind": "implemented-by", "node": NODE},
        {"kind": "tested-by", "node": "saved_article"},
    ]
    call("kg_upsert_requirement", requirements=[_requirement(links=links)])
    out = call("kg_confirm_requirement", id="RULE-1", reason="Read it.", links=[NODE])
    assert [link["node"] for link in out["links"]] == [NODE]
    states = {x["node"]: x["state"] for x in call("kg_requirement", id="RULE-1")["links"]}
    assert states == {NODE: "confirmed", "saved_article": "unconfirmed"}


def test_a_known_issue_asks_for_a_recheck_when_its_source_changes(served: Path) -> None:
    call("kg_upsert_known_issue", known_issues=[_issue()])
    out = call("kg_confirm_known_issue", id="KI-1", reason="Reproduced it.")
    assert (out["state_before"], out["state_after"]) == ("unchecked", "checked")
    assert _issue_states() == ["checked"]
    _edit_source(served)
    assert _issue_states() == ["recheck"]
    call("kg_confirm_known_issue", id="KI-1", reason="Reproduced it again.")
    assert _issue_states() == ["checked"]


# --- refusals ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "arguments", "hint"),
    [
        (
            "kg_upsert_requirement",
            {"requirements": [_requirement(titel="x")]},
            "unknown key 'titel', did you mean 'title'?",
        ),
        (
            "kg_upsert_requirement",
            {"requirements": [_requirement(links=[{"kind": "tested-by", "nod": NODE}])]},
            "unknown key 'nod', did you mean 'node'?",
        ),
        (
            "kg_upsert_known_issue",
            {"known_issues": [_issue(symptim="x")]},
            "unknown key 'symptim', did you mean 'symptom'?",
        ),
    ],
)
def test_an_unknown_item_key_is_refused_with_a_hint(
    served: Path, name: str, arguments: dict[str, Any], hint: str
) -> None:
    before = served.read_bytes()
    assert hint in refused(name, **arguments)
    assert served.read_bytes() == before


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        (
            "kg_upsert_requirement",
            {"requirements": [_requirement(why=5)]},
            "`why` must be a string",
        ),
        (
            "kg_upsert_requirement",
            {"requirements": [_requirement(fingerprint="a" * 64)]},
            "written only by kg_confirm_requirement",
        ),
        ("kg_upsert_requirement", {"requirements": []}, "nothing to do"),
        (
            "kg_upsert_known_issue",
            {"known_issues": [_issue(checked_reason="x")]},
            "only kg_confirm_known_issue writes",
        ),
        ("kg_upsert_known_issue", {"known_issues": [_issue(node="nope")]}, "'nope'"),
        ("kg_delete_requirement", {"ids": ["RULE-404"]}, "RULE-404"),
        ("kg_delete_known_issue", {"ids": ["KI-404"]}, "KI-404"),
        ("kg_confirm_requirement", {"id": "RULE-404", "reason": "r"}, "RULE-404"),
        ("kg_confirm_requirement", {"id": "RULE-404", "reason": " "}, "a reason is required"),
        ("kg_confirm_known_issue", {"id": "KI-404", "reason": "r"}, "KI-404"),
        ("kg_confirm_known_issue", {"id": "KI-404", "reason": ""}, "a reason is required"),
    ],
)
def test_a_refused_write_is_an_error_result(
    served: Path, name: str, arguments: dict[str, Any], message: str
) -> None:
    before = served.read_bytes()
    assert message in refused(name, **arguments)
    assert served.read_bytes() == before


@pytest.mark.parametrize(
    ("name", "arguments", "where"),
    [
        ("kg_upsert_requirement", {"requirements": [{"title": "x"}]}, "requirements.0.id"),
        ("kg_upsert_known_issue", {"known_issues": [{"node": NODE}]}, "known_issues.0.id"),
        ("kg_upsert_known_issue", {"known_issues": "KI-1"}, "known_issues"),
        ("kg_confirm_requirement", {"id": "RULE-1"}, "reason"),
        ("kg_confirm_requirement", {"id": "R", "reason": "r", "links": NODE}, "links"),
        ("kg_confirm_known_issue", {"id": "KI-1", "reason": "r", "links": []}, "links"),
        ("kg_delete_requirement", {"ids": ["R"], "dry_run": "maybe"}, "dry_run"),
        ("kg_requirement", {}, "id"),
        ("kg_requirements_for", {"node_or_path": 3}, "node_or_path"),
    ],
)
def test_a_malformed_argument_is_rejected_by_name(
    served: Path, name: str, arguments: dict[str, Any], where: str
) -> None:
    text = rejected(name, **arguments)
    assert text.startswith(f"1 validation error for call[{name}]\n{where}")


def test_delete_node_refuses_a_node_with_requirement_links_and_known_issues(served: Path) -> None:
    call("kg_upsert_requirement", requirements=[_requirement()])
    call("kg_upsert_known_issue", known_issues=[_issue()])
    preview = call("kg_delete_node", ids=[NODE])
    assert preview["would_delete"]["requirement_links"] == [
        {"requirement_id": "RULE-1", "node": NODE, "kind": "implemented-by"}
    ]
    assert preview["would_delete"]["known_issues"] == [{"id": "KI-1", "node": NODE}]
    before = served.read_bytes()
    error = refused("kg_delete_node", ids=[NODE], dry_run=False, cascade_inbound=True)
    assert "requirement link(s)" in error and "known issue(s)" in error
    assert served.read_bytes() == before


# --- the new fields on the older read tools ----------------------------------
@pytest.fixture
def attached(served: Path) -> Path:
    call("kg_upsert_requirement", requirements=[_requirement()])
    call("kg_upsert_known_issue", known_issues=[_issue()])
    return served


def test_node_carries_requirements_and_known_issues(attached: Path) -> None:
    out = call("kg_node", id=NODE)
    assert [r["id"] for r in out["requirements"]] == ["RULE-1"]
    assert [i["id"] for i in out["known_issues"]] == ["KI-1"]


def test_search_carries_requirements(attached: Path) -> None:
    out = call("kg_search", query="feed ranking")
    assert [r["id"] for r in out["requirements"]] == ["RULE-1"]


def test_find_by_path_carries_requirements_and_known_issues(attached: Path) -> None:
    out = call("kg_find_by_path", path=SOURCE)
    assert [(r["id"], r["node"]) for r in out["requirements"]] == [("RULE-1", NODE)]
    assert [i["id"] for i in out["nodes"][0]["known_issues"]] == ["KI-1"]


def test_stats_carries_requirement_counts(
    attached: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = cli(capsys, "kg_stats")["requirements"]
    assert out["total"] == 1 and out["by_link_state"]["unconfirmed"] == 1
    assert out["known_issues"]["total"] == 1


def test_validate_carries_requirement_issues(
    attached: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = cli(capsys, "kg_validate")
    assert [i["req_id"] for i in out["requirement_issues"]] == ["RULE-1"]
    assert out["issue_counts"]["requirement_issues"] == 1


# --- older graphs ------------------------------------------------------------
def test_reads_of_a_v4_graph_are_empty_and_do_not_upgrade_it(
    v4: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = v4.read_bytes()

    node = call("kg_node", id=NODE)
    assert node["found"] is True
    assert node["requirements"] == [] and node["known_issues"] == []
    search = call("kg_search", query="feed")
    assert search["results"] and search["requirements"] == []
    by_path = call("kg_find_by_path", path=SOURCE)
    assert by_path["requirements"] == [] and by_path["nodes"][0]["known_issues"] == []
    assert call("kg_requirement", id="RULE-1")["found"] is False
    assert call("kg_requirements_for", node_or_path=NODE)["requirements"] == []
    overlaps = call("kg_overlaps")
    assert overlaps["requirement_pairs"] == [] and overlaps["duplicate_implementations"] == []
    assert call("kg_known_issues") == {"known_issues": []}
    assert cli(capsys, "kg_stats")["requirements"]["total"] == 0
    assert cli(capsys, "kg_validate")["requirement_issues"] == []

    assert _version(v4) == 4
    assert v4.read_bytes() == before


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("kg_delete_requirement", {"ids": ["RULE-1"]}),
        ("kg_delete_known_issue", {"ids": ["KI-1"]}),
        ("kg_confirm_requirement", {"id": "RULE-1", "reason": "r"}),
        ("kg_confirm_known_issue", {"id": "KI-1", "reason": "r"}),
    ],
)
def test_a_refused_write_leaves_a_v4_graph_at_v4(
    v4: Path, name: str, arguments: dict[str, Any]
) -> None:
    before = v4.read_bytes()
    refused(name, **arguments)
    assert v4.read_bytes() == before


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("kg_upsert_requirement", {"requirements": [_requirement()]}),
        ("kg_upsert_known_issue", {"known_issues": [_issue()]}),
    ],
)
def test_the_first_row_written_moves_a_v4_graph_to_v5(
    v4: Path, name: str, arguments: dict[str, Any]
) -> None:
    assert call(name, **arguments)["written"] is True
    assert _version(v4) == 5


# --- no graph ----------------------------------------------------------------
@pytest.fixture
def no_graph(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("CODEBASE_KG_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["codebase-kg"])
    return tmp_path


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("kg_requirement", {"id": "x"}),
        ("kg_requirements_for", {"node_or_path": "x"}),
        ("kg_overlaps", {}),
        ("kg_known_issues", {}),
    ],
)
def test_a_read_without_a_graph_says_how_to_make_one(
    no_graph: Path, name: str, arguments: dict[str, Any]
) -> None:
    text = rejected(name, **arguments)
    assert text.startswith(f"Error calling tool {name!r}") and "/codebase-kg:build" in text


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("kg_upsert_requirement", {"requirements": [_requirement()]}),
        ("kg_delete_requirement", {"ids": ["x"]}),
        ("kg_confirm_requirement", {"id": "x", "reason": "r"}),
        ("kg_upsert_known_issue", {"known_issues": [_issue()]}),
        ("kg_delete_known_issue", {"ids": ["x"]}),
        ("kg_confirm_known_issue", {"id": "x", "reason": "r"}),
    ],
)
def test_a_write_without_a_graph_is_a_refusal(
    no_graph: Path, name: str, arguments: dict[str, Any]
) -> None:
    assert "/codebase-kg:build" in refused(name, **arguments)
    assert list(no_graph.iterdir()) == []


# --- the registrations' own bodies -------------------------------------------
_PARITY_CASES: list[tuple[str, dict[str, Any]]] = [
    ("kg_requirement", {"id": "RULE-1"}),
    ("kg_requirements_for", {"node_or_path": SOURCE}),
    ("kg_overlaps", {}),
    ("kg_overlaps", {"threshold": 0}),
    ("kg_known_issues", {}),
    ("kg_known_issues", {"node_or_path": OTHER_NODE}),
    ("kg_upsert_requirement", {"requirements": [_requirement("RULE-2")]}),
    ("kg_upsert_requirement", {"requirements": [_requirement(titel="x")]}),
    ("kg_delete_requirement", {"ids": ["RULE-1"]}),
    ("kg_delete_requirement", {"ids": ["RULE-1"], "dry_run": False}),
    ("kg_confirm_requirement", {"id": "RULE-1", "reason": "r"}),
    ("kg_confirm_requirement", {"id": "RULE-1", "reason": "r", "links": ["nope"]}),
    ("kg_upsert_known_issue", {"known_issues": [_issue("KI-2")]}),
    ("kg_upsert_known_issue", {"known_issues": [_issue(symptim="x")]}),
    ("kg_delete_known_issue", {"ids": ["KI-1"]}),
    ("kg_delete_known_issue", {"ids": ["KI-1"], "dry_run": False}),
    ("kg_confirm_known_issue", {"id": "KI-1", "reason": "r"}),
    ("kg_confirm_known_issue", {"id": "KI-404", "reason": "r"}),
]


# Defined only with fastmcp: as in conftest.py, a test that cannot run is left out, not skipped.
if HAS_FASTMCP:

    @pytest.mark.parametrize(
        ("name", "arguments"),
        _PARITY_CASES,
        ids=[f"{name}-{i}" for i, (name, _) in enumerate(_PARITY_CASES)],
    )
    def test_the_fastmcp_registration_answers_as_the_core_does(
        attached: Path, monkeypatch: pytest.MonkeyPatch, name: str, arguments: dict[str, Any]
    ) -> None:
        from codebase_kg import server
        from fastmcp import Client

        monkeypatch.setattr(server, "_graph_path", None)

        async def through_fastmcp() -> Any:
            async with Client(server.mcp) as client:
                return await client.call_tool(name, arguments, raise_on_error=False)

        original = attached.read_bytes()
        expected = asyncio.run(through_fastmcp())
        expected_bytes = attached.read_bytes()
        attached.write_bytes(original)
        result = _raw(name, arguments)

        assert result["isError"] == expected.is_error
        assert result["structuredContent"] == json.loads(json.dumps(expected.structured_content))
        assert attached.read_bytes() == expected_bytes
