"""Requirement links and known issues block a delete (SCHEMA.md §14.1, §15)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import edit_delete, edits, schema, writer
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Requirement,
    RequirementLink,
)
from codebase_kg.store import StoreError

PEER_TARGET = "../../peer/knowledge/code_graph.db#free"


def _requirement(req_id: str, links: list[RequirementLink]) -> Requirement:
    return Requirement(
        id=req_id,
        title=f"Rule {req_id}",
        requirement="The thing must hold.",
        origin="stated",
        links=links,
    )


def _implements(node_id: str) -> RequirementLink:
    return RequirementLink(kind="implemented-by", node_id=node_id)


def _tests(node_id: str) -> RequirementLink:
    return RequirementLink(kind="tested-by", node_id=node_id)


def _issue(issue_id: str, node_id: str) -> KnownIssue:
    return KnownIssue(id=issue_id, node_id=node_id, symptom="The thing breaks.")


def _build(
    tmp_path: Path,
    *,
    requirements: list[Requirement] | None = None,
    known_issues: list[KnownIssue] | None = None,
    version: int | None = None,
    peers: str | None = None,
) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    for name in ("Caller", "Linked", "Other", "Free"):
        (src / f"{name}.kt").write_text(f"class {name}\n", encoding="utf-8")
    db = tmp_path / "knowledge" / "code_graph.db"
    writer.build(
        db,
        Meta(codebase="test", root="src", generated="2026-08-05",
             covers=["**/*.kt"], exempt=["**/*.kt"],
             extra={} if peers is None else {"peers": peers}),
        [
            Node(id="caller", kind="Service", description="Calls the linked thing.",
                 anchors=[Anchor("Caller.kt", "Caller")], edges=["linked"]),
            Node(id="linked", kind="Entity", description="Holds the linked thing.",
                 anchors=[Anchor("Linked.kt", "Linked")]),
            Node(id="other", kind="Entity", description="Holds the other thing.",
                 anchors=[Anchor("Other.kt", "Other")]),
            Node(id="free", kind="Entity", description="Holds nothing else.",
                 anchors=[Anchor("Free.kt", "Free")]),
        ],
        source_root=src,
        version=version,
        requirements=requirements or [],
        known_issues=known_issues or [],
    )
    return db


def _full(tmp_path: Path) -> Path:
    return _build(
        tmp_path,
        requirements=[_requirement("RULE-1", [_implements("linked")])],
        known_issues=[_issue("KI-1", "linked")],
    )


def _query(db: Path, sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(str(db))) as conn:
        return conn.execute(sql).fetchall()


def _node_ids(db: Path) -> list[str]:
    return [row[0] for row in _query(db, "SELECT id FROM node ORDER BY id")]


def _refusal(db: Path, ids: list[str], *, cascade: bool = False) -> str:
    before = db.read_bytes()
    with pytest.raises(edits.EditError) as caught:
        edits.delete_node(db, ids, dry_run=False, cascade_inbound=cascade)
    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name]
    return str(caught.value)


def test_the_preview_lists_the_requirement_links_and_known_issues(tmp_path: Path) -> None:
    db = _full(tmp_path)

    out = edits.delete_node(db, ["linked"])

    assert out["would_delete"]["requirement_links"] == [
        {"requirement_id": "RULE-1", "node": "linked", "kind": "implemented-by"}
    ]
    assert out["would_delete"]["known_issues"] == [{"id": "KI-1", "node": "linked"}]


def test_the_preview_orders_rows_and_leaves_out_other_nodes(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        requirements=[
            _requirement("RULE-2", [_tests("linked"), _implements("linked")]),
            _requirement("RULE-1", [_tests("other"), _implements("free")]),
            _requirement("RULE-0", [_implements("other")]),
            _requirement("RULE-3", [_implements("linked")]),
        ],
        known_issues=[
            _issue("KI-1", "other"),
            _issue("KI-3", "linked"),
            _issue("KI-2", "linked"),
            _issue("KI-4", "free"),
        ],
    )

    impact = edits.delete_node(db, ["other", "linked"])["would_delete"]

    assert [
        (r["node"], r["requirement_id"], r["kind"]) for r in impact["requirement_links"]
    ] == [
        ("linked", "RULE-2", "implemented-by"),
        ("linked", "RULE-2", "tested-by"),
        ("linked", "RULE-3", "implemented-by"),
        ("other", "RULE-0", "implemented-by"),
        ("other", "RULE-1", "tested-by"),
    ]
    assert [(r["node"], r["id"]) for r in impact["known_issues"]] == [
        ("linked", "KI-2"),
        ("linked", "KI-3"),
        ("other", "KI-1"),
    ]


def test_the_preview_notes_that_each_list_blocks_the_delete(tmp_path: Path) -> None:
    db = _full(tmp_path)

    notes = edits.delete_node(db, ["linked"])["notes"]

    [links_note] = [n for n in notes if "requirement link" in n]
    [issues_note] = [n for n in notes if "known issue" in n]
    for note in (links_note, issues_note):
        assert note.startswith("1 ")
        assert "block the delete" in note
        assert "cascade_inbound does not remove them" in note


@pytest.mark.parametrize(
    ("rows", "present", "absent"),
    [
        (
            {"requirements": [_requirement("RULE-1", [_implements("linked")])]},
            "requirement link",
            "known issue",
        ),
        ({"known_issues": [_issue("KI-1", "linked")]}, "known issue", "requirement link"),
    ],
)
def test_a_note_appears_only_for_a_non_empty_list(
    tmp_path: Path, rows: dict[str, Any], present: str, absent: str
) -> None:
    db = _build(tmp_path, **rows)

    notes = " | ".join(edits.delete_node(db, ["linked"])["notes"])

    assert present in notes
    assert absent not in notes


def test_a_dry_run_writes_nothing(tmp_path: Path) -> None:
    db = _full(tmp_path)
    before = db.read_bytes()

    out = edits.delete_node(db, ["linked"], cascade_inbound=True)

    assert out["written"] is False
    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name]


@pytest.mark.parametrize("cascade", [False, True])
def test_a_requirement_link_blocks_the_delete(tmp_path: Path, cascade: bool) -> None:
    db = _build(tmp_path, requirements=[_requirement("RULE-1", [_tests("other")])])

    message = _refusal(db, ["other"], cascade=cascade)

    assert "RULE-1" in message
    assert "known issue" not in message
    assert "Remove or re-point those rows first" in message
    assert "cascade_inbound does not remove them" in message


@pytest.mark.parametrize("cascade", [False, True])
def test_a_known_issue_blocks_the_delete(tmp_path: Path, cascade: bool) -> None:
    db = _build(tmp_path, known_issues=[_issue("KI-1", "other")])

    message = _refusal(db, ["other"], cascade=cascade)

    assert "KI-1" in message
    assert "requirement" not in message
    assert "Remove or re-point those rows first" in message
    assert "cascade_inbound does not remove them" in message


@pytest.mark.parametrize("cascade", [False, True])
def test_both_kinds_of_row_are_named_together(tmp_path: Path, cascade: bool) -> None:
    db = _full(tmp_path)

    message = _refusal(db, ["linked"], cascade=cascade)

    assert "RULE-1" in message
    assert "KI-1" in message
    assert _query(db, "SELECT src, dst FROM edge") == [("caller", "linked")]


def test_one_blocked_node_stops_the_whole_batch(tmp_path: Path) -> None:
    db = _build(tmp_path, known_issues=[_issue("KI-1", "other")])

    _refusal(db, ["free", "other"])

    assert _node_ids(db) == ["caller", "free", "linked", "other"]


def test_the_refusal_names_each_requirement_once(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        requirements=[_requirement("RULE-1", [_implements("other"), _tests("other")])],
    )

    message = _refusal(db, ["other"])

    assert message.startswith("2 requirement link(s)")
    assert message.count("RULE-1") == 1


def test_the_refusal_caps_each_listing_at_ten(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        requirements=[
            _requirement(f"RULE-{i:02d}", [_implements("other")]) for i in range(12)
        ],
        known_issues=[_issue(f"KI-{i:02d}", "other") for i in range(12)],
    )

    message = _refusal(db, ["other"])

    assert "12 requirement link(s)" in message
    assert "12 known issue(s)" in message
    assert "RULE-09" in message and "KI-09" in message
    assert "RULE-10" not in message and "KI-10" not in message


def test_a_missing_node_is_reported_before_the_blocking_rows(tmp_path: Path) -> None:
    db = _full(tmp_path)

    message = _refusal(db, ["ghost", "linked"])

    assert "no such node(s): ghost" in message


def test_a_node_without_rows_still_deletes(tmp_path: Path) -> None:
    db = _full(tmp_path)

    out = edits.delete_node(db, ["free"], dry_run=False)

    assert out["written"] is True
    assert _node_ids(db) == ["caller", "linked", "other"]
    assert _query(db, "SELECT req_id, node_id FROM requirement_link") == [("RULE-1", "linked")]
    assert _query(db, "SELECT id, node_id FROM known_issue") == [("KI-1", "linked")]


def test_a_link_into_another_graph_does_not_block(tmp_path: Path) -> None:
    link = RequirementLink(kind="implemented-by", target=PEER_TARGET)
    db = _build(tmp_path, requirements=[_requirement("RULE-1", [link])])

    preview = edits.delete_node(db, ["free"])
    out = edits.delete_node(db, ["free"], dry_run=False)

    assert preview["would_delete"]["requirement_links"] == []
    assert out["written"] is True
    assert _query(db, "SELECT req_id, node_id, target FROM requirement_link") == [
        ("RULE-1", None, PEER_TARGET)
    ]


@pytest.mark.parametrize("version", [3, 4])
def test_an_older_graph_previews_empty_lists_and_deletes(tmp_path: Path, version: int) -> None:
    db = _build(tmp_path, version=version)
    with closing(sqlite3.connect(str(db))) as conn:
        assert not schema.has_requirement_table(conn)
        assert not schema.has_known_issue_table(conn)
    before = db.read_bytes()

    preview = edits.delete_node(db, ["free"])

    assert preview["would_delete"]["requirement_links"] == []
    assert preview["would_delete"]["known_issues"] == []
    assert not any("requirement" in n or "known issue" in n for n in preview["notes"])
    assert db.read_bytes() == before

    out = edits.delete_node(db, ["free"], dry_run=False)

    assert out["written"] is True
    assert _node_ids(db) == ["caller", "linked", "other"]
    assert _query(db, "SELECT value FROM meta WHERE key = 'schema_version'") == [(str(version),)]


@pytest.mark.parametrize(
    ("dropped", "empty", "kept"),
    [
        (
            (schema.REQUIREMENT_FTS_TABLE, schema.REQUIREMENT_LINK_TABLE,
             schema.REQUIREMENT_TABLE),
            "requirement_links",
            "known_issues",
        ),
        ((schema.KNOWN_ISSUE_TABLE,), "known_issues", "requirement_links"),
    ],
)
def test_each_list_depends_only_on_its_own_table(
    tmp_path: Path, dropped: tuple[str, ...], empty: str, kept: str
) -> None:
    db = _full(tmp_path)
    with closing(sqlite3.connect(str(db))) as conn, conn:
        for table in dropped:
            conn.execute(f"DROP TABLE {table}")

    impact = edits.delete_node(db, ["linked"])["would_delete"]

    assert impact[empty] == []
    assert len(impact[kept]) == 1


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_missing_graph_is_refused_and_not_created(tmp_path: Path, dry_run: bool) -> None:
    db = tmp_path / "code_graph.db"

    with pytest.raises(edits.EditError, match="no code graph"):
        edits.delete_node(db, ["linked"], dry_run=dry_run)

    assert list(tmp_path.iterdir()) == []


def test_a_preview_of_a_file_that_is_not_a_database_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    db.write_bytes(b"not a database\n" * 100)

    with pytest.raises(
        edits.EditError, match="cannot preview the delete: .*not a code graph"
    ) as caught:
        edits.delete_node(db, ["linked"])

    assert isinstance(caught.value.__cause__, StoreError)
    assert db.read_bytes() == b"not a database\n" * 100
    assert list(tmp_path.iterdir()) == [db]


def _broken_known_issue_table(tmp_path: Path) -> Path:
    db = _full(tmp_path)
    with closing(sqlite3.connect(str(db))) as conn, conn:
        conn.execute(f"ALTER TABLE {schema.KNOWN_ISSUE_TABLE} RENAME COLUMN id TO other_id")
    return db


def test_a_database_error_during_a_preview_is_refused(tmp_path: Path) -> None:
    db = _broken_known_issue_table(tmp_path)
    before = db.read_bytes()

    with pytest.raises(
        edits.EditError, match="cannot preview the delete: no such column"
    ) as caught:
        edits.delete_node(db, ["linked"], dry_run=True)

    assert isinstance(caught.value.__cause__, sqlite3.OperationalError)
    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name]


def test_a_database_error_during_a_delete_leaves_the_graph_unchanged(tmp_path: Path) -> None:
    db = _broken_known_issue_table(tmp_path)
    before = db.read_bytes()

    with pytest.raises(edits.EditError, match="the write failed: no such column") as caught:
        edits.delete_node(db, ["linked"], dry_run=False)

    assert isinstance(caught.value.__cause__, sqlite3.OperationalError)
    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name]


@pytest.mark.parametrize("failing", ["CodeGraph", "_impact"])
def test_an_unexpected_preview_failure_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    db = _full(tmp_path)
    before = db.read_bytes()

    def _boom(*_args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(edit_delete, failing, _boom)

    with pytest.raises(RuntimeError, match="boom"):
        edits.delete_node(db, ["linked"])

    assert db.read_bytes() == before


@pytest.mark.parametrize("fails", [False, True])
def test_the_preview_closes_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    db = _full(tmp_path)
    seen: list[sqlite3.Connection] = []
    real = edit_delete._impact

    def _spy(conn: sqlite3.Connection, ids: list[str]) -> dict[str, Any]:
        seen.append(conn)
        if fails:
            raise sqlite3.OperationalError("disk I/O error")
        return real(conn, ids)

    monkeypatch.setattr(edit_delete, "_impact", _spy)

    if fails:
        with pytest.raises(edits.EditError, match="cannot preview the delete: disk I/O"):
            edits.delete_node(db, ["linked"])
    else:
        edits.delete_node(db, ["linked"])

    [conn] = seen
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def _peer_with_links(tmp_path: Path, *node_ids: str) -> tuple[Path, Path]:
    here = tmp_path / "here"
    here.mkdir()
    db = _build(here, peers="../../there/knowledge/code_graph.db")
    there = tmp_path / "there" / "knowledge" / "code_graph.db"
    links = [
        RequirementLink(kind="implemented-by", target=f"../../here/knowledge/code_graph.db#{n}")
        for n in node_ids
    ]
    writer.build(
        there,
        Meta(codebase="there", generated="2026-08-05"),
        [Node(id="remote", kind="Entity", description="Lives in the peer.")],
        requirements=[_requirement("PEER-1", links)],
    )
    return db, there


def test_the_preview_lists_peer_links_that_name_the_node_without_blocking(
    tmp_path: Path,
) -> None:
    db, there = _peer_with_links(tmp_path, "free", "other")

    preview = edits.delete_node(db, ["free"])

    assert preview["would_delete"]["peer_requirement_links"] == [
        {
            "peer": str(there.resolve()),
            "requirement_id": "PEER-1",
            "node": "free",
            "kind": "implemented-by",
            "target": "../../here/knowledge/code_graph.db#free",
        }
    ]
    assert preview["would_delete"]["requirement_links"] == []
    assert any("peer graph" in n and "turn broken" in n for n in preview["notes"])


def test_the_result_names_the_peer_links_the_delete_breaks(tmp_path: Path) -> None:
    db, there = _peer_with_links(tmp_path, "free", "other")
    peer_bytes = there.read_bytes()

    out = edits.delete_node(db, ["free"], dry_run=False)

    assert out["written"] is True
    assert _node_ids(db) == ["caller", "linked", "other"]
    assert [(r["requirement_id"], r["node"]) for r in out["peer_requirement_links"]] == [
        ("PEER-1", "free")
    ]
    assert any("peer graph" in n for n in out["notes"])
    assert there.read_bytes() == peer_bytes


def test_a_delete_without_peer_links_reports_none(tmp_path: Path) -> None:
    db, _ = _peer_with_links(tmp_path, "other")

    preview = edits.delete_node(db, ["free"])
    out = edits.delete_node(db, ["free"], dry_run=False)

    assert preview["would_delete"]["peer_requirement_links"] == []
    assert out["peer_requirement_links"] == []
    assert not any("peer graph" in n for n in preview["notes"] + out["notes"])
