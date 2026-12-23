"""Requirement and known-issue rows through export and build (SCHEMA.md §14.9)."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import build as build_cli
from codebase_kg import cli, codec, export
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

SHA_A = "0123456789abcdef" * 4
SHA_B = "fedcba9876543210" * 4
PEER = "../../cartographer/knowledge/code_graph.db#tests_pathreplay"
ROW_TABLES = {"requirement", "requirement_link", "requirement_fts", "known_issue"}
ROW_QUERIES = {
    "requirement": (
        "SELECT id, title, requirement, acceptance, why, status, gap, origin, section"
        " FROM requirement ORDER BY id"
    ),
    "requirement_link": (
        "SELECT req_id, kind, node_id, target, fingerprint, cleared_reason"
        " FROM requirement_link ORDER BY req_id, kind, coalesce(node_id, target)"
    ),
    "requirement_fts": "SELECT req_id, text FROM requirement_fts ORDER BY req_id",
    "known_issue": (
        "SELECT id, node_id, symptom, workaround, url, fingerprint, checked_reason"
        " FROM known_issue ORDER BY id"
    ),
}

# Links are listed out of export order on purpose, so the tests cover the sorting.
REQUIREMENTS = [
    Requirement(
        id="sync.retry_1",
        title="Uploads retry after a lost connection",
        requirement="The upload queue retries each item until the server accepts it.",
        origin="inferred",
        status="done",
    ),
    Requirement(
        id="RULE-1",
        title="Recovery keeps the app’s data in every path",
        requirement=(
            "A run that loses its place returns by Back — never by a reset.\n"
            "  `QuartzUploadWorker` keeps its queue → \"as is\".\tRésumé \U0001f600"
        ),
        origin="stated",
        acceptance="test_replay.py::test_a_relaunch_keeps_the_data\n",
        why="A reset deletes drafts.",
        status="partial",
        gap="The replay path has no test.",
        section="Recovery",
        links=[
            RequirementLink(
                kind="tested-by", target=PEER, fingerprint=SHA_B,
                cleared_reason="read the peer test ✓",
            ),
            RequirementLink(
                kind="tested-by", node_id="saved",
                cleared_reason="requirement text differs",
            ),
            RequirementLink(
                kind="implemented-by", node_id="saved",
                fingerprint=SHA_B, cleared_reason="read Saved.kt",
            ),
            RequirementLink(kind="implemented-by", target="screens.db#recovery"),
            RequirementLink(
                kind="implemented-by", node_id="feed", fingerprint=SHA_A,
                cleared_reason="pytest run:\n  3 passed",
            ),
        ],
    ),
    Requirement(
        id="RULE-2",
        title="The feed lists the newest article first",
        requirement="The feed sorts articles by publication time, newest first.",
        origin="stated",
    ),
]

KNOWN_ISSUES = [
    KnownIssue(
        id="KI-2", node_id="feed",
        symptom="Two articles with one timestamp swap places on refresh.",
        checked_reason="the files differ from the checked ones",
    ),
    KnownIssue(
        id="KI-1", node_id="saved",
        symptom="A saved article loses its image offline.\nThe title stays.",
        workaround="Open it once while online — the cache holds it.",
        url="https://example.test/issues/APP-42",
        fingerprint=SHA_A, checked_reason="reproduced on a device ✓",
    ),
]


def _nodes() -> list[Node]:
    return [
        Node(
            id="feed", kind="Domain", description="Ranks the feed.",
            anchors=[Anchor("src/Feed.kt", "Feed")], edges=["saved"],
        ),
        Node(
            id="saved", kind="Entity", description="A saved article.",
            anchors=[Anchor("src/Saved.kt", "Saved")],
        ),
    ]


def _sorted_links(req: Requirement) -> Requirement:
    links = sorted(req.links, key=lambda x: (x.kind, x.node_id or x.target or ""))
    return dataclasses.replace(req, links=links)


EXPECTED_REQUIREMENTS = [_sorted_links(r) for r in sorted(REQUIREMENTS, key=lambda r: r.id)]
EXPECTED_KNOWN_ISSUES = sorted(KNOWN_ISSUES, key=lambda k: k.id)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "Feed.kt").write_text("class Feed\n", encoding="utf-8")
    (tmp_path / "src" / "Saved.kt").write_text("class Saved\n", encoding="utf-8")
    (tmp_path / "knowledge").mkdir()
    return tmp_path


def _build(repo: Path, name: str = "code_graph.db", **kwargs: Any) -> Path:
    path = repo / "knowledge" / name
    build(
        path, Meta(codebase="x", root="", generated="2026-09-20"), _nodes(),
        source_root=repo, **kwargs,
    )
    return path


@pytest.fixture
def db(repo: Path) -> Path:
    return _build(repo, requirements=REQUIREMENTS, known_issues=KNOWN_ISSUES)


def _export(db: Path, *args: str) -> bytes:
    out = db.with_suffix(".json")
    assert export.main([str(db), "-o", str(out), *args]) == 0
    return out.read_bytes()


def _rebuild(exported: bytes, target: Path, **kwargs: Any) -> Path:
    decoded = codec.decode(json.loads(exported))
    build(
        target, decoded.meta, decoded.nodes, sources=decoded.sources,
        requirements=decoded.requirements, known_issues=decoded.known_issues, **kwargs,
    )
    return target


def _rows(db: Path) -> dict[str, list[tuple[Any, ...]]]:
    conn = sqlite3.connect(db)
    conn.text_factory = bytes
    try:
        return {name: conn.execute(sql).fetchall() for name, sql in ROW_QUERIES.items()}
    finally:
        conn.close()


def _tables(db: Path) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


def _script(db: Path, script: str) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.executescript(script)
    finally:
        conn.close()


def _fingerprints(db: Path) -> list[tuple[str, str | None, str]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT req_id || ' ' || kind || ' ' || coalesce(node_id, target),"
            " fingerprint, cleared_reason FROM requirement_link"
            " UNION ALL SELECT id, fingerprint, checked_reason FROM known_issue"
            " ORDER BY 1"
        ).fetchall()
    finally:
        conn.close()


# --- the round trip ----------------------------------------------------------
def test_two_exports_are_byte_identical_and_every_row_survives(db: Path, repo: Path) -> None:
    first = _export(db)
    rebuilt = _rebuild(first, repo / "knowledge" / "rebuilt.db")
    second = _export(rebuilt)

    assert second == first
    original = _rows(db)
    assert [len(original[t]) for t in ROW_QUERIES] == [3, 5, 3, 2]
    assert _rows(rebuilt) == original


def test_the_export_decodes_to_the_rows_that_were_built(db: Path) -> None:
    decoded = codec.decode(json.loads(_export(db)))

    assert decoded.requirements == EXPECTED_REQUIREMENTS
    assert decoded.known_issues == EXPECTED_KNOWN_ISSUES


def test_a_build_of_an_unedited_export_reproduces_the_file(db: Path, repo: Path) -> None:
    rebuilt = _rebuild(_export(db), repo / "knowledge" / "rebuilt.db")

    assert rebuilt.read_bytes() == db.read_bytes()


def test_the_export_uses_the_authoring_shape(db: Path) -> None:
    doc = json.loads(_export(db))

    assert [r["id"] for r in doc["requirements"]] == ["RULE-1", "RULE-2", "sync.retry_1"]
    links = doc["requirements"][0]["links"]
    assert [(x["kind"], x.get("node"), x.get("target")) for x in links] == [
        ("implemented-by", "feed", None),
        ("implemented-by", "saved", None),
        ("implemented-by", None, "screens.db#recovery"),
        ("tested-by", None, PEER),
        ("tested-by", "saved", None),
    ]
    assert all(("node" in x) != ("target" in x) for x in links)
    assert [x.get("fingerprint") for x in links] == [SHA_A, SHA_B, None, SHA_B, None]
    assert links[0]["cleared_reason"] == "pytest run:\n  3 passed"
    assert [(k["id"], k["node"]) for k in doc["known_issues"]] == [
        ("KI-1", "saved"), ("KI-2", "feed"),
    ]
    assert doc["known_issues"][0]["fingerprint"] == SHA_A
    assert doc["known_issues"][1]["checked_reason"] == "the files differ from the checked ones"


def test_link_order_does_not_depend_on_row_order(db: Path) -> None:
    first = _export(db)
    columns = "req_id, kind, node_id, target, fingerprint, cleared_reason"
    _script(
        db,
        f"CREATE TEMP TABLE held AS SELECT {columns} FROM requirement_link;"
        " DELETE FROM requirement_link;"
        f" INSERT INTO requirement_link ({columns}) SELECT {columns} FROM held"
        " ORDER BY req_id DESC, kind DESC, coalesce(node_id, target) DESC;",
    )

    assert _export(db) == first


def test_stdout_carries_the_same_bytes_as_the_out_file(
    db: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    written = _export(db)
    capsysbinary.readouterr()

    assert export.main([str(db)]) == 0
    assert capsysbinary.readouterr().out == written


def test_an_id_subset_still_carries_every_row(db: Path) -> None:
    full = json.loads(_export(db))
    subset = json.loads(_export(db, "--ids", "saved"))

    assert [n["id"] for n in subset["nodes"]] == ["saved"]
    assert subset["requirements"] == full["requirements"]
    assert subset["known_issues"] == full["known_issues"]


@pytest.mark.parametrize(
    ("rows", "present", "absent"),
    [
        ({"requirements": REQUIREMENTS}, "requirements", "known_issues"),
        (
            {"known_issues": KNOWN_ISSUES}, "known_issues", "requirements",
        ),
    ],
)
def test_an_empty_table_adds_no_key(
    repo: Path, rows: dict[str, Any], present: str, absent: str
) -> None:
    doc = json.loads(_export(_build(repo, **rows)))

    assert present in doc
    assert absent not in doc


@pytest.mark.parametrize(
    ("drop", "present", "absent"),
    [
        (
            "DROP TABLE requirement_fts; DROP TABLE requirement_link; DROP TABLE requirement;",
            "known_issues", "requirements",
        ),
        ("DROP TABLE known_issue;", "requirements", "known_issues"),
    ],
)
def test_each_table_is_probed_on_its_own(db: Path, drop: str, present: str, absent: str) -> None:
    _script(db, drop)

    doc = json.loads(_export(db))

    assert present in doc
    assert absent not in doc


# --- fingerprints ------------------------------------------------------------
def test_a_rebuild_never_writes_a_fingerprint(db: Path, repo: Path) -> None:
    before = _fingerprints(db)
    assert {f for _, f, _ in before} == {None, SHA_A, SHA_B}
    (repo / "src" / "Feed.kt").write_text("class Feed { fun rank() = 0 }\n", encoding="utf-8")

    first = _rebuild(
        _export(db), repo / "knowledge" / "first.db", source_root=repo, rebaseline=True
    )
    second = _rebuild(
        _export(first), repo / "knowledge" / "second.db", source_root=repo, rebaseline=True
    )

    assert _fingerprints(first) == before
    assert _fingerprints(second) == before


# --- older graphs ------------------------------------------------------------
@pytest.mark.parametrize("version", [3, 4])
def test_an_older_graph_exports_as_before(repo: Path, version: int) -> None:
    old = _build(repo, version=version)
    stored = old.read_bytes()
    graph = CodeGraph(old)
    try:
        doc = codec.to_dict(graph.meta, graph.all_nodes(), graph.sources())
    finally:
        graph.close()

    exported = _export(old)

    assert exported == (cli.dumps(doc, indent=2) + "\n").encode("utf-8")
    assert not {"requirements", "known_issues"} & json.loads(exported).keys()
    assert old.read_bytes() == stored
    assert not ROW_TABLES & _tables(old)


def test_a_v5_graph_without_rows_exports_no_row_keys(repo: Path) -> None:
    empty = _build(repo)
    assert ROW_TABLES <= _tables(empty)

    doc = json.loads(_export(empty))

    assert not {"requirements", "known_issues"} & doc.keys()


# --- search ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("match", "expected"),
    [
        ('"recovery" AND "keeps"', ["RULE-1"]),
        ('"quartz" AND "upload" AND "worker"', ["RULE-1"]),
        ('"quartzuploadworker"', ["RULE-1"]),
        ('"newest"', ["RULE-2"]),
        ('"relaunch"', ["RULE-1"]),
    ],
)
def test_requirement_search_matches_after_a_round_trip(
    db: Path, repo: Path, match: str, expected: list[str]
) -> None:
    rebuilt = _rebuild(_export(db), repo / "knowledge" / "rebuilt.db")
    conn = sqlite3.connect(rebuilt)
    try:
        found = conn.execute(
            "SELECT req_id FROM requirement_fts WHERE requirement_fts MATCH ? ORDER BY req_id",
            (match,),
        ).fetchall()
    finally:
        conn.close()

    assert [r[0] for r in found] == expected


# --- errors ------------------------------------------------------------------
def _assert_refused(db: Path, capsys: pytest.CaptureFixture[str], *expected: str) -> None:
    out = db.with_suffix(".json")
    capsys.readouterr()

    assert export.main([str(db), "-o", str(out)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot export" in captured.err
    for text in expected:
        assert text in captured.err
    assert not out.exists()


def test_a_missing_link_table_is_reported(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _script(db, "DROP TABLE requirement_link;")

    _assert_refused(db, capsys, "requirement_link")


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        ("UPDATE requirement SET status = 'abandoned' WHERE id = 'RULE-2'", "abandoned"),
        ("UPDATE requirement_link SET kind = 'mentions' WHERE node_id = 'feed'", "mentions"),
        ("UPDATE known_issue SET symptom = '' WHERE id = 'KI-2'", "KI-2"),
    ],
)
def test_a_row_the_model_refuses_is_reported(
    db: Path, capsys: pytest.CaptureFixture[str], update: str, expected: str
) -> None:
    _script(db, f"PRAGMA ignore_check_constraints = ON; {update};")

    _assert_refused(db, capsys, expected)


def test_text_that_is_not_utf8_is_reported(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _script(db, "UPDATE known_issue SET symptom = CAST(x'ff' AS TEXT) WHERE id = 'KI-1';")

    _assert_refused(db, capsys, "symptom")


def test_an_out_path_that_cannot_be_written_is_reported(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = db.parent / "absent" / "graph.json"

    assert export.main([str(db), "-o", str(out)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot write" in captured.err
    assert not out.exists()


def test_an_unexpected_error_is_reported_with_its_type(
    db: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("encoder failed")

    monkeypatch.setattr(export.codec, "to_dict", fail)

    _assert_refused(db, capsys, "RuntimeError", "encoder failed")


def test_a_second_build_from_one_edited_export_writes(db: Path, tmp_path: Path) -> None:
    doc_path = tmp_path / "export.json"
    doc = json.loads(_export(db))
    doc["codebase"] = "edited"
    doc_path.write_text(json.dumps(doc), encoding="utf-8")

    assert build_cli.main([str(doc_path), "-o", str(db)]) == 0
    assert build_cli.main([str(doc_path), "-o", str(db)]) == 0
