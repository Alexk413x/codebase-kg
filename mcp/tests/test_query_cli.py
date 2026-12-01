from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from codebase_kg import query, requirement_tools, tools
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Requirement,
    RequirementLink,
)
from codebase_kg.store import CodeGraph
from codebase_kg.writer import build

RUNNER = Path(tools.__file__).resolve().parents[2] / "launch" / "kg_cli.py"


def _run(graph: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if k != "CODEBASE_KG_PATH"}
    return subprocess.run(
        [sys.executable, "-I", str(RUNNER), "query", "--graph", str(graph), *args], capture_output=True, env=env, check=False
    )


@pytest.fixture
def graph_file(built_fixtures: Path) -> Path:
    return built_fixtures / "android" / "code_graph.db"


def _build_graph(root: Path, version: int | None = None) -> Path:
    nodes = [
        Node(id=name, kind="module", description=f"Computes {name} values.", anchors=[Anchor(path=f"{name}.py")])
        for name in ("adder", "summer")
    ]
    for node in nodes:
        (root / node.anchors[0].path).write_text(f"# {node.id}\n", encoding="utf-8")
    rows = [
        Requirement(
            id=req_id,
            title=title,
            requirement=text,
            origin="stated",
            links=[RequirementLink(kind="implemented-by", node_id=n.id) for n in nodes],
        )
        for req_id, title, text in (
            ("RULE-1", "Totals stay exact", "The total equals the sum of the inputs."),
            ("RULE-2", "Totals stay exact always", "The total equals the sum of the inputs."),
            ("RULE-3", "Logs are kept", "The log keeps each entry."),
        )
    ]
    issues = [KnownIssue(id=f"KI-{n.id}", node_id=n.id, symptom="Sums drift.") for n in nodes]
    db = root / "knowledge" / "code_graph.db"
    with_rows = version is None
    build(
        db,
        Meta(codebase="test", generated="2026-01-01"),
        nodes,
        source_root=root,
        requirements=rows if with_rows else (),
        known_issues=issues if with_rows else (),
        version=version,
    )
    return db


@pytest.fixture
def v5_graph(tmp_path: Path) -> Path:
    return _build_graph(tmp_path)


def _expected(graph_file: Path, call: Callable[[CodeGraph], dict]) -> dict:
    g = CodeGraph(graph_file)
    try:
        return json.loads(json.dumps(call(g)))
    finally:
        g.close()


def _calls(graph_file: Path) -> list[tuple[str, dict]]:
    g = CodeGraph(graph_file)
    try:
        node = g.all_nodes()[0]
    finally:
        g.close()
    path = node.anchors[0].path if node.anchors else "src"
    return [
        ("kg_search", {"query": node.id}),
        ("kg_node", {"id": node.id}),
        ("kg_neighborhood", {"id": node.id, "depth": 2}),
        ("kg_find_by_kind", {"kind": node.kind}),
        ("kg_find_by_path", {"path": path}),
        ("kg_find_by_link", {"target": "x.db#y"}),
        ("kg_find_by_reference", {}),
        ("kg_parity_gaps", {}),
        ("kg_stats", {}),
        ("kg_validate", {"limit": 5}),
        ("kg_requirement", {"id": "RULE-1"}),
        ("kg_requirements_for", {"node_or_path": node.id}),
        ("kg_overlaps", {"threshold": 0.5}),
        ("kg_known_issues", {"node_or_path": path}),
    ]


@pytest.mark.parametrize("graph_fixture", ["graph_file", "v5_graph"])
def test_every_read_tool_prints_what_the_function_returns(request: pytest.FixtureRequest, graph_fixture: str) -> None:
    graph = request.getfixturevalue(graph_fixture)
    calls = _calls(graph)
    assert sorted({t for t, _ in calls}) == sorted(query.TOOLS)
    for tool, args in calls:
        p = _run(graph, tool, json.dumps(args))
        assert p.returncode == 0, (tool, p.stdout, p.stderr)
        expected = _expected(graph, lambda g, tool=tool, args=args: query.TOOLS[tool](g, args))
        assert json.loads(p.stdout.decode("utf-8")) == expected, tool


