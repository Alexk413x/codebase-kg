"""Upgrading an existing graph in place, without losing anything.

A repo with an older graph has real work in it. The upgrade must carry every row
across verbatim and only *add* what the current schema knows how to answer.
"""

from __future__ import annotations

import dataclasses
import shutil
import sqlite3
from pathlib import Path

import pytest
from codebase_kg import upgrade, writer
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Reference,
    Requirement,
    RequirementLink,
)
from codebase_kg.schema import SCHEMA_VERSION
from codebase_kg.store import CodeGraph, StoreError
from codebase_kg.writer import build

V3_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "v3"

DOCS = "https://developer.android.com/reference/android/view/TouchDelegate"
PEER = "../../peer/knowledge/code_graph.db#peer_tests"


def _repo_nodes(tmp_path: Path) -> list[Node]:
    src = tmp_path / "src"
    src.mkdir()
    (src / "Feed.kt").write_text("class Feed", encoding="utf-8")
    (src / "Saved.kt").write_text("class Saved", encoding="utf-8")
    return [
        Node(
            id="feed",
            kind="Domain",
            description="Ranks the feed.",
            anchors=[Anchor("src/Feed.kt", "Feed")],
            edges=["saved"],
            section="DOMAIN",
        ),
        Node(
            id="saved",
            kind="Entity",
            description="A saved article.",
            anchors=[Anchor("src/Saved.kt", "Saved")],
        ),
    ]


def _meta() -> Meta:
    return Meta(codebase="x", root="", generated="2026-07-30")


def _v2_graph(tmp_path: Path) -> tuple[Path, Path]:
    """A graph built by the current writer, then rewritten to look like v2.

    Building a genuine v2 file would mean vendoring the old DDL; downgrading a
    current one exercises the same thing the upgrader must cope with — a missing
    `source` table and an older version stamp.
    """
    db = tmp_path / "code_graph.db"
    build(db, _meta(), _repo_nodes(tmp_path))
    _sql(
        db,
        "DROP TABLE source",
        "UPDATE meta SET value = '2' WHERE key = 'schema_version'",
    )
    return tmp_path, db


def _v4_graph(tmp_path: Path) -> Path:
    nodes = _repo_nodes(tmp_path)
    nodes[0].references = [
        Reference(url=DOCS, kind="platform-api", title="TouchDelegate",
                  path="src/Feed.kt", symbol="Feed"),
        Reference(url=DOCS),
    ]
    db = tmp_path / "code_graph.db"
    build(db, _meta(), nodes, source_root=tmp_path, version=4)
    return db


def _requirements() -> list[Requirement]:
    return [
        Requirement(
            id="RULE-1",
            title="The feed keeps saved articles",
            requirement="A saved article stays in the feed.",
            origin="stated",
            acceptance="The feed test lists the saved article.",
            why="Readers lose articles otherwise.",
            status="partial",
            gap="Offline reading is missing.",
            section="Feed",
            links=[
                RequirementLink(kind="tested-by", target=PEER),
                RequirementLink(
                    kind="implemented-by",
                    node_id="feed",
                    fingerprint="ab" * 32,
                    cleared_reason="Read the ranking code.",
                ),
                RequirementLink(
                    kind="implemented-by",
                    node_id="saved",
                    cleared_reason="The article text differs.",
                ),
                RequirementLink(
                    kind="tested-by",
                    target="../other/code_graph.db#checks",
                    fingerprint="0f" * 32,
                    cleared_reason="The peer test run passed.",
                ),
            ],
        ),
        Requirement(
            id="RULE-2",
            title="Ranking is stable",
            requirement="Equal scores keep their order.",
            origin="inferred",
        ),
    ]


def _known_issues() -> list[KnownIssue]:
    return [
        KnownIssue(
            id="ISSUE.1",
            node_id="feed",
            symptom="The feed repeats an article.",
            workaround="Reload the feed.",
            url="https://example.com/issues/1",
            fingerprint="cd" * 32,
            checked_reason="Reproduced in the feed test.",
        ),
        KnownIssue(id="ISSUE.2", node_id="saved", symptom="A long title is cut."),
    ]


def _v5_graph(tmp_path: Path) -> Path:
    db = tmp_path / "code_graph.db"
    build(
        db,
        _meta(),
        _repo_nodes(tmp_path),
        source_root=tmp_path,
        requirements=_requirements(),
        known_issues=_known_issues(),
    )
    return db


def _sql(db: Path, *statements: str) -> None:
    conn = sqlite3.connect(db)
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def _query(db: Path, statement: str) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(statement).fetchall()
    finally:
        conn.close()


