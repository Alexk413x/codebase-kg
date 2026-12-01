"""The writer's guarantees: validation, atomicity, determinism.

The schema-level constraints these lean on are covered in test_schema.py; here
the concern is that the writer surfaces violations as named errors and never
leaves a half-written artifact behind.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from codebase_kg import writer
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Reference,
    Requirement,
    RequirementLink,
)
from codebase_kg.schema import APPLICATION_ID, SCHEMA_VERSION
from codebase_kg.writer import (
    BuildError,
    build,
    insert_known_issues,
    insert_requirements,
    requirement_fts_text,
)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _nodes() -> list[Node]:
    return [
        Node(id="a", kind="K", description="First.", edges=["b"],
             anchors=[Anchor("src/A.kt", "A")]),
        Node(id="b", kind="K", description="Second."),
    ]


# --- happy path --------------------------------------------------------------
def test_build_reports_counts(tmp_path: Path, sample_meta: Meta) -> None:
    r = build(tmp_path / "g.db", sample_meta, _nodes())
    assert (r.nodes, r.edges, r.anchors) == (2, 1, 1)
    assert r.dropped_edges == []


def test_build_stamps_schema_version_and_application_id(
    tmp_path: Path, sample_meta: Meta
) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes())
    conn = sqlite3.connect(db)
    try:
        version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        app_id = conn.execute("PRAGMA application_id").fetchone()
    finally:
        conn.close()
    assert int(version[0]) == SCHEMA_VERSION
    assert app_id[0] == APPLICATION_ID


def test_build_skips_empty_meta_values(tmp_path: Path) -> None:
    build(tmp_path / "g.db", Meta(codebase="x", root="src", generated="2026-07-30"), _nodes())
    conn = sqlite3.connect(tmp_path / "g.db")
    try:
        keys = {r[0] for r in conn.execute("SELECT key FROM meta")}
    finally:
        conn.close()
    assert "language" not in keys and "counterpart" not in keys


# --- determinism -------------------------------------------------------------
def test_rebuild_of_identical_input_is_byte_identical(
    tmp_path: Path, sample_meta: Meta
) -> None:
    # Keeps an unchanged regeneration out of the git diff entirely, and lets a
    # caller compare hashes to ask whether the committed artifact is current.
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes())
    first = _sha(db)
    build(db, sample_meta, _nodes())
    assert _sha(db) == first


def test_input_order_does_not_change_the_file(tmp_path: Path, sample_meta: Meta) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    build(a, sample_meta, _nodes())
    build(b, sample_meta, list(reversed(_nodes())))
    assert _sha(a) == _sha(b)


def test_changed_input_changes_the_file(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes())
    first = _sha(db)
    changed = _nodes()
    changed[0].description = "First, revised."
    build(db, sample_meta, changed)
    assert _sha(db) != first


# --- validation --------------------------------------------------------------
def test_duplicate_ids_rejected(tmp_path: Path, sample_meta: Meta) -> None:
    dupes = [Node(id="a", kind="K"), Node(id="a", kind="K")]
    with pytest.raises(BuildError, match="duplicate node ids: a"):
        build(tmp_path / "g.db", sample_meta, dupes)


def test_dangling_edge_rejected_by_default(tmp_path: Path, sample_meta: Meta) -> None:
    with pytest.raises(BuildError, match="dangling edge to 'ghost'"):
        build(tmp_path / "g.db", sample_meta, [Node(id="a", kind="K", edges=["ghost"])])


def test_dangling_edge_dropped_and_reported_under_drop_policy(
    tmp_path: Path, sample_meta: Meta
) -> None:
    r = build(
        tmp_path / "g.db", sample_meta, [Node(id="a", kind="K", edges=["ghost"])],
        dangling="drop",
    )
    assert r.dropped_edges == [("a", "ghost")] and r.edges == 0


def test_bad_description_names_the_node(tmp_path: Path, sample_meta: Meta) -> None:
    bad = [Node(id="a", kind="K", description="Wires it up (ACME-1).")]
    with pytest.raises(BuildError, match="node 'a'.*ticket refs"):
        build(tmp_path / "g.db", sample_meta, bad)


def test_missing_kind_rejected(tmp_path: Path, sample_meta: Meta) -> None:
    with pytest.raises(BuildError, match="node 'a'.*no kind"):
        build(tmp_path / "g.db", sample_meta, [Node(id="a", kind="  ")])


@pytest.mark.parametrize(
    "node, expect",
    [
        (Node(id="a", kind="K", parity="matched"), "requires a counterpart"),
        (Node(id="a", kind="K", parity="divergent", counterpart="../p.db#x"),
         "requires a divergence line"),
        (Node(id="a", kind="K", parity="ios-only", counterpart="../p.db#x"),
         "must not have a counterpart"),
        (Node(id="a", kind="K", counterpart="../p.db#x"), "counterpart set with no parity"),
        (Node(id="a", kind="K", parity="nonsense"), "unrecognized parity"),
        (Node(id="a", kind="K", anchors=[Anchor("x.kt", "42")]), "line number"),
    ],
)
def test_parity_and_anchor_contract_is_named_not_a_raw_check(
    tmp_path: Path, sample_meta: Meta, node: Node, expect: str
) -> None:
    # These used to reach SQLite and surface as a bare IntegrityError naming a
    # CHECK expression, with no indication of which node was at fault.
    with pytest.raises(BuildError, match=f"node 'a'.*{expect}"):
        build(tmp_path / "g.db", sample_meta, [node])


def test_empty_id_rejected(tmp_path: Path, sample_meta: Meta) -> None:
    with pytest.raises(BuildError, match="empty id"):
        build(tmp_path / "g.db", sample_meta, [Node(id="", kind="K")])


def test_self_edge_is_stored(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    r = build(db, sample_meta, [Node(id="a", kind="K", edges=["a"])])
    assert r.edges == 1
    assert r.dropped_edges == []
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT src, dst FROM edge").fetchall() == [("a", "a")]
    finally:
        conn.close()


def test_duplicate_edges_collapse(tmp_path: Path, sample_meta: Meta) -> None:
    nodes = [Node(id="a", kind="K", edges=["b", "b"]), Node(id="b", kind="K")]
    assert build(tmp_path / "g.db", sample_meta, nodes).edges == 1


# --- atomicity ---------------------------------------------------------------
def test_failed_build_leaves_the_existing_artifact_untouched(
    tmp_path: Path, sample_meta: Meta
) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes())
    before = _sha(db)
    with pytest.raises(BuildError):
        build(db, sample_meta, [Node(id="a", kind="K", edges=["ghost"])])
    assert _sha(db) == before


def test_failed_build_leaves_no_temp_files(tmp_path: Path, sample_meta: Meta) -> None:
    with pytest.raises(BuildError):
        build(tmp_path / "g.db", sample_meta, [Node(id="", kind="K")])
    assert list(tmp_path.iterdir()) == []


def test_build_creates_missing_parent_directory(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "knowledge" / "code_graph.db"
    build(db, sample_meta, _nodes())
    assert db.is_file()


# --- requirements and known issues -------------------------------------------
_PRINT = "0123456789abcdef" * 4
_REASON = "Read FeedRanker.rank on 2026-01-02;\r\n  suite passed ✓ (ACME-9)."
_PEER_TARGET = "../../peer/knowledge/code_graph.db#tests_feed"
_REQUIREMENT_NAMES = {
    "requirement", "requirement_link", "requirement_fts",
    "requirement_link_key", "requirement_link_node", "requirement_link_target",
}
_KNOWN_ISSUE_NAMES = {"known_issue", "known_issue_node"}


def _requirements() -> list[Requirement]:
    return [
        Requirement(
            id="RULE-1",
            title="Ranking keeps freshness order",
            requirement="FeedRanker sorts newer articles first.",
            origin="stated",
            acceptance="The ordering suite passes.",
            why="Readers expect recency.",
            status="partial",
            gap="Ties are unordered.",
            section="Feed",
            links=[
                RequirementLink(
                    kind="implemented-by", node_id="a",
                    fingerprint=_PRINT, cleared_reason=_REASON,
                ),
                RequirementLink(kind="tested-by", target=_PEER_TARGET),
            ],
        ),
        Requirement(
            id="RULE-2",
            title="Bookmarks persist",
            requirement="A saved bookmark survives a restart.",
            origin="inferred",
            links=[RequirementLink(kind="implemented-by", node_id="b")],
        ),
    ]


def _known_issues() -> list[KnownIssue]:
    return [
        KnownIssue(
            id="ISSUE-1", node_id="a", symptom="Ties flicker between refreshes.",
            workaround="Sort by id as well.", url="https://example.test/ACME-7",
            fingerprint=_PRINT, checked_reason=_REASON,
        ),
        KnownIssue(id="ISSUE-2", node_id="b", symptom="A large bookmark list scrolls slowly."),
    ]


def _rows(db: Path, sql: str, args: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _schema_names(db: Path) -> set[object]:
    return {r[0] for r in _rows(db, "SELECT name FROM sqlite_master")}


def _stamp(db: Path) -> object:
    return _rows(db, "SELECT value FROM meta WHERE key = 'schema_version'")[0][0]


def _matches(db: Path, query: str) -> list[object]:
    return [
        r[0]
        for r in _rows(
            db,
            "SELECT req_id FROM requirement_fts WHERE requirement_fts MATCH ? ORDER BY req_id",
            (query,),
        )
    ]


def _assert_refused_untouched(
    tmp_path: Path, meta: Meta, match: str, **kwargs: object
) -> None:
    db = tmp_path / "g.db"
    build(db, meta, _nodes())
    before = _sha(db)
    with pytest.raises(BuildError, match=match):
        build(db, meta, _nodes(), **kwargs)  # type: ignore[arg-type]
    assert _sha(db) == before
    assert list(tmp_path.iterdir()) == [db]


def test_build_writes_requirement_rows(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes(), requirements=_requirements())
    assert _rows(
        db,
        "SELECT id, title, requirement, acceptance, why, status, gap, origin, section"
        " FROM requirement ORDER BY id",
    ) == [
        (
            "RULE-1", "Ranking keeps freshness order", "FeedRanker sorts newer articles first.",
            "The ordering suite passes.", "Readers expect recency.", "partial",
            "Ties are unordered.", "stated", "Feed",
        ),
        (
            "RULE-2", "Bookmarks persist", "A saved bookmark survives a restart.",
            "", "", "planned", "", "inferred", "",
        ),
    ]


def test_build_writes_both_link_forms_and_keeps_fingerprints(
    tmp_path: Path, sample_meta: Meta
) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes(), requirements=_requirements())
    assert _rows(
        db,
        "SELECT req_id, kind, node_id, target, fingerprint, cleared_reason"
        " FROM requirement_link ORDER BY req_id, kind",
    ) == [
        ("RULE-1", "implemented-by", "a", None, _PRINT, _REASON),
        ("RULE-1", "tested-by", None, _PEER_TARGET, None, ""),
        ("RULE-2", "implemented-by", "b", None, None, ""),
    ]


def test_build_writes_known_issue_rows_unchanged(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes(), known_issues=_known_issues())
    assert _rows(
        db,
        "SELECT id, node_id, symptom, workaround, url, fingerprint, checked_reason"
        " FROM known_issue ORDER BY id",
    ) == [
        (
            "ISSUE-1", "a", "Ties flicker between refreshes.", "Sort by id as well.",
            "https://example.test/ACME-7", _PRINT, _REASON,
        ),
        ("ISSUE-2", "b", "A large bookmark list scrolls slowly.", "", "", None, ""),
    ]


def test_build_with_a_source_tree_never_computes_a_fingerprint(
    tmp_path: Path, sample_meta: Meta
) -> None:
    source = tmp_path / "tree" / "src" / "A.kt"
    source.parent.mkdir(parents=True)
    source.write_text("class A\n", encoding="utf-8")
    db = tmp_path / "g.db"
    report = build(
        db, sample_meta, _nodes(), source_root=tmp_path / "tree", rebaseline=True,
        requirements=_requirements(), known_issues=_known_issues(),
    )
    assert report.hashed == 1
    assert _rows(
        db, "SELECT fingerprint FROM requirement_link WHERE req_id = 'RULE-2'"
    ) == [(None,)]
    assert _rows(db, "SELECT fingerprint FROM known_issue WHERE id = 'ISSUE-2'") == [(None,)]
    assert _rows(
        db, "SELECT fingerprint FROM requirement_link WHERE fingerprint IS NOT NULL"
    ) == [(_PRINT,)]


def test_requirement_build_accepts_generators(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    build(
        db, sample_meta, _nodes(),
        requirements=(r for r in _requirements()),
        known_issues=(k for k in _known_issues()),
    )
    assert _rows(db, "SELECT count(*) FROM requirement") == [(2,)]
    assert _rows(db, "SELECT count(*) FROM requirement_link") == [(3,)]
    assert _rows(db, "SELECT count(*) FROM known_issue") == [(2,)]


def test_requirement_input_order_does_not_change_the_file(
    tmp_path: Path, sample_meta: Meta
) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    build(a, sample_meta, _nodes(), requirements=_requirements(), known_issues=_known_issues())
    shuffled = [replace(r, links=r.links[::-1]) for r in reversed(_requirements())]
    build(
        b, sample_meta, _nodes(), requirements=shuffled,
        known_issues=list(reversed(_known_issues())),
    )
    assert _sha(a) == _sha(b)


# --- requirement search ------------------------------------------------------
def test_requirement_fts_has_one_row_per_requirement(
    tmp_path: Path, sample_meta: Meta
) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes(), requirements=_requirements())
    assert _rows(db, "SELECT req_id FROM requirement_fts ORDER BY req_id") == [
        ("RULE-1",), ("RULE-2",),
    ]


@pytest.mark.parametrize(
    "query, expect",
    [
        ("freshness", ["RULE-1"]),
        ("feed", ["RULE-1"]),
        ("ranker", ["RULE-1"]),
        ("feedranker", ["RULE-1"]),
        ('"RULE-2"', ["RULE-2"]),
        ("restart", ["RULE-2"]),
        ("suite", ["RULE-1"]),
        ("recency", []),
    ],
)
def test_requirement_fts_finds_by_indexed_text(
    tmp_path: Path, sample_meta: Meta, query: str, expect: list[str]
) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes(), requirements=_requirements())
    assert _matches(db, query) == expect


def test_requirement_fts_text_covers_id_title_rule_and_acceptance() -> None:
    text = requirement_fts_text(
        Requirement(
            id="RULE-9", title="QuartzUploadWorker retries", requirement="Retry the HTTPSUpload.",
            origin="stated", acceptance="RetryPolicyTest passes.", why="Zebra.",
            gap="Giraffe.", status="partial", section="Okapi",
        )
    )
    words = text.split()
    for word in ("RULE-9", "Quartz", "Upload", "Worker", "HTTPS", "Retry", "Policy", "Test"):
        assert word in words
    assert not {"Zebra.", "Giraffe.", "Okapi"} & set(words)


def test_requirement_fts_text_skips_empty_acceptance() -> None:
    text = requirement_fts_text(
        Requirement(id="R1", title="One", requirement="Two", origin="stated")
    )
    assert text == "R1 One Two"


# --- shared insert helpers ---------------------------------------------------
def test_insert_helpers_write_into_an_open_graph(tmp_path: Path, sample_meta: Meta) -> None:
    built, patched = tmp_path / "built.db", tmp_path / "patched.db"
    build(built, sample_meta, _nodes(), requirements=_requirements(), known_issues=_known_issues())
    build(patched, sample_meta, _nodes())
    conn = sqlite3.connect(patched)
    try:
        with conn:
            insert_requirements(conn, (r for r in _requirements()))
            insert_known_issues(conn, (k for k in _known_issues()))
    finally:
        conn.close()
    for sql in (
        "SELECT * FROM requirement ORDER BY id",
        "SELECT * FROM requirement_link ORDER BY req_id, kind",
        "SELECT * FROM requirement_fts ORDER BY req_id",
        "SELECT * FROM known_issue ORDER BY id",
    ):
        assert _rows(patched, sql) == _rows(built, sql)


# --- schema shapes -----------------------------------------------------------
@pytest.mark.parametrize(
    "kwargs, stamp, has_reference, has_rows",
    [
        ({"version": 3}, "3", False, False),
        ({"version": 4}, "4", True, False),
        ({"version": 5}, "5", True, True),
        ({"version": None}, "5", True, True),
        ({}, "5", True, True),
    ],
)
def test_version_selects_the_table_set_and_stamp(
    tmp_path: Path,
    sample_meta: Meta,
    kwargs: dict[str, object],
    stamp: str,
    has_reference: bool,
    has_rows: bool,
) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes(), **kwargs)  # type: ignore[arg-type]
    names = _schema_names(db)
    extra = _REQUIREMENT_NAMES | _KNOWN_ISSUE_NAMES
    assert _stamp(db) == stamp
    assert {"meta", "node", "anchor", "source", "edge", "external_link", "node_fts"} <= names
    assert ("reference" in names) is has_reference
    if has_rows:
        assert extra <= names
    else:
        assert not extra & names


@pytest.mark.parametrize("version", [0, 2, 6])
def test_unknown_version_refused(tmp_path: Path, sample_meta: Meta, version: int) -> None:
    _assert_refused_untouched(tmp_path, sample_meta, f"version {version}", version=version)


def _referencing_nodes() -> list[Node]:
    return [Node(id="a", kind="K", references=[Reference(url="https://example.test/doc")])]


def test_references_refused_at_v3(tmp_path: Path, sample_meta: Meta) -> None:
    with pytest.raises(BuildError, match="no reference table"):
        build(tmp_path / "g.db", sample_meta, _referencing_nodes(), version=3)
    assert list(tmp_path.iterdir()) == []


def test_references_written_at_v4(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _referencing_nodes(), version=4)
    assert _rows(db, "SELECT node_id, url FROM reference") == [("a", "https://example.test/doc")]


@pytest.mark.parametrize("shape", [{"version": 3}, {"version": 4}])
def test_requirements_refused_for_a_shape_without_their_table(
    tmp_path: Path, sample_meta: Meta, shape: dict[str, object]
) -> None:
    _assert_refused_untouched(
        tmp_path, sample_meta, "no requirement table", requirements=_requirements(), **shape
    )


@pytest.mark.parametrize("shape", [{"version": 3}, {"version": 4}])
def test_known_issues_refused_for_a_shape_without_their_table(
    tmp_path: Path, sample_meta: Meta, shape: dict[str, object]
) -> None:
    _assert_refused_untouched(
        tmp_path, sample_meta, "no known_issue table", known_issues=_known_issues(), **shape
    )


# --- the row kind a refusal names ----------------------------------------------
@pytest.mark.parametrize(
    ("kwargs", "row"),
    [
        ({"nodes": [Node(id="a", kind="K"), Node(id="a", kind="K")]}, "node"),
        ({"nodes": [Node(id="", kind="K")]}, "node"),
        ({"nodes": [Node(id="a", kind="K", edges=["ghost"])]}, "node"),
        ({"requirements": _requirements() * 2}, "requirement"),
        ({"requirements": [_requirements()[0]], "version": 4}, "row"),
        ({"known_issues": _known_issues() * 2}, "known issue"),
        ({"known_issues": [KnownIssue(id="K-1", node_id="ghost", symptom="Hangs.")]}, "known issue"),
    ],
)
def test_a_refusal_carries_the_kind_of_row_at_fault(
    tmp_path: Path, sample_meta: Meta, kwargs: dict[str, object], row: str
) -> None:
    arguments = {"nodes": _nodes(), **kwargs}
    nodes = arguments.pop("nodes")
    with pytest.raises(BuildError) as raised:
        build(tmp_path / "g.db", sample_meta, nodes, **arguments)  # type: ignore[arg-type]
    assert raised.value.row == row


# --- requirement and known-issue validation ----------------------------------
def _rule(requirement_id: str = "RULE-1", **fields: object) -> Requirement:
    values: dict[str, object] = {
        "title": "A rule", "requirement": "The feed is ordered.", "origin": "stated",
    }
    values.update(fields)
    return Requirement(id=requirement_id, **values)  # type: ignore[arg-type]


def test_cleaner_problem_in_requirement_text_refused(
    tmp_path: Path, sample_meta: Meta
) -> None:
    _assert_refused_untouched(
        tmp_path, sample_meta, "requirement 'RULE-1': .*dates",
        requirements=[_rule(requirement="Ordered since 2026-01-02.")],
    )


def test_cleaner_problem_in_known_issue_symptom_refused(
    tmp_path: Path, sample_meta: Meta
) -> None:
    _assert_refused_untouched(
        tmp_path, sample_meta, "known issue 'ISSUE-1': .*ticket refs",
        known_issues=[KnownIssue(id="ISSUE-1", node_id="a", symptom="Fails per ACME-42.")],
    )


def test_ticket_shaped_token_naming_a_requirement_in_the_build_accepted(
    tmp_path: Path, sample_meta: Meta
) -> None:
    db = tmp_path / "g.db"
    build(
        db, sample_meta, _nodes(),
        requirements=[_rule(), _rule("RULE-2", requirement="Holds together with RULE-1.")],
        known_issues=[KnownIssue(id="ISSUE-1", node_id="a", symptom="Breaks RULE-1.")],
    )
    assert _rows(db, "SELECT count(*) FROM requirement") == [(2,)]
    assert _rows(db, "SELECT count(*) FROM known_issue") == [(1,)]


def test_ticket_shaped_token_naming_no_requirement_refused(
    tmp_path: Path, sample_meta: Meta
) -> None:
    _assert_refused_untouched(
        tmp_path, sample_meta, "requirement 'RULE-1': .*RULE-77",
        requirements=[_rule(requirement="Holds together with RULE-77.")],
    )


def test_link_to_an_absent_node_refused(tmp_path: Path, sample_meta: Meta) -> None:
    links = [RequirementLink(kind="implemented-by", node_id="ghost")]
    _assert_refused_untouched(
        tmp_path, sample_meta, "requirement 'RULE-1' links to node 'ghost'",
        requirements=[_rule(links=links)],
    )


def test_known_issue_on_an_absent_node_refused(tmp_path: Path, sample_meta: Meta) -> None:
    _assert_refused_untouched(
        tmp_path, sample_meta, "known issue 'ISSUE-1' names node 'ghost'",
        known_issues=[KnownIssue(id="ISSUE-1", node_id="ghost", symptom="Fails.")],
    )


def test_duplicate_requirement_ids_refused(tmp_path: Path, sample_meta: Meta) -> None:
    _assert_refused_untouched(
        tmp_path, sample_meta, "duplicate requirement ids: RULE-1",
        requirements=[_rule(), _rule(title="Again")],
    )


def test_duplicate_known_issue_ids_refused(tmp_path: Path, sample_meta: Meta) -> None:
    issue = KnownIssue(id="ISSUE-1", node_id="a", symptom="Fails.")
    _assert_refused_untouched(
        tmp_path, sample_meta, "duplicate known issue ids: ISSUE-1",
        known_issues=[issue, issue],
    )


def test_duplicate_node_link_refused_by_name(tmp_path: Path, sample_meta: Meta) -> None:
    link = RequirementLink(kind="implemented-by", node_id="a")
    _assert_refused_untouched(
        tmp_path, sample_meta,
        "requirement 'RULE-1' lists the implemented-by link to 'a' twice",
        requirements=[_rule(links=[link, replace(link, cleared_reason="Read it.")])],
    )


def test_two_spellings_of_one_target_refused(tmp_path: Path, sample_meta: Meta) -> None:
    links = [
        RequirementLink(kind="tested-by", target="code_graph.db#x"),
        RequirementLink(kind="tested-by", target="knowledge\\code_graph.db#x"),
    ]
    _assert_refused_untouched(
        tmp_path, sample_meta, "'code_graph.db#x' twice", requirements=[_rule(links=links)]
    )


def test_one_node_may_both_implement_and_test(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    links = [
        RequirementLink(kind="implemented-by", node_id="a"),
        RequirementLink(kind="tested-by", node_id="a"),
    ]
    build(db, sample_meta, _nodes(), requirements=[_rule(links=links)])
    assert _rows(db, "SELECT count(*) FROM requirement_link") == [(2,)]


def test_link_target_stored_in_canonical_form(tmp_path: Path, sample_meta: Meta) -> None:
    db = tmp_path / "g.db"
    link = RequirementLink(kind="tested-by", target="knowledge\\peer_graph.db#x")
    build(db, sample_meta, _nodes(), requirements=[_rule(links=[link])])
    assert _rows(db, "SELECT target FROM requirement_link") == [("peer_graph.db#x",)]


@pytest.mark.parametrize("target", ["/abs/code_graph.db#x", "C:\\g\\code_graph.db#x", "db#"])
def test_bad_link_target_refused(tmp_path: Path, sample_meta: Meta, target: str) -> None:
    link = RequirementLink(kind="tested-by", target=target)
    _assert_refused_untouched(
        tmp_path, sample_meta, "requirement 'RULE-1': link kind='tested-by'",
        requirements=[_rule(links=[link])],
    )


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("disk I/O error"), OSError("disk full"), RuntimeError("x")]
)
def test_failed_row_write_leaves_the_artifact_and_no_temp_file(
    tmp_path: Path, sample_meta: Meta, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    db = tmp_path / "g.db"
    build(db, sample_meta, _nodes())
    before = _sha(db)

    def fail(conn: sqlite3.Connection, requirements: object) -> None:
        raise error

    monkeypatch.setattr(writer, "insert_requirements", fail)
    with pytest.raises(type(error), match=str(error)):
        build(db, sample_meta, _nodes(), requirements=_requirements())
    assert _sha(db) == before
    assert list(tmp_path.iterdir()) == [db]