@pytest.mark.parametrize(
    ("tool", "args", "call", "filled"),
    [
        ("kg_requirement", {"id": "RULE-1"}, lambda g: requirement_tools.kg_requirement(g, "RULE-1"), "links"),
        ("kg_requirement", {"id": "NONE-1"}, lambda g: requirement_tools.kg_requirement(g, "NONE-1"), "error"),
        (
            "kg_requirements_for",
            {"node_or_path": "adder"},
            lambda g: requirement_tools.kg_requirements_for(g, "adder"),
            "requirements",
        ),
        (
            "kg_requirements_for",
            {"node_or_path": "summer.py"},
            lambda g: requirement_tools.kg_requirements_for(g, "summer.py"),
            "requirements",
        ),
        (
            "kg_overlaps",
            {"threshold": 0.0},
            lambda g: requirement_tools.kg_overlaps(g, 0.0),
            "requirement_pairs",
        ),
        ("kg_overlaps", {"threshold": 2}, lambda g: requirement_tools.kg_overlaps(g, 2), "error"),
        ("kg_known_issues", {}, lambda g: requirement_tools.kg_known_issues(g), "known_issues"),
        (
            "kg_known_issues",
            {"node_or_path": "adder"},
            lambda g: requirement_tools.kg_known_issues(g, "adder"),
            "known_issues",
        ),
        (
            "kg_known_issues",
            {"node_or_path": "summer.py"},
            lambda g: requirement_tools.kg_known_issues(g, "summer.py"),
            "known_issues",
        ),
    ],
)
def test_requirement_tools_forward_their_arguments(
    v5_graph: Path, tool: str, args: dict, call: Callable[[CodeGraph], dict], filled: str
) -> None:
    p = _run(v5_graph, tool, json.dumps(args))
    assert p.returncode == 0, (p.stdout, p.stderr)
    out = json.loads(p.stdout.decode("utf-8"))
    assert out[filled]
    assert out == _expected(v5_graph, call)


@pytest.mark.parametrize("args", [[], ["{}"]])
def test_overlaps_threshold_defaults_to_0_4(v5_graph: Path, args: list[str]) -> None:
    p = _run(v5_graph, "kg_overlaps", *args)
    assert p.returncode == 0, (p.stdout, p.stderr)
    out = json.loads(p.stdout)
    assert out["threshold"] == 0.4
    assert out == _expected(v5_graph, lambda g: requirement_tools.kg_overlaps(g, 0.4))
    pairs = _expected(v5_graph, lambda g: requirement_tools.kg_overlaps(g, 0.0))["requirement_pairs"]
    assert 0 < len(out["requirement_pairs"]) < len(pairs)


@pytest.mark.parametrize(
    ("tool", "args", "empty"),
    [
        ("kg_requirements_for", {"node_or_path": "adder"}, "requirements"),
        ("kg_overlaps", {}, "requirement_pairs"),
        ("kg_known_issues", {}, "known_issues"),
    ],
)
def test_requirement_tools_are_empty_on_a_v4_graph(tmp_path: Path, tool: str, args: dict, empty: str) -> None:
    p = _run(_build_graph(tmp_path, version=4), tool, json.dumps(args))
    assert p.returncode == 0, (p.stdout, p.stderr)
    assert json.loads(p.stdout)[empty] == []


@pytest.mark.parametrize(
    ("tool", "argument"), [("kg_requirement", "id"), ("kg_requirements_for", "node_or_path")]
)
def test_requirement_tools_name_a_missing_argument(v5_graph: Path, tool: str, argument: str) -> None:
    p = _run(v5_graph, tool, "{}")
    assert p.returncode == 1
    assert json.loads(p.stdout) == {"ok": False, "error": f"missing argument '{argument}'"}


def test_a_wrong_typed_argument_fails_with_json(v5_graph: Path) -> None:
    p = _run(v5_graph, "kg_overlaps", json.dumps({"threshold": "high"}))
    assert p.returncode == 1, (p.stdout, p.stderr)
    out = json.loads(p.stdout)
    assert out["ok"] is False and out["error"].startswith("kg_overlaps failed: TypeError: ")


def test_arguments_on_stdin(graph_file: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "CODEBASE_KG_PATH"}
    p = subprocess.run(
        [sys.executable, "-I", str(RUNNER), "query", "--graph", str(graph_file), "kg_stats", "-"],
        input=b"{}", capture_output=True, env=env, check=False
    )
    assert p.returncode == 0
    assert "nodes" in json.loads(p.stdout)


def test_no_arguments_does_not_wait_for_stdin(graph_file: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "CODEBASE_KG_PATH"}
    proc = subprocess.Popen(
        [sys.executable, "-I", str(RUNNER), "query", "--graph", str(graph_file), "kg_stats"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    try:
        assert proc.wait(timeout=60) == 0
        assert proc.stdout is not None
        assert "nodes" in json.loads(proc.stdout.read())
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.parametrize(
    ("args", "error"),
    [("not json", "arguments are not JSON"), ("[]", "must be a JSON object"), ("{}", "missing argument")],
)
def test_bad_arguments_fail_with_json(graph_file: Path, args: str, error: str) -> None:
    p = _run(graph_file, "kg_node", args)
    assert p.returncode == 1
    out = json.loads(p.stdout)
    assert out["ok"] is False and error in out["error"]


def test_missing_graph_fails_with_json(tmp_path: Path) -> None:
    p = _run(tmp_path / "none.db", "kg_stats")
    assert p.returncode == 1
    assert "no code graph" in json.loads(p.stdout)["error"]