def _version(db: Path) -> int:
    return int(_query(db, "SELECT value FROM meta WHERE key = 'schema_version'")[0][0])


def _requirement_rows(db: Path) -> dict[str, list[tuple]]:
    """Every column as stored bytes, so a null and an empty string stay distinct."""
    out: dict[str, list[tuple]] = {}
    for table, order in (
        ("requirement", "id"),
        ("requirement_link", "req_id, kind, coalesce(node_id, target)"),
        ("known_issue", "id"),
    ):
        columns = [r[1] for r in _query(db, f"PRAGMA table_info({table})")]
        selected = ", ".join(f"typeof({c}), CAST({c} AS BLOB)" for c in columns)
        out[table] = _query(db, f"SELECT {selected} FROM {table} ORDER BY {order}")
    return out


def _assert_empty_requirement_tables(db: Path) -> None:
    for table in ("requirement", "requirement_link", "requirement_fts", "known_issue"):
        assert _query(db, f"SELECT count(*) FROM {table}") == [(0,)], table


def test_a_v2_graph_is_refused_by_the_store(tmp_path: Path) -> None:
    _, db = _v2_graph(tmp_path)
    with pytest.raises(StoreError, match="schema v2"):
        CodeGraph(db)


def test_upgrade_preserves_every_node_anchor_and_edge(tmp_path: Path) -> None:
    base, db = _v2_graph(tmp_path)
    assert upgrade.main([str(db), "--source-root", str(base)]) == 0

    g = CodeGraph(db)
    try:
        nodes = {n.id: n for n in g.all_nodes()}
        assert set(nodes) == {"feed", "saved"}
        assert nodes["feed"].edges == ["saved"]
        assert nodes["feed"].description == "Ranks the feed."
        assert nodes["feed"].section == "DOMAIN"
        assert [str(a) for a in nodes["feed"].anchors] == ["src/Feed.kt#Feed"]
        # ...and it gained what v3 adds.
        assert set(g.sources()) == {"src/Feed.kt", "src/Saved.kt"}
    finally:
        g.close()


def test_upgrade_records_the_declaration(tmp_path: Path) -> None:
    base, db = _v2_graph(tmp_path)
    assert (
        upgrade.main(
            [str(db), "--source-root", str(base), "--covers", "src/**/*.kt", "--exempt", "**/Gen*.kt"]
        )
        == 0
    )
    g = CodeGraph(db)
    try:
        assert g.meta.covers == ["src/**/*.kt"]
        assert g.meta.exempt == ["**/Gen*.kt"]
    finally:
        g.close()


def test_upgrading_an_already_current_graph_is_a_no_op(tmp_path: Path, capsys) -> None:
    base, db = _v2_graph(tmp_path)
    upgrade.main([str(db), "--source-root", str(base)])
    before = db.read_bytes()

    assert upgrade.main([str(db)]) == 0
    assert "already schema" in capsys.readouterr().out
    assert db.read_bytes() == before


def test_a_failed_upgrade_leaves_the_original_untouched(tmp_path: Path) -> None:
    base, db = _v2_graph(tmp_path)
    original = db.read_bytes()

    # A ticket reference is rejected by the writer's node contract but not by any
    # CHECK, so it is a violation that can exist in a file yet still fail the
    # rebuild — exactly the case where "nothing was written" has to hold.
    # (Length, by contrast, cannot even be poisoned: the CHECK refuses the UPDATE.)
    _sql(db, "UPDATE node SET description = 'Ranks the feed (ACME-433).' WHERE id = 'feed'")
    poisoned = db.read_bytes()

    assert upgrade.main([str(db), "--source-root", str(base)]) == 1
    assert db.read_bytes() == poisoned != original


def test_the_version_stamp_moves(tmp_path: Path) -> None:
    base, db = _v2_graph(tmp_path)
    upgrade.main([str(db), "--source-root", str(base)])
    assert _version(db) == SCHEMA_VERSION


def test_a_v4_graph_upgrades_to_v5_and_keeps_its_references(tmp_path: Path, capsys) -> None:
    db = _v4_graph(tmp_path)
    assert _version(db) == 4
    assert _query(db, "SELECT name FROM sqlite_master WHERE name = 'requirement'") == []
    references = _query(db, "SELECT * FROM reference ORDER BY node_id, ord")
    sources = _query(db, "SELECT * FROM source ORDER BY path")
    assert len(references) == 2

    assert upgrade.main([str(db), "--source-root", str(tmp_path)]) == 0

    assert "schema v4 -> v5" in capsys.readouterr().out
    assert _version(db) == 5
    assert _query(db, "SELECT * FROM reference ORDER BY node_id, ord") == references
    assert _query(db, "SELECT * FROM source ORDER BY path") == sources
    _assert_empty_requirement_tables(db)


