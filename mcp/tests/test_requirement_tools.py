"""Read-only requirement and known-issue queries (SCHEMA.md §14.5-§14.7, §15)."""

from __future__ import annotations

import ast
import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import (
    coverage,
    overlap,
    requirement_peers,
    requirement_tools,
    staleness,
    tools,
    writer,
)
from codebase_kg.links import ExternalLink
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

THERE = "../../there/knowledge/code_graph.db"
HERE = "../../here/knowledge/code_graph.db"
GONE = "../../gone/knowledge/code_graph.db"
STALE = "a" * 64

RULE_TEXT = "The total equals the sum of the inputs."
ACCEPTANCE = "The total test passes."


def _node(node_id: str, *paths: str, description: str = "") -> Node:
    return Node(
        id=node_id,
        kind="module",
        description=description or f"Computes {node_id} values.",
        anchors=[Anchor(path=p) for p in paths],
    )


def _requirement(
    req_id: str,
    *rows: RequirementLink,
    title: str = "Totals stay exact",
    text: str = RULE_TEXT,
    status: str = "planned",
    origin: str = "stated",
) -> Requirement:
    return Requirement(
        id=req_id,
        title=title,
        requirement=text,
        acceptance=ACCEPTANCE,
        origin=origin,
        status=status,
        links=list(rows),
    )


def _link(
    end: str, kind: str = "implemented-by", fingerprint: str | None = None
) -> RequirementLink:
    return RequirementLink(
        kind=kind,
        node_id=None if "#" in end else end,
        target=end if "#" in end else None,
        fingerprint=fingerprint,
        cleared_reason="read the code" if fingerprint else "",
    )


def _write_sources(root: Path, nodes: Sequence[Node]) -> None:
    for node in nodes:
        for anchor in node.anchors:
            source = root / anchor.path
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(f"# {anchor.path}\n", encoding="utf-8")


def _digests(root: Path, node: Node) -> dict[str, str]:
    digests = staleness.anchored_digests(root, [a.path for a in node.anchors])
    assert digests is not None
    return digests


def _confirmed(root: Path, node: Node, end: str, kind: str = "implemented-by") -> RequirementLink:
    current = staleness.fingerprint(RULE_TEXT, ACCEPTANCE, _digests(root, node))
    return _link(end, kind, current)


def _issue(
    issue_id: str, node_id: str, fingerprint: str | None = None, symptom: str = "Sums drift."
) -> KnownIssue:
    return KnownIssue(
        id=issue_id,
        node_id=node_id,
        symptom=symptom,
        workaround="Sum twice.",
        url="https://tracker.example/1",
        fingerprint=fingerprint,
        checked_reason="ran the case" if fingerprint else "",
    )


def _build(
    base: Path,
    name: str,
    nodes: Sequence[Node],
    *,
    requirements: Sequence[Requirement] = (),
    known_issues: Sequence[KnownIssue] = (),
    peers: str | None = None,
    version: int | None = None,
) -> Path:
    root = base / name
    _write_sources(root, nodes)
    path = root / "knowledge" / "code_graph.db"
    extra = {} if peers is None else {"peers": peers}
    build(
        path,
        Meta(codebase=name, generated="2026-01-01", extra=extra),
        list(nodes),
        source_root=root,
        requirements=requirements,
        known_issues=known_issues,
        version=version,
    )
    return path


def _sql(path: Path, script: str) -> None:
    con = sqlite3.connect(path)
    try:
        con.executescript(script)
        con.commit()
    finally:
        con.close()


ADDER = _node("adder", "add.py", description="Adds two inputs.")
SUMMER = _node("summer", "sum.py", description="Sums a list of inputs.")
TOTAL = _node("total", "total.py", description="Shows the total.")
LOST = _node("lost", "lost.py", description="Reads a file that goes away.")
REMOTE = _node("remote", "remote.py", description="Adds on the other side.")
LOCAL_NODES = [ADDER, SUMMER, TOTAL, LOST]


@pytest.fixture
def world(tmp_path: Path) -> Path:
    """The local graph path; a `there` peer sits beside it and `gone` does not exist."""
    here_root = tmp_path / "here"
    there_root = tmp_path / "there"
    _write_sources(here_root, LOCAL_NODES)
    _write_sources(there_root, [REMOTE])

    peer_requirements = [
        _requirement(
            "PEER-1",
            _confirmed(here_root, ADDER, f"{HERE}#adder"),
            _link(f"{HERE}#summer", "tested-by"),
            title="Remote totals stay exact",
            origin="inferred",
            status="partial",
        )
    ]
    _build(tmp_path, "there", [REMOTE], requirements=peer_requirements)

    requirements = [
        _requirement(
            "RULE-1",
            _confirmed(here_root, ADDER, "adder"),
            _link("summer"),
            _link("total", "tested-by", STALE),
        ),
        _requirement(
            "RULE-2",
            _confirmed(there_root, REMOTE, f"{THERE}#remote"),
            _link(f"{THERE}#nowhere"),
            _link(f"{GONE}#thing", "tested-by", STALE),
            _link("lost", "tested-by", STALE),
            title="Totals stay exact always",
            status="partial",
            origin="inferred",
        ),
        _requirement(
            "RULE-3",
            title="Logs are kept",
            text="The log keeps each entry.",
            status="done",
        ),
    ]
    known_issues = [
        _issue("KI-1", "adder"),
        _issue("KI-2", "adder", staleness.known_issue_fingerprint(_digests(here_root, ADDER))),
        _issue("KI-3", "summer", staleness.known_issue_fingerprint(_digests(here_root, SUMMER))),
        _issue("KI-4", "lost", STALE),
    ]
    path = _build(
        tmp_path,
        "here",
        LOCAL_NODES,
        requirements=requirements,
        known_issues=known_issues,
        peers=f"{THERE}\n{GONE}",
    )
    (here_root / "lost.py").unlink()
    return path


