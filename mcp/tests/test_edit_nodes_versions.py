"""Schema version stamps left by write helpers, and the shared edit_nodes helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import codec, edit_core, edit_nodes, edits, schema, writer
from codebase_kg.models import Anchor, Meta, Node

REQUIREMENT_TABLES = {"requirement", "requirement_link", "requirement_fts", "known_issue"}
URL = "https://example.com/spec"
ACCEPTED = ("title", "status", "why")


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


def _source_base(db: Path) -> Path | None:
    conn = sqlite3.connect(str(db))
    try:
        conn.row_factory = sqlite3.Row
        return edit_nodes.source_base(conn, db.parent)
    finally:
        conn.close()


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


def _ensure_requirements(db: Path) -> tuple[dict[str, Any], list[list[edit_core.Change]]]:
    returned: list[list[edit_core.Change]] = []

    def mutate(conn: sqlite3.Connection) -> list[edit_core.Change]:
        returned.append(edit_nodes.ensure_requirement_tables(conn))
        return returned[-1]

    return edit_core.apply(db, mutate), returned


def _stamp_change(before: int) -> edit_core.Change:
    return edit_core.Change(
        "meta", "schema_version", "updated", {"schema_version": (str(before), "5")}
    )


@pytest.mark.parametrize("version", [3, 4])
def test_ensuring_requirement_tables_moves_an_older_graph_to_v5(
    tmp_path: Path, version: int
) -> None:
    db = _build(tmp_path, version)
    assert not _tables(db) & REQUIREMENT_TABLES
    sources = _query(db, "SELECT path, sha FROM source ORDER BY path")

    result, returned = _ensure_requirements(db)

    assert returned == [[_stamp_change(version)]]
    assert result["written"] is True
    assert result["changes"] == [_stamp_change(version).to_dict()]
    assert _version(db) == "5"
    assert REQUIREMENT_TABLES | {"reference"} <= _tables(db)
    assert _query(db, "SELECT id, description FROM node") == [("a", "Does the A thing.")]
    assert _query(db, "SELECT path, sha FROM source ORDER BY path") == sources
    assert [p.name for p in db.parent.iterdir()] == [db.name]


def test_ensuring_requirement_tables_leaves_a_v5_graph_byte_identical(tmp_path: Path) -> None:
    db = _build(tmp_path, 5)
    before = db.read_bytes()

    result, returned = _ensure_requirements(db)

    assert returned == [[]]
    assert result["written"] is False
    assert result["changes"] == []
    assert db.read_bytes() == before
    assert [p.name for p in db.parent.iterdir()] == [db.name]


def test_a_second_call_in_one_edit_reports_no_further_change(tmp_path: Path) -> None:
    db = _build(tmp_path, 4)
    returned: list[list[edit_core.Change]] = []

    def mutate(conn: sqlite3.Connection) -> list[edit_core.Change]:
        returned.extend(edit_nodes.ensure_requirement_tables(conn) for _ in range(2))
        return [change for changes in returned for change in changes]

    result = edit_core.apply(db, mutate)

    assert returned == [[_stamp_change(4)], []]
    assert result["changes"] == [_stamp_change(4).to_dict()]
    assert _version(db) == "5"


def test_a_refusal_after_ensuring_requirement_tables_leaves_the_graph_unchanged(
    tmp_path: Path,
) -> None:
    db = _build(tmp_path, 4)
    before = db.read_bytes()

    def mutate(conn: sqlite3.Connection) -> list[edit_core.Change]:
        edit_nodes.ensure_requirement_tables(conn)
        raise edit_core.EditError("refused")

    with pytest.raises(edit_core.EditError, match="refused"):
        edit_core.apply(db, mutate)

    assert db.read_bytes() == before
    assert [p.name for p in db.parent.iterdir()] == [db.name]


@pytest.mark.parametrize(
    ("raised", "expected", "match"),
    [
        (sqlite3.OperationalError("disk I/O error"), edit_core.EditError, "the write failed"),
        (OSError("disk full"), OSError, "disk full"),
        (RuntimeError("unexpected"), RuntimeError, "unexpected"),
    ],
)
def test_a_failed_table_creation_leaves_the_graph_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: Exception,
    expected: type[Exception],
    match: str,
) -> None:
    db = _build(tmp_path, 4)
    before = db.read_bytes()

    def fail(conn: sqlite3.Connection) -> list[str]:
        raise raised

    monkeypatch.setattr(schema, "ensure_requirement_tables", fail)

    with pytest.raises(expected, match=match):
        _ensure_requirements(db)

    assert db.read_bytes() == before
    assert [p.name for p in db.parent.iterdir()] == [db.name]


def _refusal(raw: dict[Any, Any]) -> str:
    with pytest.raises(edit_core.EditError) as caught:
        edit_nodes.reject_unknown(raw, ACCEPTED, "row 3")
    assert isinstance(caught.value.__cause__, codec.DecodeError)
    return str(caught.value)


def test_a_misspelled_key_is_refused_with_a_hint() -> None:
    assert _refusal({"titel": "x"}) == (
        "row 3: unknown key 'titel', did you mean 'title'? "
        "Accepted keys: title, status, why. Nothing was written."
    )


def test_a_key_with_no_close_match_is_refused_without_a_hint() -> None:
    assert _refusal({"zzz": 1}) == (
        "row 3: unknown key 'zzz'. Accepted keys: title, status, why. Nothing was written."
    )


def test_every_unknown_key_is_named() -> None:
    message = _refusal({"titel": 1, "title": 2, "zzz": 3, 7: 4})

    assert "unknown key 'titel', did you mean 'title'?" in message
    assert "unknown key 'zzz'." in message
    assert "unknown key '7'." in message
    assert "unknown key 'title'" not in message
    assert message.endswith("Nothing was written.")


@pytest.mark.parametrize("raw", [{}, {"why": 1}, dict.fromkeys(ACCEPTED)])
def test_accepted_keys_pass(raw: dict[str, Any]) -> None:
    assert edit_nodes.reject_unknown(raw, ACCEPTED, "row 3") is None


@pytest.mark.parametrize("root", ["src", "src/"])
def test_source_base_is_the_directory_the_anchors_resolve_from(tmp_path: Path, root: str) -> None:
    db = _build(tmp_path, 4)
    _execute(db, f"UPDATE meta SET value = '{root}' WHERE key = 'root'")

    assert _source_base(db) == db.parent.parent / "src"


def test_source_base_works_without_a_root_row(tmp_path: Path) -> None:
    db = _build(tmp_path, 4)
    _execute(db, "DELETE FROM meta WHERE key = 'root'")
    (db.parent / "A.kt").write_text("class A\n", encoding="utf-8")

    assert _source_base(db) == db.parent


def test_source_base_is_none_when_no_anchor_resolves(tmp_path: Path) -> None:
    db = _build(tmp_path, 4)
    (tmp_path / "src" / "A.kt").unlink()

    assert _source_base(db) is None


def test_source_base_is_none_for_a_graph_without_anchors(tmp_path: Path) -> None:
    db = _build(tmp_path, 4)
    _execute(db, "DELETE FROM anchor")

    assert _source_base(db) is None


@pytest.mark.parametrize("reason", ["Checked.", "  Checked.\n"])
def test_require_reason_returns_the_stripped_reason(reason: str) -> None:
    assert edit_nodes.require_reason(reason, "requirement 'r'") == "Checked."


@pytest.mark.parametrize("reason", [None, "", "  \n\t", 7, ["Checked."], b"Checked."])
def test_require_reason_refuses_what_is_not_a_non_blank_string(reason: object) -> None:
    with pytest.raises(edit_core.EditError) as caught:
        edit_nodes.require_reason(reason, "requirement 'r'")

    assert str(caught.value) == (
        f"requirement 'r': a reason is required, as a non-empty string, not {reason!r}. "
        "Nothing was written."
    )


def test_an_error_other_than_a_decode_error_is_not_wrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(codec, "reject_unknown_keys", fail)

    with pytest.raises(RuntimeError, match="unexpected"):
        edit_nodes.reject_unknown({"why": 1}, ACCEPTED, "row 3")