def test_a_v3_graph_upgrades_to_v5_and_loses_nothing(tmp_path: Path, capsys) -> None:
    shutil.copytree(V3_FIXTURE / "src", tmp_path / "src")
    db = tmp_path / "code_graph.db"
    shutil.copyfile(V3_FIXTURE / "code_graph.db", db)
    before = upgrade.read_graph(db)
    assert before.version == 3

    assert upgrade.main([str(db), "--source-root", str(tmp_path)]) == 0

    assert "schema v3 -> v5" in capsys.readouterr().out
    after = upgrade.read_graph(db)
    assert after.version == 5
    assert after.nodes == before.nodes
    assert before.sources.items() <= after.sources.items()
    _assert_empty_requirement_tables(db)
    assert _query(db, "SELECT count(*) FROM reference") == [(0,)]


def test_a_v5_graph_is_already_current_without_force(tmp_path: Path, capsys) -> None:
    db = _v5_graph(tmp_path)
    before = db.read_bytes()

    assert upgrade.main([str(db)]) == 0

    assert "already schema v5" in capsys.readouterr().out
    assert db.read_bytes() == before


@pytest.mark.parametrize("flags", [["--force"], ["--covers", "src/**/*.kt"]])
def test_rebuilding_a_v5_graph_keeps_every_row_byte_for_byte(
    tmp_path: Path, flags: list[str]
) -> None:
    db = _v5_graph(tmp_path)
    before = _requirement_rows(db)
    assert len(before["requirement"]) == 2
    assert len(before["requirement_link"]) == 4
    assert len(before["known_issue"]) == 2
    (tmp_path / "src" / "Feed.kt").write_text("class Feed { fun rank() }", encoding="utf-8")

    assert upgrade.main([str(db), "--source-root", str(tmp_path), *flags]) == 0

    assert _requirement_rows(db) == before
    assert _query(db, "SELECT req_id FROM requirement_fts ORDER BY req_id") == [
        ("RULE-1",),
        ("RULE-2",),
    ]


def test_a_forced_rebuild_leaves_a_null_fingerprint_null(tmp_path: Path) -> None:
    db = _v5_graph(tmp_path)

    assert upgrade.main([str(db), "--source-root", str(tmp_path), "--force"]) == 0

    assert _query(
        db,
        "SELECT coalesce(node_id, target), fingerprint, cleared_reason FROM requirement_link"
        " WHERE fingerprint IS NULL ORDER BY 1",
    ) == [(PEER, None, ""), ("saved", None, "The article text differs.")]
    assert _query(
        db, "SELECT fingerprint, checked_reason FROM known_issue WHERE id = 'ISSUE.2'"
    ) == [(None, "")]


def test_a_rebuild_creates_a_known_issue_table_that_is_absent(tmp_path: Path) -> None:
    db = _v5_graph(tmp_path)
    _sql(db, "DROP TABLE known_issue")
    assert upgrade.read_graph(db).known_issues == []

    assert upgrade.main([str(db), "--force"]) == 0

    assert _query(db, "SELECT count(*) FROM known_issue") == [(0,)]
    assert _query(db, "SELECT count(*) FROM requirement") == [(2,)]


def test_read_graph_returns_the_requirement_and_known_issue_rows(tmp_path: Path) -> None:
    db = _v5_graph(tmp_path)

    graph = upgrade.read_graph(db)

    assert graph.version == SCHEMA_VERSION
    assert graph.meta.codebase == "x"
    assert [n.id for n in graph.nodes] == ["feed", "saved"]
    assert set(graph.sources) == {"src/Feed.kt", "src/Saved.kt"}
    assert graph.known_issues == _known_issues()
    expected = _requirements()
    assert [r.id for r in graph.requirements] == [r.id for r in expected]
    for got, want in zip(graph.requirements, expected, strict=True):
        assert dataclasses.replace(got, links=[]) == dataclasses.replace(want, links=[])
        assert sorted(got.links, key=repr) == sorted(want.links, key=repr)


