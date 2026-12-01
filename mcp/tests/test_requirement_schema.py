"""The `requirement` and `known_issue` tables of SCHEMA.md §14 and §15."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from codebase_kg.schema import (
    DDL,
    KNOWN_ISSUE_DDL,
    KNOWN_ISSUE_TABLE,
    MIN_READABLE_VERSION,
    REFERENCE_DDL,
    REFERENCE_VERSION,
    REQUIREMENT_DDL,
    REQUIREMENT_FTS_TABLE,
    REQUIREMENT_LINK_TABLE,
    REQUIREMENT_TABLE,
    SCHEMA_VERSION,
    ensure_requirement_tables,
    has_known_issue_table,
    has_requirement_table,
)

SPEC = Path(__file__).resolve().parents[2] / "SCHEMA.md"
TABLES = ["requirement", "requirement_link", "requirement_fts", "known_issue"]
INDEXES = {
    "requirement_link_key",
    "requirement_link_node",
    "requirement_link_target",
    "known_issue_node",
}
V4_DDL = DDL.replace(REQUIREMENT_DDL, "").replace(KNOWN_ISSUE_DDL, "")
V3_DDL = V4_DDL.replace(REFERENCE_DDL, "")
SHA = "0123456789abcdef" * 4
BAD_FINGERPRINTS = [
    pytest.param("", id="empty"),
    pytest.param(SHA[:-1], id="too-short"),
    pytest.param(SHA + "0", id="too-long"),
    pytest.param(SHA.upper(), id="uppercase"),
    pytest.param("g" + SHA[1:], id="non-hex"),
]
BAD_IDS = ["", " ", "a b", "a/b", "a#b"]
GOOD_IDS = ["RULE-66", "a_b.c", "7"]


def _connect(ddl: str) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(ddl)
    conn.execute("INSERT INTO node (id, kind) VALUES ('a', 'K')")
    conn.execute("INSERT INTO node (id, kind) VALUES ('b', 'K')")
    conn.commit()
    return conn


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = _connect(DDL)
    _requirement(c, id="R1")
    yield c
    c.close()


@pytest.fixture
def v4() -> Iterator[sqlite3.Connection]:
    c = _connect(V4_DDL)
    c.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '4')")
    c.commit()
    yield c
    c.close()


def _insert(conn: sqlite3.Connection, table: str, cols: dict[str, object]) -> None:
    keys = ", ".join(cols)
    marks = ", ".join("?" * len(cols))
    conn.execute(f"INSERT INTO {table} ({keys}) VALUES ({marks})", tuple(cols.values()))


def _requirement(conn: sqlite3.Connection, **cols: object) -> None:
    row = {"id": "R2", "title": "T", "requirement": "It holds.", "origin": "stated"}
    _insert(conn, "requirement", row | cols)


def _link(conn: sqlite3.Connection, **cols: object) -> None:
    row: dict[str, object] = {"req_id": "R1", "kind": "implemented-by"}
    if "node_id" not in cols and "target" not in cols:
        row["node_id"] = "a"
    _insert(conn, "requirement_link", row | cols)


def _issue(conn: sqlite3.Connection, **cols: object) -> None:
    row = {"id": "K1", "node_id": "a", "symptom": "It crashes."}
    _insert(conn, "known_issue", row | cols)


def _count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _names(conn: sqlite3.Connection, kind: str) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))
    return {r[0] for r in rows}


def _schema(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT type, name, sql FROM sqlite_master"
            " WHERE name LIKE 'requirement%' OR name LIKE 'known_issue%' ORDER BY type, name"
        )
    ]


def _spec_sql(heading: str) -> str:
    section = SPEC.read_text(encoding="utf-8").split(f"\n{heading}", 1)[1]
    found = re.search(r"```sql\n(.*?)```", section, re.DOTALL)
    assert found is not None
    return found.group(1)


def test_versions() -> None:
    assert SCHEMA_VERSION == 5
    assert MIN_READABLE_VERSION == 3
    assert REFERENCE_VERSION == 4
    assert MIN_READABLE_VERSION < REFERENCE_VERSION < SCHEMA_VERSION


def test_table_name_constants() -> None:
    assert [
        REQUIREMENT_TABLE,
        REQUIREMENT_LINK_TABLE,
        REQUIREMENT_FTS_TABLE,
        KNOWN_ISSUE_TABLE,
    ] == TABLES


@pytest.mark.parametrize(
    ("ddl", "heading"),
    [(REQUIREMENT_DDL, "### 14.1 Tables"), (KNOWN_ISSUE_DDL, "## 15. `known_issue`")],
)
def test_ddl_is_the_spec_text(ddl: str, heading: str) -> None:
    assert ddl == _spec_sql(heading)


@pytest.mark.parametrize("ddl", [REQUIREMENT_DDL, KNOWN_ISSUE_DDL])
def test_ddl_is_one_standalone_substring(ddl: str) -> None:
    assert ddl.endswith("\n")
    assert DDL.count(ddl) == 1


def test_ddl_order() -> None:
    positions = [
        DDL.index(REFERENCE_DDL),
        DDL.index(REQUIREMENT_DDL),
        DDL.index(KNOWN_ISSUE_DDL),
        DDL.index("CREATE VIRTUAL TABLE node_fts"),
    ]
    assert positions == sorted(positions)


def test_fresh_build_creates_every_table_and_index(conn: sqlite3.Connection) -> None:
    assert {*TABLES, "node_fts"} <= _names(conn, "table")
    assert INDEXES <= _names(conn, "index")


@pytest.mark.parametrize("ddl", [V3_DDL, V4_DDL], ids=["v3", "v4"])
def test_older_shape_has_none_of_the_new_objects(ddl: str) -> None:
    older = _connect(ddl)
    try:
        assert _schema(older) == []
        assert "node_fts" in _names(older, "table")
        assert not has_requirement_table(older)
        assert not has_known_issue_table(older)
    finally:
        older.close()


def test_requirement_fts_indexes_text(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO requirement_fts (req_id, text) VALUES ('R1', 'recovery path')")
    rows = conn.execute(
        "SELECT req_id FROM requirement_fts WHERE requirement_fts MATCH 'recov*'"
    ).fetchall()
    assert rows == [("R1",)]


def test_requirement_defaults(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT acceptance, why, status, gap, section FROM requirement WHERE id = 'R1'"
    ).fetchone()
    assert row == ("", "", "planned", "", "")


@pytest.mark.parametrize(
    "cols",
    [
        *({"id": i} for i in GOOD_IDS),
        {"title": "t" * 240},
        {"status": "planned", "gap": "Missing."},
        {"status": "partial", "gap": "Missing."},
        {"status": "done"},
        {"origin": "inferred"},
    ],
)
def test_good_requirement_is_stored(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    _requirement(conn, **cols)
    assert _count(conn, "requirement") == 2


@pytest.mark.parametrize(
    "cols",
    [
        *({"id": i} for i in BAD_IDS),
        {"title": ""},
        {"title": "t" * 241},
        {"requirement": ""},
        {"status": "blocked"},
        {"status": ""},
        {"status": "done", "gap": "Missing."},
        {"origin": "guessed"},
        {"origin": ""},
    ],
)
def test_bad_requirement_is_refused(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _requirement(conn, **cols)


def test_duplicate_requirement_id_is_refused(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _requirement(conn, id="R1")


@pytest.mark.parametrize(
    "cols",
    [
        {"node_id": "a"},
        {"kind": "tested-by"},
        {"target": "other.db#node"},
        {"fingerprint": SHA, "cleared_reason": "Tests pass."},
        {"cleared_reason": "Read the code."},
    ],
)
def test_good_link_is_stored(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    _link(conn, **cols)
    assert _count(conn, "requirement_link") == 1


@pytest.mark.parametrize(
    "cols",
    [
        {"kind": "documented-by"},
        {"kind": ""},
        {"node_id": "a", "target": "other.db#node"},
        {"node_id": None, "target": None},
        {"target": "#node"},
        {"target": "other.db"},
        {"target": ""},
        {"fingerprint": SHA},
        {"fingerprint": SHA, "cleared_reason": ""},
    ],
)
def test_bad_link_is_refused(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _link(conn, **cols)


@pytest.mark.parametrize("fingerprint", BAD_FINGERPRINTS)
def test_bad_link_fingerprint_is_refused(conn: sqlite3.Connection, fingerprint: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _link(conn, fingerprint=fingerprint, cleared_reason="Read the code.")


@pytest.mark.parametrize("cols", [{"node_id": "ghost"}, {"req_id": "ghost"}])
def test_link_to_a_missing_row_is_refused(
    conn: sqlite3.Connection, cols: dict[str, object]
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        _link(conn, **cols)


def test_deleting_a_linked_node_is_refused(conn: sqlite3.Connection) -> None:
    _link(conn, node_id="a")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("DELETE FROM node WHERE id = 'a'")
    assert _count(conn, "node") == 2


def test_deleting_a_requirement_deletes_its_links(conn: sqlite3.Connection) -> None:
    _requirement(conn, id="R2")
    _link(conn, node_id="a")
    _link(conn, target="other.db#node")
    _link(conn, req_id="R2")
    conn.execute("DELETE FROM requirement WHERE id = 'R1'")
    assert conn.execute("SELECT req_id FROM requirement_link").fetchall() == [("R2",)]


@pytest.mark.parametrize("end", [{"node_id": "a"}, {"target": "other.db#node"}])
def test_duplicate_link_is_refused(conn: sqlite3.Connection, end: dict[str, object]) -> None:
    _link(conn, **end)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _link(conn, **end)


@pytest.mark.parametrize("end", [{"node_id": "a"}, {"target": "other.db#node"}])
def test_one_end_may_carry_both_kinds(
    conn: sqlite3.Connection, end: dict[str, object]
) -> None:
    _link(conn, kind="implemented-by", **end)
    _link(conn, kind="tested-by", **end)
    assert _count(conn, "requirement_link") == 2


def test_known_issue_defaults(conn: sqlite3.Connection) -> None:
    _issue(conn)
    row = conn.execute(
        "SELECT workaround, url, fingerprint, checked_reason FROM known_issue"
    ).fetchone()
    assert row == ("", "", None, "")


@pytest.mark.parametrize(
    "cols",
    [
        *({"id": i} for i in GOOD_IDS),
        {"fingerprint": SHA, "checked_reason": "Reproduced."},
        {"checked_reason": "Reproduced."},
    ],
)
def test_good_known_issue_is_stored(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    _issue(conn, **cols)
    assert _count(conn, "known_issue") == 1


@pytest.mark.parametrize(
    "cols",
    [
        *({"id": i} for i in BAD_IDS),
        {"symptom": ""},
        {"node_id": None},
        {"fingerprint": SHA},
        {"fingerprint": SHA, "checked_reason": ""},
    ],
)
def test_bad_known_issue_is_refused(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _issue(conn, **cols)


@pytest.mark.parametrize("fingerprint", BAD_FINGERPRINTS)
def test_bad_known_issue_fingerprint_is_refused(
    conn: sqlite3.Connection, fingerprint: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _issue(conn, fingerprint=fingerprint, checked_reason="Reproduced.")


def test_known_issue_on_a_missing_node_is_refused(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        _issue(conn, node_id="ghost")


def test_deleting_a_node_with_a_known_issue_is_refused(conn: sqlite3.Connection) -> None:
    _issue(conn, node_id="a")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("DELETE FROM node WHERE id = 'a'")
    assert _count(conn, "node") == 2


def test_probes_are_true_on_a_fresh_build(conn: sqlite3.Connection) -> None:
    assert has_requirement_table(conn)
    assert has_known_issue_table(conn)


@pytest.mark.parametrize(
    ("dropped", "expected"),
    [("requirement", (False, True)), ("known_issue", (True, False))],
)
def test_each_probe_reads_its_own_table(
    conn: sqlite3.Connection, dropped: str, expected: tuple[bool, bool]
) -> None:
    conn.execute("DELETE FROM requirement")
    conn.execute(f"DROP TABLE {dropped}")
    assert (has_requirement_table(conn), has_known_issue_table(conn)) == expected


@pytest.mark.parametrize("ddl", [V3_DDL, V4_DDL], ids=["v3", "v4"])
def test_ensure_upgrades_an_older_shape_to_the_fresh_schema(
    ddl: str, conn: sqlite3.Connection
) -> None:
    older = _connect(ddl)
    try:
        older.execute("BEGIN")
        assert ensure_requirement_tables(older) == TABLES
        older.commit()
        assert has_requirement_table(older)
        assert has_known_issue_table(older)
        assert INDEXES <= _names(older, "index")
        assert _schema(older) == _schema(conn)
    finally:
        older.close()


def test_ensure_is_idempotent(v4: sqlite3.Connection) -> None:
    ensure_requirement_tables(v4)
    before = _schema(v4)
    assert ensure_requirement_tables(v4) == []
    assert _schema(v4) == before


def test_ensure_creates_nothing_on_a_fresh_build(conn: sqlite3.Connection) -> None:
    assert ensure_requirement_tables(conn) == []


@pytest.mark.parametrize("missing", ["requirement_link", "requirement_fts", "known_issue"])
def test_ensure_creates_only_the_missing_table(
    conn: sqlite3.Connection, missing: str
) -> None:
    before = _schema(conn)
    conn.execute(f"DROP TABLE {missing}")
    assert ensure_requirement_tables(conn) == [missing]
    assert _schema(conn) == before


@pytest.mark.parametrize("index", sorted(INDEXES))
def test_ensure_restores_a_missing_index(conn: sqlite3.Connection, index: str) -> None:
    before = _schema(conn)
    conn.execute(f"DROP INDEX {index}")
    assert ensure_requirement_tables(conn) == []
    assert _schema(conn) == before


def test_ensure_works_with_a_row_factory(v4: sqlite3.Connection) -> None:
    v4.row_factory = sqlite3.Row
    assert ensure_requirement_tables(v4) == TABLES
    assert ensure_requirement_tables(v4) == []


def test_ensure_leaves_the_transaction_to_the_caller(v4: sqlite3.Connection) -> None:
    v4.execute("BEGIN")
    ensure_requirement_tables(v4)
    assert v4.in_transaction
    v4.rollback()
    assert _schema(v4) == []


def test_ensure_does_not_write_meta(v4: sqlite3.Connection) -> None:
    ensure_requirement_tables(v4)
    assert v4.execute("SELECT key, value FROM meta").fetchall() == [("schema_version", "4")]


def test_ensure_raises_on_a_read_only_connection(v4: sqlite3.Connection) -> None:
    v4.execute("PRAGMA query_only = ON")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        ensure_requirement_tables(v4)
    assert _schema(v4) == []


@pytest.mark.parametrize(
    "probe", [ensure_requirement_tables, has_requirement_table, has_known_issue_table]
)
def test_a_closed_connection_raises(probe: Callable[[sqlite3.Connection], object]) -> None:
    closed = sqlite3.connect(":memory:")
    closed.close()
    with pytest.raises(sqlite3.ProgrammingError):
        probe(closed)
