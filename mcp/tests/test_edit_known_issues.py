"""Tests for the known-issue write functions: upsert, delete and confirm (SCHEMA.md §15)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import edit_core, edit_known_issues, staleness, writer
from codebase_kg.edit_core import EditError
from codebase_kg.edit_known_issues import (
    confirm_known_issue,
    delete_known_issue,
    upsert_known_issue,
)
from codebase_kg.models import Anchor, KnownIssue, Meta, Node

COLUMNS = ("node_id", "symptom", "workaround", "url", "fingerprint", "checked_reason")
NEW_TABLES = {"requirement", "requirement_link", "requirement_fts", "known_issue"}
SYMPTOM = "The save call drops the last row."
EVIDENCE = "Read A.kt: the loop still stops one row early."


def _node(node_id: str, file: str, symbol: str) -> Node:
    return Node(
        id=node_id,
        kind="Service",
        description=f"Does the {symbol} thing.",
        anchors=[Anchor(file, symbol)],
    )


def _build(tmp_path: Path, version: int | None = None) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "A.kt").write_text("class A\n", encoding="utf-8")
    (src / "B.kt").write_text("class B\n", encoding="utf-8")
    db = tmp_path / "knowledge" / "code_graph.db"
    writer.build(
        db,
        Meta(codebase="test", root="src", generated="2026-08-05",
             covers=["**/*.kt"], exempt=["**/*.kt"]),
        [_node("a", "A.kt", "A"), _node("b", "B.kt", "B")],
        source_root=src,
        version=version,
    )
    return db


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return _build(tmp_path)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    return tmp_path / "src"


def _query(db: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _rows(db: Path) -> list[dict[str, Any]]:
    names = ("id", *COLUMNS)
    found = _query(db, f"SELECT {', '.join(names)} FROM known_issue ORDER BY id")
    return [dict(zip(names, row)) for row in found]


def _version(db: Path) -> str:
    [(value,)] = _query(db, "SELECT value FROM meta WHERE key = 'schema_version'")
    return value


def _tables(db: Path) -> set[str]:
    return {name for (name,) in _query(db, "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _fields(result: dict[str, Any], table: str = "known_issue") -> dict[str, tuple[Any, Any]]:
    [change] = [c for c in result["changes"] if c["table"] == table]
    return {f["field"]: (f["before"], f["after"]) for f in change["fields"]}


def _upsert(db: Path, *patches: Any) -> dict[str, Any]:
    return upsert_known_issue(db, list(patches))


def _add(db: Path, **extra: Any) -> dict[str, Any]:
    return _upsert(db, {"id": "KI-1", "node": "a", "symptom": SYMPTOM, **extra})


def _add_two(db: Path) -> None:
    _add(db)
    _upsert(db, {"id": "KI-2", "node": "b", "symptom": "The load call hangs."})


def _delete(db: Path, *ids: str, dry_run: bool = True) -> dict[str, Any]:
    return delete_known_issue(db, list(ids), dry_run=dry_run)


def _expected_fingerprint(source: Path, file: str = "A.kt", symbol: str = "A") -> str:
    fingerprint = staleness.current_known_issue_fingerprint(_node("n", file, symbol), source)
    assert fingerprint is not None
    return fingerprint


def _refuses(db: Path, call, match: str) -> None:
    before = db.read_bytes()
    with pytest.raises(EditError, match=match):
        call()
    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name]


def test_upsert_creates_an_issue_and_reports_each_column(db: Path) -> None:
    result = _add(db, workaround="Save twice.", url="https://example.com/issues/1")

    assert result["ok"] is True
    assert result["written"] is True
    assert result["validation"]["new_findings"] == []
    assert _rows(db) == [
        {
            "id": "KI-1",
            "node_id": "a",
            "symptom": SYMPTOM,
            "workaround": "Save twice.",
            "url": "https://example.com/issues/1",
            "fingerprint": None,
            "checked_reason": "",
        }
    ]
    [change] = result["changes"]
    assert (change["table"], change["key"], change["action"]) == ("known_issue", "KI-1", "created")
    assert _fields(result) == {
        "node_id": (None, "a"),
        "symptom": (None, SYMPTOM),
        "workaround": (None, "Save twice."),
        "url": (None, "https://example.com/issues/1"),
        "checked_reason": (None, ""),
    }


def test_upsert_changes_only_the_supplied_keys(db: Path) -> None:
    _add(db, workaround="Save twice.")

    result = _upsert(db, {"id": "KI-1", "symptom": "The save call drops two rows."})

    [change] = result["changes"]
    assert change["action"] == "updated"
    assert _fields(result) == {"symptom": (SYMPTOM, "The save call drops two rows.")}
    [row] = _rows(db)
    assert (row["node_id"], row["workaround"]) == ("a", "Save twice.")


def test_an_explicit_null_clears_an_optional_column(db: Path) -> None:
    _add(db, workaround="Save twice.")

    result = _upsert(db, {"id": "KI-1", "workaround": None})

    assert _fields(result) == {"workaround": ("Save twice.", "")}
    assert _rows(db)[0]["workaround"] == ""


def test_an_upsert_that_changes_nothing_does_not_rewrite_the_file(db: Path) -> None:
    _add(db)
    before = db.read_bytes()

    result = _add(db)

    assert result["written"] is False
    assert result["changes"] == []
    assert db.read_bytes() == before


def test_upsert_leaves_the_other_issues_alone(db: Path) -> None:
    _add_two(db)

    assert [(r["id"], r["node_id"]) for r in _rows(db)] == [("KI-1", "a"), ("KI-2", "b")]


def test_a_batch_creates_and_updates_in_one_write(db: Path) -> None:
    _add(db)

    result = _upsert(
        db,
        {"id": "KI-1", "workaround": "Save twice."},
        {"id": "KI-2", "node": "b", "symptom": "The load call hangs."},
    )

    assert [(c["key"], c["action"]) for c in result["changes"]] == [
        ("KI-1", "updated"),
        ("KI-2", "created"),
    ]
    assert [r["id"] for r in _rows(db)] == ["KI-1", "KI-2"]


def test_a_batch_takes_any_iterable(db: Path) -> None:
    patches = ({"id": i, "node": "a", "symptom": SYMPTOM} for i in ("KI-1", "KI-2"))

    upsert_known_issue(db, patches)

    assert [r["id"] for r in _rows(db)] == ["KI-1", "KI-2"]


def test_a_batch_on_a_v4_graph_reports_one_meta_change(tmp_path: Path) -> None:
    db = _build(tmp_path, 4)

    result = _upsert(
        db,
        {"id": "KI-1", "node": "a", "symptom": SYMPTOM},
        {"id": "KI-2", "node": "b", "symptom": SYMPTOM},
    )

    assert [c["table"] for c in result["changes"]].count("meta") == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "KI-3", "node": "missing", "symptom": SYMPTOM},
        {"id": "KI-3", "node": "a"},
        {"id": "KI-3", "node": "a", "symptom": "Broke on 2026-01-02."},
        {"id": "KI-3", "node": "a", "symptom": SYMPTOM, "symtom": "x"},
        {"id": "KI-3", "node": "a", "symptom": SYMPTOM, "fingerprint": "a" * 64},
        "KI-3",
    ],
)
def test_one_bad_row_writes_none_of_the_batch(db: Path, bad: Any) -> None:
    _add(db)
    good = {"id": "KI-2", "node": "b", "symptom": "The load call hangs."}

    _refuses(db, lambda: _upsert(db, {"id": "KI-1", "workaround": "Retry."}, good, bad), "KI-3")


def test_the_same_id_twice_in_one_upsert_is_refused(db: Path) -> None:
    patch = {"id": "KI-1", "node": "a", "symptom": SYMPTOM}

    _refuses(db, lambda: _upsert(db, patch, {**patch, "id": " KI-1 "}), "twice in one call: KI-1")


def test_an_empty_upsert_is_refused(db: Path) -> None:
    _refuses(db, lambda: _upsert(db), "no known issues given")


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"id": "KI-1", "symptom": SYMPTOM}, "`node` is required"),
        ({"id": "KI-1", "node": "a"}, "`symptom` is required"),
        ({"id": "KI-1", "node": "a", "symptom": ""}, "`symptom` is required"),
        ({"id": "KI-1", "node": "a", "symptom": 5}, "`symptom`"),
        ({"id": "KI-1", "node": "a", "symptom": SYMPTOM, "url": 5}, "`url` must be a string"),
        ({"id": "KI 1", "node": "a", "symptom": SYMPTOM}, "letters, digits"),
        ({"id": "KI-1", "node": "a", "symptom": "Broke on 2026-01-02."}, "symptom"),
        ({"node": "a", "symptom": SYMPTOM}, "needs an `id`"),
        ({"id": "  ", "node": "a", "symptom": SYMPTOM}, "needs an `id`"),
    ],
)
def test_upsert_refuses_a_bad_value(db: Path, patch: dict[str, Any], match: str) -> None:
    _refuses(db, lambda: _upsert(db, patch), match)


def test_upsert_refuses_a_patch_that_is_not_an_object(db: Path) -> None:
    not_objects: Any = ["KI-1"]
    _refuses(db, lambda: upsert_known_issue(db, not_objects), "must be an object")


@pytest.mark.parametrize("column", ["symptom", "node"])
def test_upsert_refuses_a_null_required_column(db: Path, column: str) -> None:
    _add(db)

    _refuses(db, lambda: _upsert(db, {"id": "KI-1", column: None}), "is required")


@pytest.mark.parametrize(
    ("key", "suggestion"), [("symtom", "symptom"), ("node_id", "node"), ("work_around", "workaround")]
)
def test_an_unknown_key_is_refused_with_a_suggestion(
    db: Path, key: str, suggestion: str
) -> None:
    _refuses(db, lambda: _add(db, **{key: "x"}), f"did you mean '{suggestion}'")


@pytest.mark.parametrize("key", ["fingerprint", "checked_reason"])
@pytest.mark.parametrize("value", ["a" * 64, "", None])
def test_upsert_refuses_a_supplied_confirmation_column(db: Path, key: str, value) -> None:
    _refuses(db, lambda: _add(db, **{key: value}), "kg_confirm_known_issue")


def test_upsert_refuses_a_node_that_is_not_in_the_graph(db: Path) -> None:
    _refuses(db, lambda: _add(db, node="missing"), "node 'missing' is not in the graph")


def test_upsert_refuses_a_move_to_a_node_that_is_not_in_the_graph(db: Path) -> None:
    _add(db)

    _refuses(
        db,
        lambda: _upsert(db, {"id": "KI-1", "node": "missing"}),
        "node 'missing' is not in the graph",
    )


def test_upsert_keeps_the_stored_fingerprint(db: Path, source: Path) -> None:
    _add(db)
    confirm_known_issue(db, "KI-1", EVIDENCE)

    result = _upsert(db, {"id": "KI-1", "workaround": "Save twice."})

    assert set(_fields(result)) == {"workaround"}
    [row] = _rows(db)
    assert row["fingerprint"] == _expected_fingerprint(source)
    assert row["checked_reason"] == EVIDENCE


def test_an_issue_moved_to_another_node_reads_as_unchecked(db: Path, source: Path) -> None:
    _add(db)
    confirm_known_issue(db, "KI-1", EVIDENCE)

    result = _upsert(db, {"id": "KI-1", "node": "b"})

    [row] = _rows(db)
    assert (row["node_id"], row["fingerprint"], row["checked_reason"]) == ("b", None, "")
    assert _fields(result)["fingerprint"] == (_expected_fingerprint(source), None)
    issue = KnownIssue(**row)
    assert staleness.known_issue_state(issue, _node("b", "B.kt", "B"), source) == "unchecked"


def test_an_issue_upserted_with_its_own_node_keeps_its_confirmation(
    db: Path, source: Path
) -> None:
    _add(db)
    confirm_known_issue(db, "KI-1", EVIDENCE)

    _upsert(db, {"id": "KI-1", "node": "a", "workaround": "Save twice."})

    [row] = _rows(db)
    assert row["fingerprint"] == _expected_fingerprint(source)
    assert row["checked_reason"] == EVIDENCE


@pytest.mark.parametrize("version", [3, 4])
def test_the_first_known_issue_upgrades_an_older_graph(tmp_path: Path, version: int) -> None:
    db = _build(tmp_path, version)
    assert not _tables(db) & NEW_TABLES

    result = _add(db)

    assert _version(db) == "5"
    assert _tables(db) >= NEW_TABLES
    assert _fields(result, "meta") == {"schema_version": (str(version), "5")}
    assert [r["id"] for r in _rows(db)] == ["KI-1"]


def test_a_refused_write_leaves_a_v4_graph_at_v4(tmp_path: Path) -> None:
    db = _build(tmp_path, 4)

    _refuses(db, lambda: _add(db, node="missing"), "not in the graph")

    assert _version(db) == "4"


def test_a_new_validation_finding_refuses_the_write(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edit_core, "_new_findings", lambda before, after: ["injected finding"])

    _refuses(db, lambda: _add(db), "injected finding")


def test_an_unexpected_failure_propagates_and_writes_nothing(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(writer, "insert_known_issues", fail)
    before = db.read_bytes()

    with pytest.raises(RuntimeError, match="disk on fire"):
        _add(db)

    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name]


@pytest.mark.parametrize(
    "call",
    [
        lambda db: _add(db),
        lambda db: _delete(db, "KI-1", dry_run=False),
        lambda db: confirm_known_issue(db, "KI-1", EVIDENCE),
    ],
)
def test_a_write_to_a_missing_graph_says_how_to_make_one(tmp_path: Path, call) -> None:
    with pytest.raises(EditError, match="codebase-kg:build"):
        call(tmp_path / "code_graph.db")


def test_a_delete_previews_by_default_and_writes_nothing(db: Path) -> None:
    _add(db)
    before = db.read_bytes()

    result = delete_known_issue(db, ["KI-1"])

    assert db.read_bytes() == before
    assert result["ok"] is True
    assert result["written"] is False
    assert result["dry_run"] is True
    assert result["path"] == db.as_posix()
    assert result["would_delete"] == [
        {
            "id": "KI-1",
            "node_id": "a",
            "symptom": SYMPTOM,
            "workaround": "",
            "url": "",
            "fingerprint": None,
            "checked_reason": "",
        }
    ]
    assert "dry_run=false" in result["next"]


def test_a_delete_removes_only_the_named_row(db: Path) -> None:
    _add_two(db)

    result = _delete(db, "KI-1", dry_run=False)

    assert result["written"] is True
    assert result["dry_run"] is False
    assert [r["id"] for r in _rows(db)] == ["KI-2"]
    [change] = result["changes"]
    assert (change["table"], change["key"], change["action"]) == ("known_issue", "KI-1", "deleted")
    assert _fields(result) == {
        "node_id": ("a", None),
        "symptom": (SYMPTOM, None),
        "workaround": ("", None),
        "url": ("", None),
        "checked_reason": ("", None),
    }


def test_a_multi_id_delete_previews_then_removes_every_row(db: Path) -> None:
    _add_two(db)
    before = db.read_bytes()

    preview = _delete(db, "KI-2", "KI-1")

    assert db.read_bytes() == before
    assert [row["id"] for row in preview["would_delete"]] == ["KI-1", "KI-2"]

    result = _delete(db, "KI-2", "KI-1", dry_run=False)

    assert [(c["key"], c["action"]) for c in result["changes"]] == [
        ("KI-1", "deleted"),
        ("KI-2", "deleted"),
    ]
    assert _rows(db) == []


@pytest.mark.parametrize("dry_run", [True, False])
def test_deleting_a_missing_issue_is_refused(db: Path, dry_run: bool) -> None:
    _add(db)

    _refuses(
        db,
        lambda: _delete(db, "KI-1", "KI-9", "KI-8", dry_run=dry_run),
        "no such known issue: KI-8, KI-9",
    )


@pytest.mark.parametrize("dry_run", [True, False])
def test_the_same_id_twice_in_one_delete_is_refused(db: Path, dry_run: bool) -> None:
    _add(db)

    _refuses(db, lambda: _delete(db, "KI-1", "KI-1", dry_run=dry_run), "twice in one call: KI-1")


def test_a_delete_that_fails_part_way_removes_nothing(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_two(db)
    real = edit_known_issues._delete_row

    def fail_on_second(conn: sqlite3.Connection, issue_id: str) -> None:
        if issue_id == "KI-2":
            raise sqlite3.OperationalError("database is locked")
        real(conn, issue_id)

    monkeypatch.setattr(edit_known_issues, "_delete_row", fail_on_second)

    _refuses(db, lambda: _delete(db, "KI-1", "KI-2", dry_run=False), "database is locked")


@pytest.mark.parametrize("dry_run", [True, False])
def test_deleting_from_a_graph_without_the_table_is_refused(
    tmp_path: Path, dry_run: bool
) -> None:
    db = _build(tmp_path, 4)

    _refuses(db, lambda: _delete(db, "KI-1", dry_run=dry_run), "no such known issue")

    assert _version(db) == "4"


@pytest.mark.parametrize(("ids", "match"), [(("  ",), "needs an `id`"), ((), "no known issue ids")])
def test_deleting_without_an_id_is_refused(db: Path, ids: tuple[str, ...], match: str) -> None:
    _refuses(db, lambda: _delete(db, *ids), match)


@pytest.mark.parametrize("content", [None, b"not a database"])
def test_a_preview_of_an_unusable_graph_is_refused(
    tmp_path: Path, content: bytes | None
) -> None:
    db = tmp_path / "code_graph.db"
    if content is not None:
        db.write_bytes(content)

    with pytest.raises(EditError, match="cannot preview the delete"):
        _delete(db, "KI-1")


def test_a_database_error_during_a_preview_is_refused(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(edit_known_issues, "_find", fail)

    _refuses(db, lambda: _delete(db, "KI-1"), "database is locked")


def test_a_bare_string_of_ids_is_refused(db: Path) -> None:
    _add(db)

    _refuses(db, lambda: delete_known_issue(db, "KI-1", dry_run=False), "must be a list")


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_row_the_model_refuses_is_reported(db: Path, dry_run: bool) -> None:
    _add(db)
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        with conn:
            conn.execute("UPDATE known_issue SET symptom = ''")
    finally:
        conn.close()

    _refuses(db, lambda: _delete(db, "KI-1", dry_run=dry_run), "`symptom` is empty")


@pytest.mark.parametrize("reason", ["", "   ", "\n\t", None])
def test_confirm_requires_a_reason(db: Path, reason) -> None:
    _add(db)

    _refuses(db, lambda: confirm_known_issue(db, "KI-1", reason), "a reason is required")


def test_confirm_stores_the_fingerprint_and_reason(db: Path, source: Path) -> None:
    _add(db)

    result = confirm_known_issue(db, "KI-1", f"  {EVIDENCE}  ")

    expected = _expected_fingerprint(source)
    assert result["written"] is True
    assert result["state_before"] == "unchecked"
    assert result["state_after"] == "checked"
    assert _fields(result) == {
        "fingerprint": (None, expected),
        "checked_reason": ("", EVIDENCE),
    }
    [row] = _rows(db)
    assert (row["fingerprint"], row["checked_reason"]) == (expected, EVIDENCE)


def test_confirm_after_a_source_change_moves_recheck_to_checked(db: Path, source: Path) -> None:
    _add(db)
    confirm_known_issue(db, "KI-1", EVIDENCE)
    old = _expected_fingerprint(source)
    (source / "A.kt").write_text("class A { val x = 1 }\n", encoding="utf-8")

    result = confirm_known_issue(db, "KI-1", "Ran the save test again: it still fails.")

    assert result["state_before"] == "recheck"
    assert result["state_after"] == "checked"
    assert _fields(result)["fingerprint"] == (old, _expected_fingerprint(source))


def test_a_repeated_confirm_writes_nothing(db: Path) -> None:
    _add(db)
    confirm_known_issue(db, "KI-1", EVIDENCE)
    before = db.read_bytes()

    result = confirm_known_issue(db, "KI-1", EVIDENCE)

    assert result["written"] is False
    assert (result["state_before"], result["state_after"]) == ("checked", "checked")
    assert db.read_bytes() == before


def test_confirm_leaves_the_source_baselines_alone(db: Path, source: Path) -> None:
    _add(db)
    baselines = _query(db, "SELECT path, sha FROM source ORDER BY path")
    (source / "A.kt").write_text("class A { val x = 1 }\n", encoding="utf-8")

    confirm_known_issue(db, "KI-1", EVIDENCE)

    assert _query(db, "SELECT path, sha FROM source ORDER BY path") == baselines


def test_confirming_a_missing_issue_is_refused(db: Path) -> None:
    _add(db)

    _refuses(db, lambda: confirm_known_issue(db, "KI-9", EVIDENCE), "no such known issue: KI-9")


def test_confirm_without_an_id_is_refused(db: Path) -> None:
    _refuses(db, lambda: confirm_known_issue(db, "", EVIDENCE), "needs an `id`")


def test_confirm_refuses_when_a_file_of_the_node_is_unreadable(db: Path, source: Path) -> None:
    _add(db)
    (source / "A.kt").unlink()

    _refuses(
        db,
        lambda: confirm_known_issue(db, "KI-1", EVIDENCE),
        "cannot fingerprint node 'a' because a file it anchors cannot be read",
    )


def test_confirm_refuses_when_there_is_no_source_tree(db: Path, source: Path) -> None:
    _add(db)
    (source / "A.kt").unlink()
    (source / "B.kt").unlink()

    _refuses(
        db,
        lambda: confirm_known_issue(db, "KI-1", EVIDENCE),
        "cannot fingerprint node 'a' because no source tree was found",
    )


def test_confirm_refuses_an_issue_whose_node_is_gone(db: Path) -> None:
    _add(db)
    conn = sqlite3.connect(str(db))
    try:
        with conn:
            conn.execute("UPDATE known_issue SET node_id = 'gone'")
    finally:
        conn.close()

    _refuses(
        db, lambda: confirm_known_issue(db, "KI-1", EVIDENCE), "node 'gone' is not in the graph"
    )
