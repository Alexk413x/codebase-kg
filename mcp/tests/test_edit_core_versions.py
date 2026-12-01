"""An edit rebuilds a graph at the schema version it read, keeping its rows."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path

import pytest
from codebase_kg import edit_core, edits, upgrade, writer
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Reference,
    Requirement,
    RequirementLink,
)

REQUIREMENT_TABLES = {"requirement", "requirement_link", "requirement_fts", "known_issue"}

ROW_QUERIES = {
    "requirement": "SELECT * FROM requirement ORDER BY id",
    "requirement_link": (
        "SELECT * FROM requirement_link ORDER BY req_id, kind, coalesce(node_id, target)"
    ),
    "known_issue": "SELECT * FROM known_issue ORDER BY id",
    "requirement_fts": "SELECT req_id, text FROM requirement_fts ORDER BY req_id",
}

REQUIREMENTS = [
    Requirement(
        id="RULE-1",
        title="Recovery keeps the stored data",
        requirement="Recovery keeps the stored data on every path.",
        origin="stated",
        acceptance="The recovery test reads the data back.",
        why="A reader loses work otherwise.",
        status="partial",
        gap="The relaunch path has no test.",
        section="Recovery",
        links=[
            RequirementLink(
                kind="implemented-by",
                node_id="b",
                fingerprint="a" * 64,
                cleared_reason="Read the code of the linked node.",
            ),
            RequirementLink(kind="tested-by", target="../peer/knowledge/code_graph.db#suite"),
        ],
    ),
    Requirement(
        id="RULE-2",
        title="Export lists every node",
        requirement="Export writes one entry for each node.",
        origin="inferred",
        links=[
            RequirementLink(kind="tested-by", node_id="b"),
            RequirementLink(
                kind="implemented-by",
                target="../peer/knowledge/code_graph.db#exporter",
                fingerprint="b" * 64,
                cleared_reason="The peer suite passes.",
            ),
        ],
    ),
]

KNOWN_ISSUES = [
    KnownIssue(
        id="KI-1",
        node_id="b",
        symptom="The reader returns an empty list for a locked file.",
        workaround="Retry the read.",
        url="https://example.com/issues/1",
        fingerprint="c" * 64,
        checked_reason="Reproduced with a locked file.",
    ),
    KnownIssue(id="KI-2", node_id="b", symptom="The reader ignores a trailing blank line."),
]


def _build(
    tmp_path: Path,
    version: int,
    *,
    references: Sequence[Reference] = (),
    requirements: Sequence[Requirement] = (),
    known_issues: Sequence[KnownIssue] = (),
) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "A.kt").write_text("class A\n", encoding="utf-8")
    (src / "B.kt").write_text("class B\n", encoding="utf-8")
    db = tmp_path / "knowledge" / "code_graph.db"
    writer.build(
        db,
        Meta(codebase="test", root="src", generated="2026-08-05",
             covers=["**/*.kt"], exempt=["**/*.kt"]),
        [
            Node(id="a", kind="Service", description="Does the A thing.",
                 anchors=[Anchor("A.kt", "A")], references=list(references)),
            Node(id="b", kind="Entity", description="Holds the B thing.",
                 anchors=[Anchor("B.kt", "B")]),
        ],
        source_root=src,
        version=version,
        requirements=requirements,
        known_issues=known_issues,
    )
    return db


def _query(db: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _version(db: Path) -> str:
    [(value,)] = _query(db, "SELECT value FROM meta WHERE key = 'schema_version'")
    return value


def _tables(db: Path) -> set[str]:
    return {name for (name,) in _query(db, "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _references(db: Path) -> list[tuple]:
    return _query(
        db,
        "SELECT node_id, ord, kind, title, url, path, symbol FROM reference"
        " ORDER BY node_id, ord",
    )


def _rows(db: Path) -> dict[str, list[tuple]]:
    return {table: _query(db, sql) for table, sql in ROW_QUERIES.items()}


def _description(db: Path) -> str:
    [(value,)] = _query(db, "SELECT description FROM node WHERE id = 'a'")
    return value


def _revise(db: Path) -> dict:
    return edits.upsert_node(db, [{"id": "a", "description": "Revised."}])


def test_an_edit_to_a_v5_graph_keeps_requirement_and_known_issue_rows(tmp_path: Path) -> None:
    db = _build(tmp_path, 5, requirements=REQUIREMENTS, known_issues=KNOWN_ISSUES)
    before = _rows(db)
    assert [len(before[table]) for table in ROW_QUERIES] == [2, 4, 2, 2]

    result = _revise(db)

    assert result["written"] is True
    assert _description(db) == "Revised."
    assert _version(db) == "5"
    assert _rows(db) == before
    assert _query(
        db, "SELECT fingerprint, cleared_reason FROM requirement_link WHERE req_id = 'RULE-2'"
        " ORDER BY kind"
    ) == [("b" * 64, "The peer suite passes."), (None, "")]
    assert _query(db, "SELECT fingerprint, checked_reason FROM known_issue WHERE id = 'KI-2'") == [
        (None, "")
    ]
    assert _query(
        db, "SELECT req_id FROM requirement_fts WHERE requirement_fts MATCH 'recovery'"
    ) == [("RULE-1",)]


def test_an_edit_to_a_v4_graph_keeps_version_4_and_its_reference_rows(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        4,
        references=[
            Reference(url="https://example.com/spec", kind="spec", title="Spec",
                      path="A.kt", symbol="A"),
            Reference(url="https://example.com/api", kind="platform-api", title="API"),
        ],
    )
    before = _references(db)
    assert len(before) == 2

    result = _revise(db)

    assert result["written"] is True
    assert _description(db) == "Revised."
    assert _version(db) == "4"
    assert _references(db) == before
    assert not _tables(db) & REQUIREMENT_TABLES


def test_an_edit_to_a_v3_graph_keeps_version_3(tmp_path: Path) -> None:
    db = _build(tmp_path, 3)

    result = _revise(db)

    assert result["written"] is True
    assert _description(db) == "Revised."
    assert _version(db) == "3"
    assert not _tables(db) & (REQUIREMENT_TABLES | {"reference"})


@pytest.mark.parametrize(
    ("module", "name", "error"),
    [
        (upgrade, "read_graph", upgrade.UpgradeError),
        (writer, "build", writer.BuildError),
    ],
)
def test_a_refused_read_or_rebuild_is_an_edit_error_that_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    name: str,
    error: type[Exception],
) -> None:
    db = _build(tmp_path, 5, requirements=REQUIREMENTS, known_issues=KNOWN_ISSUES)
    before = db.read_bytes()

    def refuse(*args: object, **kwargs: object) -> None:
        raise error("refused by the test")

    monkeypatch.setattr(module, name, refuse)

    with pytest.raises(edit_core.EditError, match="refused by the test"):
        _revise(db)

    assert db.read_bytes() == before
    assert [p.name for p in db.parent.iterdir()] == [db.name]


def test_an_unexpected_rebuild_failure_propagates_and_leaves_no_working_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _build(tmp_path, 5, requirements=REQUIREMENTS, known_issues=KNOWN_ISSUES)
    before = db.read_bytes()

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(writer, "build", fail)

    with pytest.raises(OSError, match="disk full"):
        _revise(db)

    assert db.read_bytes() == before
    assert [p.name for p in db.parent.iterdir()] == [db.name]