@pytest.fixture
def graph(world: Path):
    opened = CodeGraph(world)
    yield opened
    opened.close()


@pytest.fixture(params=[3, 4])
def old_graph(tmp_path: Path, request: pytest.FixtureRequest):
    _build(
        tmp_path,
        "there",
        [REMOTE],
        requirements=[_requirement("PEER-1", _link(f"{HERE}#adder"))],
    )
    path = _build(tmp_path, "here", LOCAL_NODES, peers=THERE, version=request.param)
    opened = CodeGraph(path)
    yield opened
    opened.close()


def _there(graph: CodeGraph) -> str:
    return str((graph.path.parent / THERE).resolve())


def _gone(graph: CodeGraph) -> str:
    return str((graph.path.parent / GONE).resolve())


@pytest.fixture
def opens(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, sqlite3.Connection]]:
    seen: list[tuple[Path, sqlite3.Connection]] = []
    real = requirement_peers._open_read_only

    def counting(peer: Path) -> sqlite3.Connection:
        con = real(peer)
        seen.append((peer, con))
        return con

    monkeypatch.setattr(requirement_peers, "_open_read_only", counting)
    return seen


@pytest.fixture
def hashed(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    seen: Counter[str] = Counter()
    real = writer.file_sha

    def counting(path: Path) -> str | None:
        seen[str(path)] += 1
        return real(path)

    monkeypatch.setattr(staleness, "file_sha", counting)
    return seen



def test_kg_requirement_returns_the_row_with_its_worst_state(graph: CodeGraph) -> None:
    out = requirement_tools.kg_requirement(graph, "RULE-1")
    assert out["requirement"] == {
        "id": "RULE-1",
        "title": "Totals stay exact",
        "requirement": RULE_TEXT,
        "acceptance": ACCEPTANCE,
        "why": "",
        "status": "planned",
        "gap": "",
        "origin": "stated",
        "section": "",
        "state": "suspect",
    }


def test_kg_requirement_lists_each_link_with_state_and_description(graph: CodeGraph) -> None:
    out = requirement_tools.kg_requirement(graph, "RULE-1")
    assert out["links"] == [
        {
            "kind": "implemented-by",
            "node": "adder",
            "state": "confirmed",
            "cleared_reason": "read the code",
            "confirmed": True,
            "description": "Adds two inputs.",
        },
        {
            "kind": "implemented-by",
            "node": "summer",
            "state": "unconfirmed",
            "cleared_reason": "",
            "confirmed": False,
            "description": "Sums a list of inputs.",
        },
        {
            "kind": "tested-by",
            "node": "total",
            "state": "suspect",
            "cleared_reason": "read the code",
            "confirmed": True,
            "description": "Shows the total.",
        },
    ]
    assert out["warnings"] == []


def test_kg_requirement_follows_target_links(graph: CodeGraph) -> None:
    out = requirement_tools.kg_requirement(graph, "RULE-2")
    by_end = {x.get("target", x.get("node")): x for x in out["links"]}
    assert (by_end[f"{THERE}#remote"]["state"], by_end[f"{THERE}#remote"]["description"]) == (
        "confirmed",
        "Adds on the other side.",
    )
    assert (by_end[f"{THERE}#nowhere"]["state"], by_end[f"{THERE}#nowhere"]["description"]) == (
        "broken",
        None,
    )
    assert (by_end[f"{GONE}#thing"]["state"], by_end[f"{GONE}#thing"]["description"]) == (
        "unverifiable",
        None,
    )
    assert by_end["lost"]["state"] == "unverifiable"
    assert "node" not in by_end[f"{THERE}#remote"]
    assert "target" not in by_end["lost"]
    assert out["requirement"]["state"] == "broken"
    absent = (
        f"{_gone(graph)}: peer graph not in this repo — supported, "
        "its requirements are unverifiable here"
    )
    assert out["warnings"] == [absent]


def test_kg_requirement_reports_unlinked_without_links(graph: CodeGraph) -> None:
    out = requirement_tools.kg_requirement(graph, "RULE-3")
    assert out["links"] == []
    assert out["requirement"]["state"] == "unlinked"


def test_kg_requirement_similar_is_deterministic_and_leaves_itself_out(
    graph: CodeGraph,
) -> None:
    first = requirement_tools.kg_requirement(graph, "RULE-1")["similar"]
    second = requirement_tools.kg_requirement(graph, "RULE-1")["similar"]
    assert first == second
    assert first[0]["id"] == "RULE-2"
    assert "RULE-1" not in [x["id"] for x in first]


def test_kg_requirement_unknown_id_returns_an_error_with_similar(graph: CodeGraph) -> None:
    out = requirement_tools.kg_requirement(graph, "logs-kept")
    assert out["found"] is False
    assert out["id"] == "logs-kept"
    assert "logs-kept" in out["error"]
    assert [x["id"] for x in out["similar"]] == ["RULE-3"]


def test_kg_requirement_uses_the_repo_root_it_is_given(world: Path, graph: CodeGraph) -> None:
    out = requirement_tools.kg_requirement(graph, "RULE-1", str(world.parent.parent))
    assert out["links"][0]["state"] == "confirmed"


def test_editing_a_source_file_makes_a_confirmed_link_suspect(
    world: Path, graph: CodeGraph
) -> None:
    (world.parent.parent / "add.py").write_text("changed\n", encoding="utf-8")
    out = requirement_tools.kg_requirement(graph, "RULE-1")
    assert out["links"][0]["state"] == "suspect"


def test_without_a_source_tree_nothing_can_be_confirmed(
    world: Path, graph: CodeGraph
) -> None:
    for name in ("add.py", "sum.py", "total.py"):
        (world.parent.parent / name).unlink()
    out = requirement_tools.kg_requirement(graph, "RULE-1")
    assert [x["state"] for x in out["links"]] == [
        "unverifiable",
        "unconfirmed",
        "unverifiable",
    ]
    assert [x["state"] for x in _node_known_issues(graph, "adder")] == [
        "unchecked",
        "unverifiable",
    ]



def _node_requirements(graph: CodeGraph, node_id: str, **kwargs: Any) -> tuple[Any, list[str]]:
    fields, warnings = requirement_tools.node_fields(graph, [node_id], **kwargs)
    return fields[node_id]["requirements"], warnings


def _node_known_issues(graph: CodeGraph, node_id: str, **kwargs: Any) -> list[dict[str, str]]:
    return requirement_tools.node_fields(graph, [node_id], **kwargs)[0][node_id]["known_issues"]


def _retarget(world: Path, target: str, fingerprint: str | None) -> None:
    stored = "NULL" if fingerprint is None else f"'{fingerprint}'"
    reason = "" if fingerprint is None else "read"
    _sql(
        world,
        f"DELETE FROM requirement_link WHERE target <> '{THERE}#nowhere';"
        f"UPDATE requirement_link SET target = '{target}', fingerprint = {stored},"
        f" cleared_reason = '{reason}' WHERE target = '{THERE}#nowhere';",
    )


def _peer_file(world: Path, name: str, script: str) -> str:
    path = world.parent.parent.parent / name / "knowledge" / "code_graph.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    _sql(path, script)
    return f"../../{name}/knowledge/code_graph.db"


def _assert_agrees(world: Path, target: str, fingerprint: str | None, expected: str) -> None:
    _retarget(world, target, fingerprint)
    requirement = _requirement("RULE-2")
    with requirement_peers.PeerSet(world) as peers:
        reference = peers.target_state(_link(target, fingerprint=fingerprint), requirement)
    graph = CodeGraph(world)
    try:
        links = requirement_tools.kg_requirement(graph, "RULE-2")["links"]
    finally:
        graph.close()
    (found,) = [x for x in links if x.get("target") == target]
    assert (found["state"], reference) == (expected, expected)


@pytest.mark.parametrize(
    ("target", "fingerprint", "expected"),
    [
        (f"{THERE}#remote", STALE, "suspect"),
        (f"{THERE}#remote", None, "unconfirmed"),
        (f"{THERE}#absent", None, "broken"),
        ("/abs/code_graph.db#remote", None, "broken"),
        ("code_graph.db#", None, "broken"),
        (f"{GONE}#remote", None, "unconfirmed"),
        (f"{GONE}#remote", STALE, "unverifiable"),
    ],
)
def test_target_states_agree_with_requirement_peers(
    world: Path, target: str, fingerprint: str | None, expected: str
) -> None:
    _assert_agrees(world, target, fingerprint, expected)


def test_a_peer_that_is_not_a_database_is_unverifiable_with_a_warning(world: Path) -> None:
    junk = world.parent.parent.parent / "junk" / "knowledge" / "code_graph.db"
    junk.parent.mkdir(parents=True)
    junk.write_bytes(b"not a database, only some bytes" * 20)
    target = "../../junk/knowledge/code_graph.db#x"
    _assert_agrees(world, target, STALE, "unverifiable")
    graph = CodeGraph(world)
    try:
        warnings = requirement_tools.kg_requirement(graph, "RULE-2")["warnings"]
    finally:
        graph.close()
    assert any("junk" in w and "not a graph we can read" in w for w in warnings)


@pytest.mark.parametrize(("fingerprint", "expected"), [(None, "unconfirmed"), (STALE, "unverifiable")])
def test_a_peer_without_an_entity_table_follows_the_stored_fingerprint(
    world: Path, fingerprint: str | None, expected: str
) -> None:
    entry = _peer_file(world, "empty", "CREATE TABLE other (x);")
    _assert_agrees(world, f"{entry}#x", fingerprint, expected)


@pytest.mark.parametrize(("fingerprint", "expected"), [(None, "unconfirmed"), (STALE, "suspect")])
def test_a_non_code_peer_is_fingerprinted_by_the_requirement_text(
    world: Path, fingerprint: str | None, expected: str
) -> None:
    entry = _peer_file(
        world, "screens", "CREATE TABLE screen (id TEXT); INSERT INTO screen VALUES ('home');"
    )
    _assert_agrees(world, f"{entry}#home", fingerprint, expected)


BLOB_ANCHOR = (
    "DROP TABLE anchor; CREATE TABLE anchor (node_id TEXT, path, symbol, ord);"
    " INSERT INTO anchor VALUES ('remote', x'00', NULL, 0);"
)


NUL_ANCHOR = (
    "INSERT INTO anchor (node_id, ord, path, base)"
    " VALUES ('remote', 1, 'x' || char(0) || '.py', 'x');"
)


@pytest.mark.parametrize("damage", ["DROP TABLE anchor;", BLOB_ANCHOR, NUL_ANCHOR])
def test_a_peer_with_unreadable_anchors_cannot_be_fingerprinted(
    world: Path, damage: str
) -> None:
    peer = world.parent.parent.parent / "there" / "knowledge" / "code_graph.db"
    _sql(peer, damage)
    _assert_agrees(world, f"{THERE}#remote", STALE, "unverifiable")


def test_a_peer_with_a_missing_source_file_is_unverifiable(world: Path) -> None:
    (world.parent.parent.parent / "there" / "remote.py").unlink()
    _assert_agrees(world, f"{THERE}#remote", STALE, "unverifiable")


def test_a_peer_that_fails_while_looking_up_a_node_warns(world: Path) -> None:
    entry = _peer_file(
        world,
        "odd",
        "CREATE TABLE meta (key TEXT, value TEXT);"
        " INSERT INTO meta VALUES ('node_table', 'missing_table');",
    )
    _assert_agrees(world, f"{entry}#x", STALE, "unverifiable")
    graph = CodeGraph(world)
    try:
        warnings = requirement_tools.kg_requirement(graph, "RULE-2")["warnings"]
    finally:
        graph.close()
    assert any("odd" in w for w in warnings)



def _row(
    req_id: str, title: str, status: str, origin: str, kind: str, node: str, state: str, src: str
) -> dict[str, str]:
    return {
        "id": req_id,
        "title": title,
        "status": status,
        "origin": origin,
        "kind": kind,
        "node": node,
        "state": state,
        "graph": src,
    }


def test_requirements_for_a_node_include_local_and_peer_rows(graph: CodeGraph) -> None:
    out = requirement_tools.kg_requirements_for(graph, "adder")
    assert out["node_ids"] == ["adder"]
    assert out["requirements"] == [
        _row("RULE-1", "Totals stay exact", "planned", "stated", "implemented-by", "adder",
             "confirmed", "."),
        _row("PEER-1", "Remote totals stay exact", "partial", "inferred", "implemented-by",
             "adder", "confirmed", _there(graph)),
    ]
    assert len(out["warnings"]) == 1
    assert out["warnings"][0].startswith(_gone(graph))


def test_requirements_for_a_path_cover_every_node_anchoring_it(
    tmp_path: Path, opens: list[tuple[Path, sqlite3.Connection]]
) -> None:
    nodes = [_node("first", "shared.py"), _node("second", "shared.py", "two.py")]
    _build(
        tmp_path,
        "there",
        [REMOTE],
        requirements=[
            _requirement("PEER-1", _link(f"{HERE}#second"), _link(f"{HERE}#first")),
            _requirement("PEER-2", _link(f"{HERE}#unrelated")),
            _requirement("PEER-3", _link(f"{HERE}#first")),
            _requirement("PEER-0", _link(f"{HERE}#second")),
        ],
    )
    path = _build(
        tmp_path,
        "here",
        nodes,
        requirements=[_requirement("RULE-1", _link("second"))],
        peers=THERE,
    )
    graph = CodeGraph(path)
    try:
        out = requirement_tools.kg_requirements_for(graph, "shared.py")
    finally:
        graph.close()
    assert out["node_ids"] == ["first", "second"]
    assert [(x["id"], x["node"], x["graph"] == ".") for x in out["requirements"]] == [
        ("RULE-1", "second", True),
        ("PEER-0", "second", False),
        ("PEER-1", "first", False),
        ("PEER-1", "second", False),
        ("PEER-3", "first", False),
    ]
    assert len(opens) == 1
    assert out["warnings"] == []


def test_a_node_id_wins_over_a_path(tmp_path: Path) -> None:
    nodes = [_node("total.py", "other.py"), _node("shown", "total.py")]
    path = _build(tmp_path, "here", nodes)
    graph = CodeGraph(path)
    try:
        assert requirement_tools.kg_requirements_for(graph, "total.py")["node_ids"] == [
            "total.py"
        ]
    finally:
        graph.close()


@pytest.mark.parametrize("unknown", ["no_such_node", "", "no/such/file.py"])
def test_requirements_for_an_unknown_name_are_empty_and_open_no_peer(
    graph: CodeGraph, unknown: str, opens: list[tuple[Path, sqlite3.Connection]]
) -> None:
    assert requirement_tools.kg_requirements_for(graph, unknown) == {
        "node_ids": [],
        "requirements": [],
        "warnings": [],
    }
    assert opens == []


def test_node_requirements_returns_rows_and_warnings(graph: CodeGraph) -> None:
    rows, warnings = _node_requirements(graph, "summer")
    assert rows == [
        {
            "id": "RULE-1",
            "title": "Totals stay exact",
            "status": "planned",
            "kind": "implemented-by",
            "state": "unconfirmed",
            "graph": ".",
        },
        {
            "id": "PEER-1",
            "title": "Remote totals stay exact",
            "status": "partial",
            "kind": "tested-by",
            "state": "unconfirmed",
            "graph": _there(graph),
        },
    ]
    assert len(warnings) == 1


def test_node_requirements_of_an_unknown_node_are_empty(graph: CodeGraph) -> None:
    assert _node_requirements(graph, "no_such_node")[0] == []


def test_a_peer_row_that_names_no_local_node_is_ignored(world: Path, graph: CodeGraph) -> None:
    peer = world.parent.parent.parent / "there" / "knowledge" / "code_graph.db"
    _sql(peer, f"UPDATE requirement_link SET target = '{HERE}#ghost';")
    assert _node_requirements(graph, "ghost")[0] == []


def test_a_peer_link_into_another_graph_is_ignored(world: Path, graph: CodeGraph) -> None:
    peer = world.parent.parent.parent / "there" / "knowledge" / "code_graph.db"
    _sql(
        peer,
        "DELETE FROM requirement_link WHERE kind = 'tested-by';"
        f" UPDATE requirement_link SET target = '{GONE}#adder';",
    )
    rows, _ = _node_requirements(graph, "adder")
    assert [x["graph"] for x in rows] == ["."]


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE requirement SET requirement = x'00';",
        "PRAGMA ignore_check_constraints = ON; UPDATE requirement SET status = 'later';",
        "DROP TABLE requirement_link;",
    ],
)
def test_a_peer_with_unreadable_rows_warns_and_local_rows_remain(
    world: Path, graph: CodeGraph, damage: str
) -> None:
    peer = world.parent.parent.parent / "there" / "knowledge" / "code_graph.db"
    _sql(peer, damage)
    rows, warnings = _node_requirements(graph, "adder")
    assert [x["id"] for x in rows] == ["RULE-1"]
    assert any("there" in w and "not a graph we can read" in w for w in warnings)


