"""An edit keeps a graph's rows, lands at the version stamped on its copy, and blocks new damage."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import (
    build,
    edit_core,
    edit_nodes,
    edits,
    export,
    tools,
    upgrade,
    writer,
)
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

PEER = "../peer/knowledge/code_graph.db"
GONE = f"{PEER}#gone"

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
            RequirementLink(
                kind="tested-by",
                target=f"{PEER}#suite",
                cleared_reason="The fingerprint was cleared after a rename.",
            ),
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
                target=f"{PEER}#exporter",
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
    KnownIssue(
        id="KI-3",
        node_id="b",
        symptom="The reader drops a byte order mark.",
        checked_reason="The fingerprint was cleared after an edit.",
    ),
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


def _rebaseline(db: Path) -> dict:
    (db.parent.parent / "src" / "A.kt").write_text("class A { }\n", encoding="utf-8")
    return edits.upsert_node(db, [{"id": "a", "rebaseline": True}])


def _delete_unlinked_node(db: Path) -> dict:
    return edits.delete_node(db, ["a"], dry_run=False)


def _export_then_build(db: Path, tmp_path: Path) -> bytes:
    document = tmp_path / "export.json"
    out = tmp_path / "rebuilt" / "code_graph.db"
    assert export.main([str(db), "-o", str(document)]) == 0
    assert build.main([str(document), "-o", str(out), "--no-hash"]) == 0
    return out.read_bytes()


def _assert_only_the_graph(db: Path) -> None:
    assert [p.name for p in db.parent.iterdir()] == [db.name]


@pytest.mark.parametrize("edit", [_revise, _rebaseline, _delete_unlinked_node])
def test_an_edit_to_a_v5_graph_keeps_requirement_and_known_issue_rows(
    tmp_path: Path, edit: Callable[[Path], dict]
) -> None:
    db = _build(tmp_path, 5, requirements=REQUIREMENTS, known_issues=KNOWN_ISSUES)
    before = _rows(db)
    assert [len(before[table]) for table in ROW_QUERIES] == [2, 4, 3, 2]

    result = edit(db)

    assert result["written"] is True
    assert _version(db) == "5"
    assert _rows(db) == before
    assert _query(
        db, "SELECT fingerprint, cleared_reason FROM requirement_link"
        " ORDER BY req_id, kind"
    ) == [
        ("a" * 64, "Read the code of the linked node."),
        (None, "The fingerprint was cleared after a rename."),
        ("b" * 64, "The peer suite passes."),
        (None, ""),
    ]
    assert _query(db, "SELECT fingerprint, checked_reason FROM known_issue ORDER BY id") == [
        ("c" * 64, "Reproduced with a locked file."),
        (None, ""),
        (None, "The fingerprint was cleared after an edit."),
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


@pytest.mark.parametrize("version", [3, 4])
def test_an_apply_that_ensures_requirement_tables_lands_a_v5_graph(
    tmp_path: Path, version: int
) -> None:
    db = _build(tmp_path, version)

    result = edit_core.apply(db, edit_nodes.ensure_requirement_tables)

    assert result["written"] is True
    assert upgrade.read_graph(db).version == 5
    assert _version(db) == "5"
    assert REQUIREMENT_TABLES <= _tables(db)
    _assert_only_the_graph(db)
    assert db.read_bytes() == _export_then_build(db, tmp_path)


@pytest.mark.parametrize("version", [3, 4])
def test_rows_written_with_the_v5_stamp_land_in_the_rebuild(
    tmp_path: Path, version: int
) -> None:
    db = _build(tmp_path, version)
    (tmp_path / "direct").mkdir()
    direct = _build(
        tmp_path / "direct", 5, requirements=REQUIREMENTS, known_issues=KNOWN_ISSUES
    )

    def mutate(conn: sqlite3.Connection) -> list[edit_core.Change]:
        changes = edit_nodes.ensure_requirement_tables(conn)
        writer.insert_requirements(conn, REQUIREMENTS)
        writer.insert_known_issues(conn, KNOWN_ISSUES)
        return changes

    result = edit_core.apply(db, mutate)

    assert result["written"] is True
    assert _version(db) == "5"
    assert _rows(db) == _rows(direct)
    assert db.read_bytes() == _export_then_build(db, tmp_path)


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
    _assert_only_the_graph(db)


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
    _assert_only_the_graph(db)


def _report(**overrides: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "counterpart_issues": [],
        "description_issues": [],
        "anchor_issues": [],
        "external_link_issues": [],
        "reference_issues": [],
        "coverage": {},
    }
    report.update(overrides)
    return report


def _link_issue(
    state: str = "broken",
    *,
    end: tuple[str, str] = ("target", GONE),
    message: str = "the peer has no such node",
) -> dict[str, Any]:
    key, value = end
    return {
        "req_id": "RULE-1",
        "kind": "tested-by",
        key: value,
        "state": state,
        "message": message,
        "severity": "error" if state == "broken" else "warning",
    }


@pytest.mark.parametrize("end", [("node", "b"), ("target", GONE)])
def test_a_broken_requirement_link_is_a_blocking_finding(end: tuple[str, str]) -> None:
    report = _report(requirement_issues=[_link_issue(end=end)])

    assert edit_core._blocking(report) == {f"requirement RULE-1 tested-by {end[1]}: broken"}


@pytest.mark.parametrize("state", ["suspect", "unconfirmed", "unverifiable"])
def test_an_advisory_requirement_link_state_never_blocks(state: str) -> None:
    report = _report(requirement_issues=[_link_issue(state)])

    assert edit_core._blocking(report) == set()


def test_a_report_without_requirement_issues_still_works() -> None:
    report = _report(description_issues=[{"node": "a", "issue": "carries a date"}])

    assert edit_core._blocking(report) == {"description a: carries a date"}


def test_a_reworded_message_is_not_a_new_finding() -> None:
    before = _report(requirement_issues=[_link_issue(message="first wording")])
    after = _report(requirement_issues=[_link_issue(message="second wording")])

    assert edit_core._blocking(before) == edit_core._blocking(after)
    assert edit_core._new_findings(before, after) == []


@pytest.fixture
def link_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """The message names the file validated, so it differs between the graph and its copy."""
    real = tools.kg_validate

    def validate(graph: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        report = real(graph, *args, **kwargs)
        rows = _query(
            graph.path,
            "SELECT req_id, kind, target FROM requirement_link WHERE target IS NOT NULL"
            " ORDER BY req_id, kind, target",
        )
        report["requirement_issues"] = [
            {
                "req_id": req_id,
                "kind": kind,
                "target": target,
                "state": "broken" if target.endswith("#gone") else "suspect",
                "message": f"checked in {graph.path.name}",
                "severity": "error" if target.endswith("#gone") else "warning",
            }
            for req_id, kind, target in rows
        ]
        return report

    monkeypatch.setattr(tools, "kg_validate", validate)


def _add_link(target: str) -> edit_core.Mutate:
    def mutate(conn: sqlite3.Connection) -> list[edit_core.Change]:
        conn.execute(
            "INSERT INTO requirement_link (req_id, kind, target)"
            " VALUES ('RULE-1', 'implemented-by', ?)",
            (target,),
        )
        return [edit_core.Change("requirement_link", f"RULE-1 {target}", "created")]

    return mutate


def _with_broken_link() -> list[Requirement]:
    return [
        Requirement(
            id="RULE-1",
            title="Recovery keeps the stored data",
            requirement="Recovery keeps the stored data on every path.",
            origin="stated",
            links=[RequirementLink(kind="tested-by", target=GONE)],
        )
    ]


@pytest.mark.usefixtures("link_report")
@pytest.mark.parametrize("requirements", [REQUIREMENTS, _with_broken_link()])
def test_a_new_broken_link_refuses_the_write(
    tmp_path: Path, requirements: list[Requirement]
) -> None:
    db = _build(tmp_path, 5, requirements=requirements)
    before = db.read_bytes()
    finding = f"requirement RULE-1 implemented-by {GONE}: broken"

    with pytest.raises(edit_core.EditError, match=re.escape(f"New findings: {finding}")):
        edit_core.apply(db, _add_link(GONE))

    assert db.read_bytes() == before
    _assert_only_the_graph(db)


@pytest.mark.usefixtures("link_report")
def test_a_broken_link_present_before_the_write_does_not_block(tmp_path: Path) -> None:
    db = _build(tmp_path, 5, requirements=_with_broken_link())
    before = _rows(db)

    result = _revise(db)

    assert result["written"] is True
    assert result["validation"]["ok_after"] is result["validation"]["ok_before"]
    assert result["validation"]["new_findings"] == []
    assert _description(db) == "Revised."
    assert _rows(db) == before


@pytest.mark.usefixtures("link_report")
def test_a_new_suspect_link_does_not_block(tmp_path: Path) -> None:
    db = _build(tmp_path, 5, requirements=REQUIREMENTS)

    result = edit_core.apply(db, _add_link(f"{PEER}#changed"))

    assert result["written"] is True
    assert result["validation"]["new_findings"] == []
    assert len(_query(db, ROW_QUERIES["requirement_link"])) == 5
