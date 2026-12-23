"""Requirement and known-issue fields on the read tools (SCHEMA.md §14.7, §15)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import coverage, requirement_peers, requirement_tools, staleness, tools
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

RULE_TEXT = "The total equals the sum of the inputs."
ACCEPTANCE = "The total test passes."
OTHER_FINGERPRINT = "a" * 64
PEER_ENTRY = "../../there/knowledge/code_graph.db"
GONE_ENTRY = "../../gone/knowledge/code_graph.db"
HERE_TARGET = "../../here/knowledge/code_graph.db#adder"
MISSING_TARGET = f"{PEER_ENTRY}#no_such_node"
NODE_FILES = {"adder": "adder.py", "orphan": "orphan.py", "report": "report.py"}
DESCRIPTIONS = {
    "adder": "Adds the inputs of a sum.",
    "orphan": "Formats a number for display.",
    "report": "Prints the total of a sum.",
}
STATE_COUNTS = ("confirmed", "suspect", "unconfirmed", "unverifiable", "broken")
OLD_STATS_KEYS = (
    "codebase", "root", "language", "counterpart", "generated", "nodes", "edges", "anchors",
    "files_anchored", "kinds", "sections", "parity", "isolated_nodes", "staleness",
)
OLD_VALIDATE_KEYS = (
    "ok", "advisory", "external_link_issues", "reference_issues", "source_checked",
    "source_base", "anchors_checked", "anchor_issues", "changed_since_built", "staleness",
    "coverage", "counterpart_issues", "description_issues", "guaranteed_by_schema",
)


def _node(node_id: str, edges: tuple[str, ...] = ()) -> Node:
    return Node(
        id=node_id,
        kind="module",
        description=DESCRIPTIONS[node_id],
        anchors=[Anchor(NODE_FILES[node_id])],
        edges=list(edges),
    )


def _nodes() -> list[Node]:
    return [_node("adder"), _node("orphan"), _node("report", ("adder",))]


def _link(
    node_id: str | None = None,
    *,
    target: str | None = None,
    kind: str = "implemented-by",
    fingerprint: str | None = None,
) -> RequirementLink:
    return RequirementLink(
        kind=kind,
        node_id=node_id,
        target=target,
        fingerprint=fingerprint,
        cleared_reason="read the code" if fingerprint else "",
    )


def _requirement(req_id: str, title: str, *rows: RequirementLink) -> Requirement:
    return Requirement(
        id=req_id,
        title=title,
        requirement=RULE_TEXT,
        acceptance=ACCEPTANCE,
        origin="stated",
        links=list(rows),
    )


def _write_sources(source_root: Path) -> None:
    source_root.mkdir(parents=True, exist_ok=True)
    for name in NODE_FILES.values():
        (source_root / name).write_text(f"# {name}\n", encoding="utf-8")


def _digests(source_root: Path, path: str) -> dict[str, str]:
    found = staleness.anchored_digests(source_root, [path])
    assert found is not None
    return found


def _peer_graph(base: Path, targets: tuple[str, ...] = (HERE_TARGET,)) -> None:
    source_root = base / "there" / "src"
    _write_sources(source_root)
    build(
        base / "there" / "knowledge" / "code_graph.db",
        Meta(codebase="screens", root="src", generated="2026-01-01"),
        [_node("adder")],
        source_root=source_root,
        requirements=[
            _requirement(
                "PEER-1", "Screens show totals", *(_link(target=target) for target in targets)
            )
        ],
    )


def _calc_graph(
    base: Path,
    nodes: list[Node],
    *,
    adder_path: str = "adder.py",
    peers: tuple[str, ...] = (PEER_ENTRY, GONE_ENTRY),
    more_rules: tuple[Requirement, ...] = (),
    more_issues: tuple[KnownIssue, ...] = (),
) -> Path:
    """Build the `calc` graph over sources already written, with its rows on `adder`."""
    source_root = base / "here" / "src"
    adder = _digests(source_root, adder_path)
    confirmed = staleness.fingerprint(RULE_TEXT, ACCEPTANCE, adder)
    rules = [
        _requirement(
            "RULE-1",
            "Totals stay exact",
            _link("adder", fingerprint=confirmed),
            _link("report", kind="tested-by"),
        ),
        _requirement(
            "RULE-2",
            "Rounding is stable",
            _link("adder", fingerprint=OTHER_FINGERPRINT),
            _link(target=f"{GONE_ENTRY}#adder", kind="tested-by", fingerprint=OTHER_FINGERPRINT),
        ),
        *more_rules,
    ]
    issues = [
        KnownIssue(
            id="KI-1",
            node_id="adder",
            symptom="Large inputs lose precision.",
            fingerprint=staleness.known_issue_fingerprint(adder),
            checked_reason="read the code",
        ),
        KnownIssue(
            id="KI-2",
            node_id="adder",
            symptom="An empty input raises an error.",
            workaround="Pass a zero.",
            url="https://example.test/2",
            fingerprint=OTHER_FINGERPRINT,
            checked_reason="read the code",
        ),
        *more_issues,
    ]
    path = base / "here" / "knowledge" / "code_graph.db"
    build(
        path,
        Meta(
            codebase="calc",
            root="src",
            generated="2026-01-01",
            extra={"peers": "\n".join(peers)},
        ),
        nodes,
        source_root=source_root,
        requirements=rules,
        known_issues=issues,
    )
    return path


def _v5_graph(base: Path, *, broken: bool = False) -> Path:
    _write_sources(base / "here" / "src")
    _peer_graph(base)
    missing = _requirement("RULE-3", "Screens exist", _link(target=MISSING_TARGET))
    return _calc_graph(base, _nodes(), more_rules=(missing,) if broken else ())


@contextmanager
def _opened(path: Path) -> Iterator[CodeGraph]:
    graph = CodeGraph(path)
    try:
        yield graph
    finally:
        graph.close()


@pytest.fixture
def graph(tmp_path: Path) -> Iterator[CodeGraph]:
    with _opened(_v5_graph(tmp_path)) as opened:
        yield opened


@pytest.fixture
def broken_graph(tmp_path: Path) -> Iterator[CodeGraph]:
    with _opened(_v5_graph(tmp_path, broken=True)) as opened:
        yield opened


@pytest.fixture(params=[3, 4])
def old_graph(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[CodeGraph]:
    source_root = tmp_path / "old" / "src"
    _write_sources(source_root)
    path = tmp_path / "old" / "knowledge" / "code_graph.db"
    build(
        path,
        Meta(codebase="calc", root="src", generated="2026-01-01"),
        _nodes(),
        source_root=source_root,
        version=request.param,
    )
    with _opened(path) as opened:
        yield opened


def test_node_lists_local_and_peer_requirements(graph: CodeGraph) -> None:
    out = tools.kg_node(graph, "adder")

    rows = {(r["id"], r["kind"], r["state"]) for r in out["requirements"]}
    assert {
        ("RULE-1", "implemented-by", "confirmed"),
        ("RULE-2", "implemented-by", "suspect"),
        ("PEER-1", "implemented-by", "unconfirmed"),
    } == rows
    graphs = {r["id"]: r["graph"] for r in out["requirements"]}
    assert graphs["RULE-1"] == "."
    assert "there" in graphs["PEER-1"]


def test_node_lists_known_issues_with_their_state(graph: CodeGraph) -> None:
    out = tools.kg_node(graph, "adder")

    assert {i["id"]: i["state"] for i in out["known_issues"]} == {
        "KI-1": "checked",
        "KI-2": "recheck",
    }


def test_node_warns_about_an_absent_peer(graph: CodeGraph) -> None:
    warnings = tools.kg_node(graph, "adder")["warnings"]

    assert len(warnings) == 1 and "gone" in warnings[0]


def test_node_with_nothing_attached_has_empty_lists(graph: CodeGraph) -> None:
    out = tools.kg_node(graph, "orphan")

    assert out["requirements"] == [] and out["known_issues"] == []


def test_unknown_node_keeps_its_shape(graph: CodeGraph) -> None:
    out = tools.kg_node(graph, "adderr")

    assert set(out) == {"found", "id", "did_you_mean"}


def test_search_lists_matching_requirements_beside_nodes(graph: CodeGraph) -> None:
    out = tools.kg_search(graph, "total")

    assert {r["id"] for r in out["requirements"]} == {"RULE-1", "RULE-2"}
    assert all({"id", "title", "status", "score"} <= r.keys() for r in out["requirements"])


def test_search_lists_requirements_when_no_node_matches(graph: CodeGraph) -> None:
    out = tools.kg_search(graph, "rounding")

    assert out["results"] == [] and out["count"] == 0
    assert [r["id"] for r in out["requirements"]] == ["RULE-2"]


def test_search_limit_applies_to_requirements(graph: CodeGraph) -> None:
    assert len(tools.kg_search(graph, "total", limit=1)["requirements"]) == 1


def test_search_kind_filter_leaves_requirements_alone(graph: CodeGraph) -> None:
    out = tools.kg_search(graph, "total", kind="nope")

    assert out["results"] == [] and len(out["requirements"]) == 2


def test_search_with_no_tokens_has_an_empty_list(graph: CodeGraph) -> None:
    assert tools.kg_search(graph, "  ")["requirements"] == []


def test_find_by_path_adds_known_issues_and_requirements(graph: CodeGraph) -> None:
    out = tools.kg_find_by_path(graph, "adder.py")

    assert [i["id"] for i in out["nodes"][0]["known_issues"]] == ["KI-1", "KI-2"]
    assert {(r["node"], r["id"]) for r in out["requirements"]} == {
        ("adder", "RULE-1"),
        ("adder", "RULE-2"),
        ("adder", "PEER-1"),
    }
    assert len(out["warnings"]) == 1


def test_find_by_path_miss_has_empty_requirements_and_no_warnings(graph: CodeGraph) -> None:
    out = tools.kg_find_by_path(graph, "nowhere.py")

    assert out["nodes"] == [] and out["requirements"] == []
    assert "warnings" not in out


def _shared_file_graph(base: Path, node_ids: tuple[str, ...], path: str) -> Path:
    source_root = base / "src"
    source_root.mkdir()
    for name in {path, "other.py"}:
        (source_root / name).write_text(f"# {name}\n", encoding="utf-8")
    owners = [
        Node(id=n, kind="module", description="Holds one value.", anchors=[Anchor(path, n)])
        for n in node_ids
    ]
    namesake = Node(
        id=path, kind="module", description="Holds one value.", anchors=[Anchor("other.py")]
    )
    graph_path = base / "knowledge" / "code_graph.db"
    build(
        graph_path,
        Meta(codebase="calc", root="src", generated="2026-01-01"),
        [*owners, namesake],
        source_root=source_root,
        requirements=[
            _requirement(f"RULE-{n}", f"Rule of {n}", _link(n)) for n in (*node_ids, path)
        ],
        known_issues=[
            KnownIssue(id=f"KI-{n}", node_id=n, symptom="Large inputs lose precision.")
            for n in (*node_ids, path)
        ],
    )
    return graph_path


def test_find_by_path_rows_match_the_per_node_helpers(graph: CodeGraph) -> None:
    out = tools.kg_find_by_path(graph, "adder.py")
    fields, warnings = requirement_tools.node_fields(graph, ["adder"])
    rows = fields["adder"]["requirements"]

    assert out["requirements"] == [{**row, "node": "adder"} for row in rows]
    assert [list(row) for row in out["requirements"]] == [[*row, "node"] for row in rows]
    assert out["nodes"][0]["known_issues"] == fields["adder"]["known_issues"]
    assert out["warnings"] == warnings


@pytest.mark.parametrize(("offset", "node_id"), [(0, "first"), (1, "second")])
def test_find_by_path_keeps_only_the_rows_of_the_page(
    tmp_path: Path, offset: int, node_id: str
) -> None:
    with _opened(_shared_file_graph(tmp_path, ("first", "second"), "shared.py")) as graph:
        out = tools.kg_find_by_path(graph, "shared.py", limit=1, offset=offset)

    assert [(r["node"], r["id"]) for r in out["requirements"]] == [(node_id, f"RULE-{node_id}")]
    assert [i["id"] for i in out["nodes"][0]["known_issues"]] == [f"KI-{node_id}"]


@pytest.mark.parametrize("spelling", ["shared.py", "./shared.py", " shared.py "])
def test_find_by_path_reads_a_node_id_lookalike_as_a_path(tmp_path: Path, spelling: str) -> None:
    with _opened(_shared_file_graph(tmp_path, ("owner",), "shared.py")) as graph:
        assert graph.node("shared.py") is not None
        out = tools.kg_find_by_path(graph, spelling)

    assert out["path"] == spelling
    assert [n["id"] for n in out["nodes"]] == ["owner"]
    assert [r["id"] for r in out["requirements"]] == ["RULE-owner"]
    assert [i["id"] for i in out["nodes"][0]["known_issues"]] == ["KI-owner"]


def test_stats_counts_requirements_and_known_issues(graph: CodeGraph) -> None:
    found = tools.kg_stats(graph)["requirements"]

    assert found["total"] == 2
    assert found["nodes_serving"] == 2
    assert found["changed_nodes_serving_none"] == 0
    assert {s: found["by_link_state"][s] for s in STATE_COUNTS} == {
        "confirmed": 1,
        "suspect": 1,
        "unconfirmed": 1,
        "unverifiable": 1,
        "broken": 0,
    }
    assert found["known_issues"]["by_state"]["recheck"] == 1


def test_stats_counts_changed_nodes_that_serve_nothing(graph: CodeGraph) -> None:
    source_root = graph.path.parent.parent / "src"
    for name in ("adder.py", "orphan.py"):
        (source_root / name).write_text("EDITED = True\n", encoding="utf-8")

    out = tools.kg_stats(graph)

    assert out["staleness"]["stale_nodes"] == 2
    assert out["requirements"]["changed_nodes_serving_none"] == 1


def test_validate_advice_states_leave_ok_true(graph: CodeGraph) -> None:
    report = tools.kg_validate(graph)

    assert {i["state"] for i in report["requirement_issues"]} == {
        "suspect",
        "unconfirmed",
        "unverifiable",
    }
    assert report["ok"] is True


def test_validate_known_issue_recheck_leaves_ok_true(graph: CodeGraph) -> None:
    states = {i["state"] for i in tools.kg_node(graph, "adder")["known_issues"]}

    assert "recheck" in states
    assert tools.kg_validate(graph)["ok"] is True


def test_validate_a_broken_link_turns_ok_false(broken_graph: CodeGraph) -> None:
    report = tools.kg_validate(broken_graph)

    broken = [i for i in report["requirement_issues"] if i["severity"] == "error"]
    assert [(i["req_id"], i["state"]) for i in broken] == [("RULE-3", "broken")]
    assert report["ok"] is False


def test_validate_issues_are_capped_for_the_tool(graph: CodeGraph) -> None:
    report = tools.kg_validate(graph)
    total = len(report["requirement_issues"])

    capped = tools.cap_issues(report, 1)

    assert len(capped["requirement_issues"]) == 1
    assert capped["issue_counts"]["requirement_issues"] == total > 1
    assert capped["truncated"] is True
    assert "requirement_issues" in capped["hint"]
    assert len(report["requirement_issues"]) == total


def test_validate_cap_keeps_the_issue_that_turns_ok_false(broken_graph: CodeGraph) -> None:
    report = tools.kg_validate(broken_graph)
    assert report["requirement_issues"][0]["severity"] == "warning"

    capped = tools.cap_issues(report, 2)

    assert [i["req_id"] for i in capped["requirement_issues"]] == ["RULE-3", "RULE-1"]
    assert report["requirement_issues"][-1]["req_id"] == "RULE-3"


def test_validate_under_the_cap_is_not_truncated(graph: CodeGraph) -> None:
    capped = tools.cap_issues(tools.kg_validate(graph))

    assert capped["truncated"] is False and "hint" not in capped


def test_unreachable_sources_do_not_break_the_read_tools(tmp_path: Path) -> None:
    path = _v5_graph(tmp_path)
    for name in NODE_FILES.values():
        (tmp_path / "here" / "src" / name).unlink()

    with _opened(path) as graph:
        node = tools.kg_node(graph, "adder")
        stats = tools.kg_stats(graph)
        report = tools.kg_validate(graph)

    assert {i["state"] for i in node["known_issues"]} == {"unverifiable"}
    assert stats["staleness"]["checked"] is False
    assert stats["requirements"]["changed_nodes_serving_none"] == 0
    assert not any(i["severity"] == "error" for i in report["requirement_issues"])


class Calls:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.seen: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self._monkeypatch = monkeypatch

    def replace(self, name: str, answer: Callable[..., Any]) -> None:
        def double(graph: CodeGraph, *args: Any, **kwargs: Any) -> Any:
            self.seen.append((name, args, kwargs))
            return answer(*args)

        self._monkeypatch.setattr(requirement_tools, name, double)


def _nothing_attached(node_ids: list[str]) -> tuple[dict[str, Any], list[str]]:
    return {i: {"requirements": [], "known_issues": []} for i in node_ids}, []


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    doubles = Calls(monkeypatch)
    doubles.replace("node_fields", _nothing_attached)
    doubles.replace("search_requirements", lambda *_: [])
    doubles.replace("requirement_stats", lambda *_: {"total": 0})
    doubles.replace("requirement_issues", lambda *_: [])
    doubles.replace(
        "kg_requirements_for",
        lambda *_: {"node_ids": [], "requirements": [], "warnings": []},
    )
    doubles.replace("kg_known_issues", lambda *_: {"known_issues": []})
    return doubles


def _call_every_tool(graph: CodeGraph, repo_root: str | None = None) -> None:
    tools.kg_node(graph, "adder", repo_root=repo_root)
    tools.kg_find_by_path(graph, "adder.py", repo_root=repo_root)
    tools.kg_stats(graph, repo_root)
    tools.kg_validate(graph, None, repo_root)


def _expected_calls(base: Path | None) -> list[tuple[str, tuple[Any, ...], dict[str, Any]]]:
    digests = {} if base is None else staleness.digest_tree(NODE_FILES.values(), base)
    return [
        ("node_fields", (["adder"],), {"source_base": base}),
        ("node_fields", (["adder"],), {"source_base": base}),
        (
            "requirement_stats",
            (),
            {"changed_node_ids": set(), "source_base": base, "digests": digests},
        ),
        ("requirement_issues", (), {"source_base": base, "digests": digests}),
    ]


def test_helpers_receive_the_source_base_with_meta_root(graph: CodeGraph, calls: Calls) -> None:
    _call_every_tool(graph)

    assert calls.seen == _expected_calls(graph.path.parent.parent / "src")


def test_an_explicit_repo_root_reaches_the_helpers(
    graph: CodeGraph, calls: Calls, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "checkout"
    _write_sources(elsewhere / "src")

    _call_every_tool(graph, str(elsewhere))

    assert calls.seen == _expected_calls(elsewhere / "src")


def test_helpers_receive_none_when_there_is_no_source_tree(
    graph: CodeGraph, calls: Calls
) -> None:
    for name in NODE_FILES.values():
        (graph.path.parent.parent / "src" / name).unlink()

    _call_every_tool(graph)

    assert calls.seen == _expected_calls(None)


def test_search_passes_its_limit_to_the_helper(graph: CodeGraph, calls: Calls) -> None:
    tools.kg_search(graph, "total", limit=3)

    assert calls.seen == [("search_requirements", ("total", 3), {})]


def test_stats_reuses_one_staleness_pass(
    graph: CodeGraph, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    (graph.path.parent.parent / "src" / "orphan.py").write_text("EDITED = True\n", encoding="utf-8")
    passes: list[int] = []
    real = staleness.digest_tree

    def counted(*args: Any) -> dict[str, str]:
        passes.append(1)
        return real(*args)

    monkeypatch.setattr(staleness, "digest_tree", counted)

    tools.kg_stats(graph)

    assert len(passes) == 1
    assert calls.seen[0][2]["changed_node_ids"] == {"orphan"}


def test_stats_passes_every_changed_node_not_the_report_sample(
    tmp_path: Path, calls: Calls
) -> None:
    source_root = tmp_path / "src"
    source_root.mkdir()
    names = [f"n{i:02}" for i in range(staleness.SAMPLE + 5)]
    for name in names:
        (source_root / f"{name}.py").write_text("before\n", encoding="utf-8")
    path = tmp_path / "knowledge" / "code_graph.db"
    build(
        path,
        Meta(codebase="calc", root="src", generated="2026-01-01"),
        [
            Node(id=n, kind="module", description="Holds one value.", anchors=[Anchor(f"{n}.py")])
            for n in names
        ],
        source_root=source_root,
    )
    for name in names:
        (source_root / f"{name}.py").write_text("after\n", encoding="utf-8")

    with _opened(path) as graph:
        tools.kg_stats(graph)

    assert calls.seen[0][2]["changed_node_ids"] == set(names)


def test_node_merges_peer_warnings_into_existing_ones(
    graph: CodeGraph, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Node.to_dict
    monkeypatch.setattr(Node, "to_dict", lambda self: {**real(self), "warnings": ["first"]})
    calls.replace(
        "node_fields",
        lambda ids: ({i: {"requirements": [], "known_issues": []} for i in ids}, ["second"]),
    )

    assert tools.kg_node(graph, "adder")["warnings"] == ["first", "second"]


def test_node_has_no_warnings_key_without_peer_warnings(graph: CodeGraph, calls: Calls) -> None:
    assert "warnings" not in tools.kg_node(graph, "adder")


@pytest.mark.parametrize("node_count", [1, 2, 7])
def test_find_by_path_makes_one_bulk_call_per_page(
    tmp_path: Path, calls: Calls, node_count: int
) -> None:
    node_ids = tuple(f"n{i}" for i in range(node_count))

    with _opened(_shared_file_graph(tmp_path, node_ids, "shared.py")) as graph:
        out = tools.kg_find_by_path(graph, "shared.py")

    assert out["count"] == node_count
    assert [(name, args) for name, args, _ in calls.seen] == [("node_fields", (list(node_ids),))]


def test_find_by_path_asks_only_for_the_nodes_of_the_page(tmp_path: Path, calls: Calls) -> None:
    with _opened(_shared_file_graph(tmp_path, ("a", "b", "c"), "shared.py")) as graph:
        tools.kg_find_by_path(graph, "shared.py", limit=1, offset=1)

    assert [(name, args) for name, args, _ in calls.seen] == [("node_fields", (["b"],))]


def test_find_by_path_miss_calls_no_helper(graph: CodeGraph, calls: Calls) -> None:
    tools.kg_find_by_path(graph, "nowhere.py")

    assert calls.seen == []


def test_find_by_path_adds_the_node_to_each_row_and_deduplicates(
    tmp_path: Path, calls: Calls
) -> None:
    row = {"id": "RULE-1", "state": "confirmed"}
    issue = {"id": "KI-1", "state": "checked"}
    fields = {
        "second": {"requirements": [row], "known_issues": [issue]},
        "first": {"requirements": [row, row], "known_issues": []},
    }
    calls.replace("node_fields", lambda *_: (fields, ["peer gone", "peer gone"]))

    with _opened(_shared_file_graph(tmp_path, ("first", "second"), "shared.py")) as graph:
        out = tools.kg_find_by_path(graph, "shared.py")

    assert out["requirements"] == [{**row, "node": "first"}, {**row, "node": "second"}]
    assert [n["known_issues"] for n in out["nodes"]] == [[], [issue]]
    assert out["warnings"] == ["peer gone"]
    assert row == {"id": "RULE-1", "state": "confirmed"}


@pytest.mark.parametrize(("severity", "ok"), [("warning", True), ("error", False)])
def test_validate_ok_follows_the_severity(
    graph: CodeGraph, calls: Calls, severity: str, ok: bool
) -> None:
    issue = {"req_id": "RULE-1", "severity": severity}
    calls.replace("requirement_issues", lambda *_: [issue])

    report = tools.kg_validate(graph)

    assert report["requirement_issues"] == [issue]
    assert report["ok"] is ok


@pytest.mark.parametrize("error", [OSError("disk"), RuntimeError("boom")])
@pytest.mark.parametrize(
    ("helper", "call"),
    [
        ("requirement_issues", tools.kg_validate),
        ("node_fields", lambda graph: tools.kg_find_by_path(graph, "adder.py")),
        ("node_fields", lambda graph: tools.kg_node(graph, "adder")),
        ("requirement_stats", tools.kg_stats),
    ],
)
def test_a_helper_failure_is_not_swallowed(
    graph: CodeGraph,
    calls: Calls,
    error: Exception,
    helper: str,
    call: Callable[[CodeGraph], Any],
) -> None:
    def fail(*_: Any) -> Any:
        raise error

    calls.replace(helper, fail)

    with pytest.raises(type(error)):
        call(graph)


def test_old_node_output_gains_only_empty_lists(old_graph: CodeGraph) -> None:
    node = old_graph.node("adder")
    assert node is not None

    assert tools.kg_node(old_graph, "adder") == {
        **node.to_dict(),
        "found": True,
        "inbound_edges": ["report"],
        "requirements": [],
        "known_issues": [],
    }


def test_old_search_output_gains_only_an_empty_list(old_graph: CodeGraph) -> None:
    out = tools.kg_search(old_graph, "adder")

    assert set(out) == {"query", "count", "results", "requirements"}
    assert out["requirements"] == []
    assert out["results"][0]["id"] == "adder"
    assert tools.kg_search(old_graph, "quantum") == {
        "query": "quantum",
        "count": 0,
        "results": [],
        "requirements": [],
    }


def test_old_find_by_path_output_gains_only_empty_lists(old_graph: CodeGraph) -> None:
    assert tools.kg_find_by_path(old_graph, "adder.py") == {
        "path": "adder.py",
        "count": 1,
        "total": 1,
        "truncated": False,
        "nodes": [
            {
                "id": "adder",
                "kind": "module",
                "description": DESCRIPTIONS["adder"],
                "matched_anchors": ["adder.py"],
                "edges": [],
                "inbound_edges": ["report"],
                "known_issues": [],
            }
        ],
        "requirements": [],
    }


def test_old_stats_report_zero_counts(old_graph: CodeGraph) -> None:
    out = tools.kg_stats(old_graph)
    found = out["requirements"]

    assert set(out) == {*OLD_STATS_KEYS, "requirements"}
    assert out["nodes"] == 3 and out["staleness"] == tools.repo_staleness(old_graph)
    assert found["total"] == 0 and found["nodes_serving"] == 0
    assert found["known_issues"]["total"] == 0
    for counts in (found["by_status"], found["by_origin"], found["by_link_state"]):
        assert set(counts.values()) == {0}


def test_old_validate_stays_ok(old_graph: CodeGraph) -> None:
    report = tools.kg_validate(old_graph)

    assert set(report) == {*OLD_VALIDATE_KEYS, "requirement_issues"}
    assert report["ok"] is True
    assert report["requirement_issues"] == []
    assert tools.cap_issues(report)["issue_counts"]["requirement_issues"] == 0


SHARED_PATH = "calc/adder.py"
ABSOLUTE_ENTRY = "/elsewhere/knowledge/code_graph.db"


def _shared_v5_graph(base: Path) -> Path:
    """Two nodes on one nested path, with a present, an absent and a refused peer."""
    source_root = base / "here" / "src"
    (source_root / "calc").mkdir(parents=True)
    (source_root / SHARED_PATH).write_text("# adder\n", encoding="utf-8")
    _peer_graph(base, (HERE_TARGET, "../../here/knowledge/code_graph.db#report"))
    nodes = [
        Node(
            id=node_id,
            kind="module",
            description=DESCRIPTIONS[node_id],
            anchors=[Anchor(SHARED_PATH)],
            edges=edges,
        )
        for node_id, edges in (("adder", []), ("report", ["adder"]))
    ]
    return _calc_graph(
        base,
        nodes,
        adder_path=SHARED_PATH,
        peers=(PEER_ENTRY, GONE_ENTRY, ABSOLUTE_ENTRY),
        more_issues=(
            KnownIssue(id="KI-3", node_id="report", symptom="The total prints twice."),
        ),
    )


@pytest.fixture
def shared_graph(tmp_path: Path) -> Iterator[CodeGraph]:
    with _opened(_shared_v5_graph(tmp_path)) as opened:
        yield opened


def _row(req_id: str, title: str, kind: str, state: str, graph: str = ".") -> dict[str, str]:
    return {
        "id": req_id,
        "title": title,
        "status": "planned",
        "kind": kind,
        "state": state,
        "graph": graph,
    }


def _rows_by_node(base: Path) -> dict[str, list[dict[str, str]]]:
    peer = str((base / "there" / "knowledge" / "code_graph.db").resolve())
    from_peer = _row("PEER-1", "Screens show totals", "implemented-by", "unconfirmed", peer)
    return {
        "adder": [
            _row("RULE-1", "Totals stay exact", "implemented-by", "confirmed"),
            _row("RULE-2", "Rounding is stable", "implemented-by", "suspect"),
            from_peer,
        ],
        "report": [
            _row("RULE-1", "Totals stay exact", "tested-by", "unconfirmed"),
            from_peer,
        ],
    }


def _issue(issue_id: str, symptom: str, state: str, **extra: str) -> dict[str, str]:
    return {
        "id": issue_id,
        "symptom": symptom,
        "workaround": extra.get("workaround", ""),
        "url": extra.get("url", ""),
        "state": state,
    }


ISSUES_BY_NODE = {
    "adder": [
        _issue("KI-1", "Large inputs lose precision.", "checked"),
        _issue(
            "KI-2",
            "An empty input raises an error.",
            "recheck",
            workaround="Pass a zero.",
            url="https://example.test/2",
        ),
    ],
    "report": [_issue("KI-3", "The total prints twice.", "unchecked")],
}


def _peer_warnings(base: Path) -> list[str]:
    gone = (base / "gone" / "knowledge" / "code_graph.db").resolve()
    refused = "a meta.peers path must be relative to knowledge/, not an absolute path"
    absent = "peer graph not in this repo — supported, its requirements are unverifiable here"
    return [f"{ABSOLUTE_ENTRY}: {refused}", f"{gone}: {absent}"]


def _path_node(node_id: str, edges: list[str], inbound: list[str]) -> dict[str, Any]:
    return {
        "id": node_id,
        "kind": "module",
        "description": DESCRIPTIONS[node_id],
        "matched_anchors": [SHARED_PATH],
        "edges": edges,
        "inbound_edges": inbound,
        "known_issues": ISSUES_BY_NODE[node_id],
    }


def _assert_same_with_key_order(found: object, expected: object) -> None:
    assert found == expected
    assert json.dumps(found) == json.dumps(expected)


@pytest.mark.parametrize("spelling", ["adder.py", SHARED_PATH, f"./{SHARED_PATH}"])
def test_find_by_path_output_is_pinned(
    shared_graph: CodeGraph, tmp_path: Path, spelling: str
) -> None:
    rows = _rows_by_node(tmp_path)

    out = tools.kg_find_by_path(shared_graph, spelling)

    _assert_same_with_key_order(
        out,
        {
            "path": spelling,
            "count": 2,
            "total": 2,
            "truncated": False,
            "nodes": [
                _path_node("adder", [], ["report"]),
                _path_node("report", ["adder"], []),
            ],
            "requirements": [
                {**row, "node": node_id} for node_id in ("adder", "report") for row in rows[node_id]
            ],
            "warnings": _peer_warnings(tmp_path),
        },
    )


def test_find_by_path_second_page_output_is_pinned(
    shared_graph: CodeGraph, tmp_path: Path
) -> None:
    out = tools.kg_find_by_path(shared_graph, "adder.py", limit=1, offset=1)

    assert out["nodes"] == [_path_node("report", ["adder"], [])]
    assert out["requirements"] == [
        {**row, "node": "report"} for row in _rows_by_node(tmp_path)["report"]
    ]
    assert out["warnings"] == _peer_warnings(tmp_path)


def test_node_output_is_pinned(shared_graph: CodeGraph, tmp_path: Path) -> None:
    node = shared_graph.node("adder")
    assert node is not None

    _assert_same_with_key_order(
        tools.kg_node(shared_graph, "adder"),
        {
            **node.to_dict(),
            "found": True,
            "inbound_edges": ["report"],
            "requirements": _rows_by_node(tmp_path)["adder"],
            "known_issues": ISSUES_BY_NODE["adder"],
            "warnings": _peer_warnings(tmp_path),
        },
    )


def test_stats_requirement_block_is_pinned(shared_graph: CodeGraph) -> None:
    _assert_same_with_key_order(
        tools.kg_stats(shared_graph)["requirements"],
        {
            "total": 2,
            "by_status": {"planned": 2, "partial": 0, "done": 0},
            "by_origin": {"stated": 2, "inferred": 0},
            "by_link_state": {
                "confirmed": 1,
                "suspect": 1,
                "unconfirmed": 1,
                "unverifiable": 1,
                "broken": 0,
            },
            "nodes_serving": 2,
            "changed_nodes_serving_none": 0,
            "known_issues": {
                "total": 3,
                "by_state": {"unchecked": 1, "unverifiable": 0, "checked": 1, "recheck": 1},
            },
        },
    )


def test_validate_requirement_issues_are_pinned(shared_graph: CodeGraph) -> None:
    gone = f"{GONE_ENTRY}#adder"

    report = tools.kg_validate(shared_graph)

    assert report["ok"] is True
    _assert_same_with_key_order(
        report["requirement_issues"],
        [
            {
                "req_id": "RULE-1",
                "kind": "tested-by",
                "node": "report",
                "state": "unconfirmed",
                "message": "requirement RULE-1: the tested-by link to report is unconfirmed: "
                "nobody has confirmed the link",
                "severity": "warning",
            },
            {
                "req_id": "RULE-2",
                "kind": "implemented-by",
                "node": "adder",
                "state": "suspect",
                "message": "requirement RULE-2: the implemented-by link to adder is suspect: "
                "the code or the requirement text changed since the confirmation",
                "severity": "warning",
            },
            {
                "req_id": "RULE-2",
                "kind": "tested-by",
                "target": gone,
                "state": "unverifiable",
                "message": f"requirement RULE-2: the tested-by link to {gone} is unverifiable: "
                "a source file or the peer graph is not in reach",
                "severity": "warning",
            },
        ],
    )


def test_find_by_path_opens_each_peer_once(
    shared_graph: CodeGraph, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    opened: list[Path] = []
    real = requirement_peers._open_read_only

    def counted(peer: Path) -> sqlite3.Connection:
        opened.append(peer)
        return real(peer)

    monkeypatch.setattr(requirement_peers, "_open_read_only", counted)

    out = tools.kg_find_by_path(shared_graph, "adder.py")

    assert out["count"] == 2
    assert opened == [(tmp_path / "there" / "knowledge" / "code_graph.db").resolve()]


@pytest.mark.parametrize("sources", [True, False])
@pytest.mark.parametrize(
    "call",
    [
        lambda graph: tools.kg_find_by_path(graph, "adder.py"),
        lambda graph: tools.kg_node(graph, "adder"),
        tools.kg_stats,
        tools.kg_validate,
    ],
    ids=["find_by_path", "node", "stats", "validate"],
)
def test_the_source_base_is_resolved_once_per_call(
    shared_graph: CodeGraph,
    monkeypatch: pytest.MonkeyPatch,
    call: Callable[[CodeGraph], Any],
    sources: bool,
) -> None:
    if not sources:
        (shared_graph.path.parent.parent / "src" / SHARED_PATH).unlink()
    resolved: list[Path] = []
    real = coverage.resolve_source_base

    def counted(*args: Any) -> Path | None:
        resolved.append(args[0])
        return real(*args)

    monkeypatch.setattr(coverage, "resolve_source_base", counted)
    monkeypatch.setattr(tools, "resolve_source_base", counted)

    call(shared_graph)

    assert resolved == [shared_graph.path.parent]


def test_the_committed_v3_fixture_reads_with_empty_fields(built_fixtures: Path) -> None:
    with _opened(built_fixtures / "v3" / "code_graph.db") as graph:
        node_id = graph.all_nodes()[0].id
        node = tools.kg_node(graph, node_id)
        stats = tools.kg_stats(graph)
        report = tools.kg_validate(graph)

    assert node["requirements"] == [] and node["known_issues"] == []
    assert stats["requirements"]["total"] == 0
    assert report["requirement_issues"] == []


def test_stats_ignores_a_comment_only_edit(graph: CodeGraph) -> None:
    source_root = graph.path.parent.parent / "src"
    adder = source_root / "adder.py"
    adder.write_bytes(adder.read_bytes() + b"# a note\n")

    out = tools.kg_stats(graph)

    assert out["staleness"]["stale_nodes"] == 0