def test_read_graph_orders_links_independently_of_the_write_order(tmp_path: Path) -> None:
    db = _v5_graph(tmp_path)
    _sql(db, "DELETE FROM requirement_link")
    for kind, node_id in (
        ("tested-by", "feed"),
        ("implemented-by", "saved"),
        ("implemented-by", "feed"),
    ):
        _sql(
            db,
            "INSERT INTO requirement_link (req_id, kind, node_id)"
            f" VALUES ('RULE-2', '{kind}', '{node_id}')",
        )

    links = upgrade.read_graph(db).requirements[1].links

    assert [(link.kind, link.node_id) for link in links] == [
        ("implemented-by", "feed"),
        ("implemented-by", "saved"),
        ("tested-by", "feed"),
    ]


def test_graph_contents_is_frozen(tmp_path: Path) -> None:
    graph = upgrade.read_graph(_v4_graph(tmp_path))
    assert graph.requirements == []
    assert graph.known_issues == []
    with pytest.raises(dataclasses.FrozenInstanceError):
        graph.version = 5  # type: ignore[misc]


def test_read_any_version_still_returns_four_values(tmp_path: Path) -> None:
    db = _v5_graph(tmp_path)
    graph = upgrade.read_graph(db)

    result = upgrade.read_any_version(db)

    assert result == (graph.version, graph.meta, graph.nodes, graph.sources)


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (["DROP TABLE requirement_link"], "requirement_link"),
        (
            [
                "PRAGMA ignore_check_constraints = ON",
                "UPDATE requirement SET status = 'bogus' WHERE id = 'RULE-1'",
            ],
            "bogus",
        ),
        (["ALTER TABLE known_issue DROP COLUMN url"], "cannot read"),
        (["DELETE FROM requirement WHERE id = 'RULE-1'"], "RULE-1"),
        (["UPDATE meta SET value = 'five' WHERE key = 'schema_version'"], "five"),
    ],
)
def test_unreadable_rows_refuse_the_upgrade_and_write_nothing(
    tmp_path: Path, capsys, damage: list[str], message: str
) -> None:
    db = _v5_graph(tmp_path)
    _sql(db, *damage)
    damaged = db.read_bytes()

    with pytest.raises(upgrade.UpgradeError, match=message):
        upgrade.read_graph(db)
    assert upgrade.main([str(db), "--force"]) == 1

    assert message in capsys.readouterr().err
    assert db.read_bytes() == damaged


def test_a_missing_graph_is_reported(tmp_path: Path, capsys) -> None:
    assert upgrade.main([str(tmp_path / "absent.db")]) == 1
    assert "no graph at" in capsys.readouterr().err


def test_a_file_that_is_not_a_database_is_reported(tmp_path: Path, capsys) -> None:
    db = tmp_path / "code_graph.db"
    db.write_bytes(b"not a database" * 100)

    assert upgrade.main([str(db)]) == 1

    assert "not a code graph database" in capsys.readouterr().err
    assert db.read_bytes() == b"not a database" * 100


def test_a_path_that_cannot_be_opened_is_reported(tmp_path: Path) -> None:
    with pytest.raises(upgrade.UpgradeError, match="cannot open"):
        upgrade.read_graph(tmp_path / "absent.db")


def test_a_newer_graph_is_refused(tmp_path: Path, capsys) -> None:
    db = _v5_graph(tmp_path)
    _sql(db, f"UPDATE meta SET value = '{SCHEMA_VERSION + 1}' WHERE key = 'schema_version'")
    before = db.read_bytes()

    assert upgrade.main([str(db), "--force"]) == 1

    assert "newer" in capsys.readouterr().err
    assert db.read_bytes() == before


def test_a_newer_graph_is_refused_before_any_row_is_read(tmp_path: Path, capsys) -> None:
    db = _v5_graph(tmp_path)
    _sql(db, f"UPDATE meta SET value = '{SCHEMA_VERSION + 1}' WHERE key = 'schema_version'")
    _sql(db, "DROP TABLE anchor")
    before = db.read_bytes()

    with pytest.raises(upgrade.UpgradeError, match=r"newer than the v5 .*update the plugin"):
        upgrade.read_graph(db)
    assert upgrade.main([str(db)]) == 1

    err = capsys.readouterr().err
    assert "newer than the v5" in err
    assert "cannot read" not in err
    assert db.read_bytes() == before


@pytest.mark.parametrize(
    "error", [OSError("disk full"), sqlite3.IntegrityError("constraint"), RuntimeError("boom")]
)
def test_an_unexpected_write_failure_is_reported(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    db = _v4_graph(tmp_path)
    before = db.read_bytes()

    def fail(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(writer, "build", fail)

    assert upgrade.main([str(db)]) == 1

    err = capsys.readouterr().err
    assert f"upgrade failed: {type(error).__name__}: {error}" in err
    assert "Nothing was written" in err
    assert db.read_bytes() == before
