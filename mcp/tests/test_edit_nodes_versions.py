"""A reference write moves a graph below v4 to v4 and never to v5."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import edits, writer
from codebase_kg.models import Anchor, Meta, Node

REQUIREMENT_TABLES = {"requirement", "requirement_link", "requirement_fts", "known_issue"}
URL = "https://example.com/spec"


def _build(tmp_path: Path, version: int) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "A.kt").write_text("class A\n", encoding="utf-8")
    db = tmp_path / "knowledge" / "code_graph.db"
    writer.build(
        db,
        Meta(codebase="test", root="src", generated="2026-08-05",
             covers=["**/*.kt"], exempt=["**/*.kt"]),
        [Node(id="a", kind="Service", description="Does the A thing.",
              anchors=[Anchor("A.kt", "A")])],
        source_root=src,
        version=version,
    )
    return db


def _query(db: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _execute(db: Path, sql: str) -> None:
    conn = sqlite3.connect(str(db))
    try:
        with conn:
            conn.execute(sql)
    finally:
        conn.close()


def _version(db: Path) -> str:
    [(value,)] = _query(db, "SELECT value FROM meta WHERE key = 'schema_version'")
    return value


def _tables(db: Path) -> set[str]:
    return {name for (name,) in _query(db, "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _references(db: Path) -> list[tuple]:
    return _query(db, "SELECT node_id, url FROM reference ORDER BY node_id, ord")


def _meta_changes(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in result["changes"] if c["table"] == "meta"]


def _add_by_tool(db: Path) -> dict[str, Any]:
    return edits.add_reference(db, "a", URL)


def _add_by_upsert(db: Path) -> dict[str, Any]:
    return edits.upsert_node(db, [{"id": "a", "references": [URL]}])


@pytest.mark.parametrize("add", [_add_by_tool, _add_by_upsert])
def test_a_reference_written_to_a_v3_graph_moves_it_to_v4(tmp_path: Path, add) -> None:
    db = _build(tmp_path, 3)
    assert "reference" not in _tables(db)

    result = add(db)

    assert result["written"] is True
    assert _version(db) == "4"
    assert _references(db) == [("a", URL)]
    assert not _tables(db) & REQUIREMENT_TABLES
    assert _meta_changes(result) == [
        {
            "table": "meta",
            "key": "schema_version",
            "action": "updated",
            "fields": [{"field": "schema_version", "before": "3", "after": "4"}],
        }
    ]


def test_a_reference_written_to_a_v4_graph_keeps_version_4(tmp_path: Path) -> None:
    db = _build(tmp_path, 4)

    result = _add_by_tool(db)

    assert result["written"] is True
    assert _version(db) == "4"
    assert _references(db) == [("a", URL)]
    assert not _tables(db) & REQUIREMENT_TABLES
    assert _meta_changes(result) == []


def test_a_reference_written_to_a_v5_graph_keeps_version_5_and_its_tables(tmp_path: Path) -> None:
    db = _build(tmp_path, 5)

    result = _add_by_tool(db)

    assert result["written"] is True
    assert _version(db) == "5"
    assert _references(db) == [("a", URL)]
    assert REQUIREMENT_TABLES <= _tables(db)
    assert _meta_changes(result) == []


@pytest.mark.parametrize("version", [4, 5])
def test_creating_a_missing_reference_table_does_not_restamp_v4_or_later(
    tmp_path: Path, version: int
) -> None:
    db = _build(tmp_path, version)
    _execute(db, "DROP TABLE reference")

    result = _add_by_tool(db)

    assert result["written"] is True
    assert _version(db) == str(version)
    assert _references(db) == [("a", URL)]
    assert _meta_changes(result) == []


def test_an_edit_without_a_reference_keeps_a_v3_graph_at_v3(tmp_path: Path) -> None:
    db = _build(tmp_path, 3)

    result = edits.upsert_node(db, [{"id": "a", "description": "Revised."}])

    assert result["written"] is True
    assert _version(db) == "3"
    assert not _tables(db) & (REQUIREMENT_TABLES | {"reference"})


@pytest.mark.parametrize(
    ("node_id", "ref_path", "match"),
    [("missing", None, "no node 'missing'"), ("a", "Missing.kt", "Missing.kt")],
)
def test_a_refused_reference_leaves_a_v3_graph_unchanged(
    tmp_path: Path, node_id: str, ref_path: str | None, match: str
) -> None:
    db = _build(tmp_path, 3)
    before = db.read_bytes()

    with pytest.raises(edits.EditError, match=match):
        edits.add_reference(db, node_id, URL, ref_path=ref_path)

    assert db.read_bytes() == before
    assert _version(db) == "3"
    assert [p.name for p in db.parent.iterdir()] == [db.name]


def test_an_unexpected_write_failure_propagates_and_leaves_a_v3_graph_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _build(tmp_path, 3)
    before = db.read_bytes()

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(writer, "insert_references", fail)

    with pytest.raises(OSError, match="disk full"):
        _add_by_tool(db)

    assert db.read_bytes() == before
    assert [p.name for p in db.parent.iterdir()] == [db.name]