def test_an_unusable_peer_file_warns(tmp_path: Path) -> None:
    junk = tmp_path / "junk" / "knowledge" / "code_graph.db"
    junk.parent.mkdir(parents=True)
    junk.write_bytes(b"junk bytes" * 100)
    other = tmp_path / "other" / "knowledge" / "code_graph.db"
    other.parent.mkdir(parents=True)
    _sql(other, "CREATE TABLE unrelated (x);")
    path = _build(
        tmp_path,
        "here",
        [ADDER],
        peers=(
            "../../junk/knowledge/code_graph.db\n"
            "../../other/knowledge/code_graph.db\n/abs/code_graph.db"
        ),
    )
    graph = CodeGraph(path)
    try:
        rows, warnings = _node_requirements(graph, "adder")
    finally:
        graph.close()
    assert rows == []
    assert len(warnings) == 3
    assert "must be relative to knowledge/" in warnings[0]
    assert any("no entity table" in w for w in warnings)


def test_the_warnings_match_requirement_peers(world: Path, graph: CodeGraph) -> None:
    external: list[ExternalLink] = []
    _, expected = requirement_peers.peer_requirement_links(
        graph.path, "adder", graph.meta, external
    )
    assert _node_requirements(graph, "adder")[1] == expected


def test_an_older_peer_gives_no_rows_and_no_warning(tmp_path: Path) -> None:
    _build(tmp_path, "there", [REMOTE], version=4)
    path = _build(tmp_path, "here", [ADDER], peers=THERE)
    graph = CodeGraph(path)
    try:
        assert _node_requirements(graph, "adder") == ([], [])
    finally:
        graph.close()



def test_overlaps_lists_requirement_pairs_and_duplicate_implementations(
    graph: CodeGraph,
) -> None:
    out = requirement_tools.kg_overlaps(graph)
    assert out["threshold"] == 0.4
    assert [(x["a"], x["b"]) for x in out["requirement_pairs"]] == [("RULE-1", "RULE-2")]
    assert out["duplicate_implementations"] == [
        {"req_id": "RULE-1", "a": "adder", "b": "summer"}
    ]


def test_overlaps_passes_the_threshold_through(
    graph: CodeGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[float] = []

    def pairs(conn: sqlite3.Connection, threshold: float = 0.4) -> list[dict[str, Any]]:
        seen.append(threshold)
        return []

    monkeypatch.setattr(overlap, "requirement_pairs", pairs)
    for threshold in (0.0, 1.0, 0.75):
        assert requirement_tools.kg_overlaps(graph, threshold)["threshold"] == threshold
    assert seen == [0.0, 1.0, 0.75]


@pytest.mark.parametrize("threshold", [-0.1, 1.01, float("nan"), float("inf")])
def test_overlaps_refuses_a_threshold_outside_the_range(
    graph: CodeGraph, threshold: float
) -> None:
    out = requirement_tools.kg_overlaps(graph, threshold)
    assert list(out) == ["error"]
    assert "between 0 and 1" in out["error"]



def test_known_issues_report_every_state(graph: CodeGraph) -> None:
    out = requirement_tools.kg_known_issues(graph)
    assert [(x["id"], x["state"]) for x in out["known_issues"]] == [
        ("KI-1", "unchecked"),
        ("KI-2", "checked"),
        ("KI-3", "checked"),
        ("KI-4", "unverifiable"),
    ]
    assert out["known_issues"][1] == {
        "id": "KI-2",
        "node": "adder",
        "symptom": "Sums drift.",
        "workaround": "Sum twice.",
        "url": "https://tracker.example/1",
        "state": "checked",
        "checked_reason": "ran the case",
    }


def test_changing_an_anchored_file_asks_for_a_recheck(world: Path, graph: CodeGraph) -> None:
    (world.parent.parent / "sum.py").write_text("changed\n", encoding="utf-8")
    out = requirement_tools.kg_known_issues(graph, "summer")
    assert [(x["id"], x["state"]) for x in out["known_issues"]] == [("KI-3", "recheck")]


@pytest.mark.parametrize("name", ["adder", "add.py"])
def test_known_issues_filter_by_node_or_path(graph: CodeGraph, name: str) -> None:
    out = requirement_tools.kg_known_issues(graph, name)
    assert [x["id"] for x in out["known_issues"]] == ["KI-1", "KI-2"]


def test_known_issues_of_an_unknown_name_are_empty(graph: CodeGraph) -> None:
    assert requirement_tools.kg_known_issues(graph, "ghost") == {"known_issues": []}


def test_node_known_issues_returns_the_short_rows(graph: CodeGraph) -> None:
    assert _node_known_issues(graph, "lost") == [
        {
            "id": "KI-4",
            "symptom": "Sums drift.",
            "workaround": "Sum twice.",
            "url": "https://tracker.example/1",
            "state": "unverifiable",
        }
    ]


def test_issues_with_one_fingerprint_hash_their_node_once(
    tmp_path: Path, hashed: Counter[str]
) -> None:
    root = tmp_path / "here"
    _write_sources(root, [ADDER])
    current = staleness.known_issue_fingerprint(_digests(root, ADDER))
    path = _build(
        tmp_path,
        "here",
        [ADDER],
        known_issues=[_issue("KI-1", "adder", current), _issue("KI-2", "adder", current)],
    )
    hashed.clear()
    graph = CodeGraph(path)
    try:
        out = requirement_tools.kg_known_issues(graph)
    finally:
        graph.close()
    assert [x["state"] for x in out["known_issues"]] == ["checked", "checked"]
    assert list(hashed.values()) == [1]



def test_search_ranks_matching_requirements(graph: CodeGraph) -> None:
    hits = requirement_tools.search_requirements(graph, "log entry")
    assert [x["id"] for x in hits] == ["RULE-3"]
    assert set(hits[0]) == {"id", "title", "status", "score"}
    assert (hits[0]["title"], hits[0]["status"]) == ("Logs are kept", "done")
    assert hits[0]["score"] > 0


def test_search_scores_a_term_found_in_most_rows_above_zero(graph: CodeGraph) -> None:
    hits = requirement_tools.search_requirements(graph, "total")
    assert len(hits) == 3
    assert all(0 < x["score"] < 0.001 for x in hits)


def test_search_finds_an_id_and_orders_best_first(graph: CodeGraph) -> None:
    hits = requirement_tools.search_requirements(graph, "RULE-2 always")
    assert hits[0]["id"] == "RULE-2"
    scores = [x["score"] for x in hits]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.parametrize(("limit", "count"), [(1, 1), (2, 2), (0, 0), (-1, 0)])
def test_search_honours_the_limit(graph: CodeGraph, limit: int, count: int) -> None:
    assert len(requirement_tools.search_requirements(graph, "the", limit)) == count


@pytest.mark.parametrize("query", ["", '"', "((*", "-:^", "   ", "AND", "NOT ("])
def test_search_returns_nothing_for_syntax_alone(graph: CodeGraph, query: str) -> None:
    assert requirement_tools.search_requirements(graph, query) == []


@pytest.mark.parametrize("query", ['log"', "log AND (", "log NEAR(", "text:log*"])
def test_search_does_not_raise_on_fts_syntax(graph: CodeGraph, query: str) -> None:
    assert "RULE-3" in [x["id"] for x in requirement_tools.search_requirements(graph, query)]


def test_search_returns_nothing_when_the_index_cannot_be_queried(
    world: Path, graph: CodeGraph
) -> None:
    _sql(world, "DROP TABLE requirement_fts;")
    assert requirement_tools.search_requirements(graph, "log") == []



def test_stats_count_requirements_links_and_known_issues(graph: CodeGraph) -> None:
    out = requirement_tools.requirement_stats(
        graph, changed_node_ids=frozenset({"adder", "total"})
    )
    assert out == {
        "total": 3,
        "by_status": {"planned": 1, "partial": 1, "done": 1},
        "by_origin": {"stated": 2, "inferred": 1},
        "by_link_state": {
            "confirmed": 2,
            "suspect": 1,
            "unconfirmed": 1,
            "unverifiable": 2,
            "broken": 1,
        },
        "nodes_serving": 4,
        "changed_nodes_serving_none": 0,
        "known_issues": {
            "total": 4,
            "by_state": {"unchecked": 1, "unverifiable": 1, "checked": 2, "recheck": 0},
        },
    }


def test_stats_count_nodes_served_only_by_a_peer(tmp_path: Path) -> None:
    _build(
        tmp_path,
        "there",
        [REMOTE],
        requirements=[
            _requirement("PEER-1", _link(f"{HERE}#adder"), _link(f"{HERE}#ghost"))
        ],
    )
    path = _build(
        tmp_path,
        "here",
        [ADDER, SUMMER, TOTAL],
        requirements=[_requirement("RULE-1", _link("summer"))],
        peers=THERE,
    )
    graph = CodeGraph(path)
    try:
        out = requirement_tools.requirement_stats(
            graph, changed_node_ids={"adder", "summer", "total"}
        )
    finally:
        graph.close()
    assert out["nodes_serving"] == 2
    assert out["changed_nodes_serving_none"] == 1
    assert sum(out["by_link_state"].values()) == 1


ZERO_STATS = {
    "total": 0,
    "by_status": {"planned": 0, "partial": 0, "done": 0},
    "by_origin": {"stated": 0, "inferred": 0},
    "by_link_state": {
        "confirmed": 0,
        "suspect": 0,
        "unconfirmed": 0,
        "unverifiable": 0,
        "broken": 0,
    },
    "nodes_serving": 0,
    "changed_nodes_serving_none": 0,
    "known_issues": {
        "total": 0,
        "by_state": {"unchecked": 0, "unverifiable": 0, "checked": 0, "recheck": 0},
    },
}



def test_issues_list_every_unconfirmed_link_in_order(graph: CodeGraph) -> None:
    issues = requirement_tools.requirement_issues(graph)
    assert [
        (x["req_id"], x["kind"], x.get("node", x.get("target")), x["state"]) for x in issues
    ] == [
        ("RULE-1", "implemented-by", "summer", "unconfirmed"),
        ("RULE-1", "tested-by", "total", "suspect"),
        ("RULE-2", "implemented-by", f"{THERE}#nowhere", "broken"),
        ("RULE-2", "tested-by", f"{GONE}#thing", "unverifiable"),
        ("RULE-2", "tested-by", "lost", "unverifiable"),
    ]


def test_only_a_broken_link_is_an_error(graph: CodeGraph) -> None:
    issues = requirement_tools.requirement_issues(graph)
    assert {x["state"]: x["severity"] for x in issues} == {
        "unconfirmed": "warning",
        "suspect": "warning",
        "unverifiable": "warning",
        "broken": "error",
    }


def test_an_issue_carries_one_end_and_a_message(graph: CodeGraph) -> None:
    for issue in requirement_tools.requirement_issues(graph):
        end = "node" if "node" in issue else "target"
        assert set(issue) == {"req_id", "kind", end, "state", "message", "severity"}
        assert issue["req_id"] in issue["message"]
        assert issue[end] in issue["message"]
        assert issue["state"] in issue["message"]



@pytest.mark.parametrize(
    "call",
    [
        lambda g: requirement_tools.requirement_issues(g),
        lambda g: requirement_tools.requirement_stats(g),
        lambda g: requirement_tools.kg_requirement(g, "RULE-2"),
        lambda g: requirement_tools.kg_requirements_for(g, "adder"),
        lambda g: _node_requirements(g, "adder"),
    ],
)
def test_each_peer_is_opened_once_per_call_and_closed(
    graph: CodeGraph, opens: list[tuple[Path, sqlite3.Connection]], call: Any
) -> None:
    call(graph)
    assert [str(path) for path, _ in opens] == [_there(graph)]
    with pytest.raises(sqlite3.ProgrammingError):
        opens[0][1].execute("SELECT 1")


def test_peers_are_closed_when_a_call_fails(
    graph: CodeGraph,
    opens: list[tuple[Path, sqlite3.Connection]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: object) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(staleness, "link_state", boom)
    _sql(graph.path, "DELETE FROM requirement_link WHERE target IS NULL;")
    with pytest.raises(RuntimeError):
        requirement_tools.requirement_issues(graph)
    assert opens
    with pytest.raises(sqlite3.ProgrammingError):
        opens[0][1].execute("SELECT 1")


@pytest.mark.parametrize(
    "call",
    [
        requirement_tools.requirement_issues,
        lambda g: _node_requirements(g, "adder"),
    ],
)
def test_each_file_is_hashed_once_per_call(
    tmp_path: Path, hashed: Counter[str], call: Any
) -> None:
    here_root = tmp_path / "here"
    there_root = tmp_path / "there"
    nodes = [ADDER, _node("both", "add.py", "sum.py")]
    _write_sources(here_root, nodes)
    _write_sources(there_root, [REMOTE])
    peer_rules = [
        _requirement(f"PEER-{i}", _link(f"{HERE}#adder", fingerprint=STALE)) for i in (1, 2)
    ]
    _build(tmp_path, "there", [REMOTE], requirements=peer_rules)
    rules = [
        _requirement(
            f"RULE-{i}",
            _link("adder", fingerprint=STALE),
            _link("both", fingerprint=STALE),
            _link(f"{THERE}#remote", fingerprint=STALE),
        )
        for i in (1, 2)
    ]
    path = _build(tmp_path, "here", nodes, requirements=rules, peers=THERE)
    hashed.clear()
    graph = CodeGraph(path)
    try:
        call(graph)
    finally:
        graph.close()
    assert hashed
    assert set(hashed.values()) == {1}


PAGE = ["lost", "adder", "ghost", "total", "summer", "adder"]


def test_node_fields_equal_the_per_node_helpers(
    graph: CodeGraph, opens: list[tuple[Path, sqlite3.Connection]]
) -> None:
    fields, warnings = requirement_tools.node_fields(graph, PAGE)
    assert [str(path) for path, _ in opens] == [_there(graph)]
    assert list(fields) == ["lost", "adder", "ghost", "total", "summer"]
    assert fields["ghost"] == {"requirements": [], "known_issues": []}
    for node_id, found in fields.items():
        rows, node_warnings = _node_requirements(graph, node_id)
        assert found == {
            "requirements": rows,
            "known_issues": _node_known_issues(graph, node_id),
        }
        assert warnings == node_warnings
    assert [x["id"] for x in fields["adder"]["requirements"]] == ["RULE-1", "PEER-1"]
    assert [x["id"] for x in fields["adder"]["known_issues"]] == ["KI-1", "KI-2"]
    assert len(warnings) == 1


def test_node_fields_hash_each_local_file_once(
    tmp_path: Path, hashed: Counter[str], opens: list[tuple[Path, sqlite3.Connection]]
) -> None:
    nodes = [ADDER, _node("both", "add.py", "sum.py")]
    _write_sources(tmp_path / "here", nodes)
    _build(
        tmp_path,
        "there",
        [REMOTE],
        requirements=[
            _requirement(
                "PEER-1",
                _link(f"{HERE}#adder", fingerprint=STALE),
                _link(f"{HERE}#both", fingerprint=STALE),
            )
        ],
    )
    rules = [
        _requirement(
            f"RULE-{i}",
            _link("adder", fingerprint=STALE),
            _link("both", fingerprint=STALE),
        )
        for i in (1, 2)
    ]
    path = _build(
        tmp_path,
        "here",
        nodes,
        requirements=rules,
        known_issues=[_issue("KI-1", "adder")],
        peers=THERE,
    )
    hashed.clear()
    graph = CodeGraph(path)
    try:
        fields, warnings = requirement_tools.node_fields(graph, ["adder", "both"])
    finally:
        graph.close()
    assert [len(x["requirements"]) for x in fields.values()] == [3, 3]
    assert warnings == []
    assert len(opens) == 1
    assert sorted(hashed.values()) == [1, 1]


def test_node_fields_of_no_ids_open_no_peer(
    graph: CodeGraph, opens: list[tuple[Path, sqlite3.Connection]]
) -> None:
    assert requirement_tools.node_fields(graph, []) == ({}, [])
    assert opens == []


SOURCE_BASE_CALLS = [
    lambda g, **kw: requirement_tools.kg_requirement(g, "RULE-1", **kw),
    lambda g, **kw: requirement_tools.kg_requirements_for(g, "adder", **kw),
    lambda g, **kw: requirement_tools.kg_known_issues(g, **kw),
    lambda g, **kw: _node_requirements(g, "adder", **kw),
    lambda g, **kw: _node_known_issues(g, "adder", **kw),
    lambda g, **kw: requirement_tools.node_fields(g, ["adder", "lost"], **kw),
    lambda g, **kw: requirement_tools.requirement_stats(g, **kw),
    lambda g, **kw: requirement_tools.requirement_issues(g, **kw),
]


@pytest.mark.parametrize("call", SOURCE_BASE_CALLS)
def test_a_given_source_base_is_not_resolved_again(
    graph: CodeGraph, call: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = graph.path.parent.parent
    expected = call(graph, repo_root=str(root))
    real = coverage.resolve_source_base

    def peers_only(graph_dir: Path, *args: Any) -> Path | None:
        if graph_dir == graph.path.parent:
            raise AssertionError("the local source base was resolved again")
        return real(graph_dir, *args)

    monkeypatch.setattr(coverage, "resolve_source_base", peers_only)
    assert call(graph, source_base=root) == expected


def test_a_source_base_of_none_means_no_source_tree(
    graph: CodeGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object) -> Path:
        raise AssertionError("a source base was resolved")

    monkeypatch.setattr(coverage, "resolve_source_base", refuse)
    issues = _node_known_issues(graph, "adder", source_base=None)
    assert [x["state"] for x in issues] == ["unchecked", "unverifiable"]


def test_the_given_source_base_is_the_one_read(graph: CodeGraph, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    rows, _ = _node_requirements(graph, "adder", source_base=empty)
    assert rows[0]["state"] == "unverifiable"
    issues = _node_known_issues(graph, "adder", source_base=empty)
    assert [x["state"] for x in issues] == ["unchecked", "unverifiable"]


def test_the_module_uses_no_private_name_of_another_module() -> None:
    tree = ast.parse(Path(requirement_tools.__file__).read_text(encoding="utf-8"))
    imports = [x for x in ast.walk(tree) if isinstance(x, (ast.Import, ast.ImportFrom))]
    names = {alias.asname or alias.name for node in imports for alias in node.names}
    assert [name for name in names if name.startswith("_")] == []
    reached = [
        f"{x.value.id}.{x.attr}"
        for x in ast.walk(tree)
        if isinstance(x, ast.Attribute)
        and isinstance(x.value, ast.Name)
        and x.value.id in names
        and x.attr.startswith("_")
    ]
    assert reached == []


def test_search_and_overlaps_do_not_follow_peers(
    graph: CodeGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a peer set was built")

    monkeypatch.setattr(requirement_peers, "PeerSet", refused)
    assert requirement_tools.search_requirements(graph, "total")
    assert "requirement_pairs" in requirement_tools.kg_overlaps(graph)


def test_given_digests_are_used_without_hashing_again(
    graph: CodeGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tools._resolve_source_base(graph, None)
    assert base is not None
    digests = staleness.digest_tree(graph.anchor_paths(), base)
    issues = requirement_tools.requirement_issues(graph, source_base=base)
    stats = requirement_tools.requirement_stats(graph, source_base=base)

    real = staleness.digest_tree

    def hashed(paths: Any, root: Path) -> dict[str, str]:
        assert root != base, "a file of this graph was hashed again"
        return real(paths, root)

    monkeypatch.setattr(staleness, "digest_tree", hashed)
    assert requirement_tools.requirement_issues(graph, source_base=base, digests=digests) == issues
    assert requirement_tools.requirement_stats(graph, source_base=base, digests=digests) == stats


def test_no_call_changes_a_graph(graph: CodeGraph) -> None:
    peer = Path(_there(graph))
    before = (graph.path.read_bytes(), peer.read_bytes())
    requirement_tools.kg_requirement(graph, "RULE-2")
    requirement_tools.requirement_stats(graph)
    requirement_tools.requirement_issues(graph)
    requirement_tools.kg_overlaps(graph)
    requirement_tools.search_requirements(graph, "total")
    assert (graph.path.read_bytes(), peer.read_bytes()) == before



def test_old_graphs_give_empty_tool_results(old_graph: CodeGraph) -> None:
    unknown = requirement_tools.kg_requirement(old_graph, "RULE-1")
    assert (unknown["found"], unknown["similar"]) == (False, [])
    assert requirement_tools.kg_overlaps(old_graph) == {
        "threshold": 0.4,
        "requirement_pairs": [],
        "duplicate_implementations": [],
    }
    assert requirement_tools.kg_known_issues(old_graph) == {"known_issues": []}
    assert requirement_tools.kg_known_issues(old_graph, "adder") == {"known_issues": []}


def test_old_graphs_give_empty_helper_results(
    old_graph: CodeGraph, opens: list[tuple[Path, sqlite3.Connection]]
) -> None:
    assert _node_known_issues(old_graph, "adder") == []
    assert requirement_tools.search_requirements(old_graph, "total") == []
    assert requirement_tools.requirement_issues(old_graph) == []
    assert _node_requirements(old_graph, "summer") == ([], [])
    assert requirement_tools.node_fields(old_graph, ["summer"]) == (
        {"summer": {"requirements": [], "known_issues": []}},
        [],
    )
    stats = requirement_tools.requirement_stats(old_graph, changed_node_ids={"summer"})
    assert stats == {**ZERO_STATS, "nodes_serving": 1, "changed_nodes_serving_none": 1}
    assert [peer for peer, _ in opens] == [Path(_there(old_graph))] * 4


def test_old_graphs_read_the_requirements_of_their_peers(old_graph: CodeGraph) -> None:
    there = _there(old_graph)
    served = requirement_tools.kg_requirements_for(old_graph, "adder")
    assert served["warnings"] == []
    assert [(r["id"], r["node"], r["graph"]) for r in served["requirements"]] == [
        ("PEER-1", "adder", there)
    ]
    rows, warnings = _node_requirements(old_graph, "adder")
    assert (warnings, [r["id"] for r in rows]) == ([], ["PEER-1"])
    fields, _ = requirement_tools.node_fields(old_graph, ["adder", "summer"])
    assert [r["id"] for r in fields["adder"]["requirements"]] == ["PEER-1"]
    assert fields["summer"]["requirements"] == []
    by_path = requirement_tools.kg_requirements_for(old_graph, "add.py")
    assert [r["id"] for r in by_path["requirements"]] == ["PEER-1"]
    stats = requirement_tools.requirement_stats(old_graph, changed_node_ids={"adder"})
    assert (stats["nodes_serving"], stats["changed_nodes_serving_none"]) == (1, 0)
    assert stats["total"] == 0


def test_a_v5_graph_without_rows_gives_zero_stats(tmp_path: Path) -> None:
    path = _build(tmp_path, "here", [replace(ADDER)])
    graph = CodeGraph(path)
    try:
        assert requirement_tools.requirement_stats(graph) == ZERO_STATS
        assert requirement_tools.requirement_issues(graph) == []
    finally:
        graph.close()
