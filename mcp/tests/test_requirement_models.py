"""Requirement, requirement link and known issue dataclasses (SCHEMA.md §14, §15)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import FrozenInstanceError, fields
from typing import Any

import pytest
from codebase_kg.models import (
    KnownIssue,
    Requirement,
    RequirementFormatError,
    RequirementLink,
)

DIGEST = "0123456789abcdef" * 4

REQUIREMENT_COLUMNS = (
    "id", "title", "requirement", "acceptance", "why", "status", "gap", "origin", "section",
)
LINK_COLUMNS = ("req_id", "kind", "node_id", "target", "fingerprint", "cleared_reason")
ISSUE_COLUMNS = (
    "id", "node_id", "symptom", "workaround", "url", "fingerprint", "checked_reason",
)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    yield db
    db.close()


def stored_row(
    conn: sqlite3.Connection, table: str, columns: tuple[str, ...], values: dict[str, object]
) -> sqlite3.Row:
    conn.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
    conn.execute(
        f"INSERT INTO {table} VALUES ({', '.join('?' for _ in columns)})",
        [values[c] for c in columns],
    )
    return conn.execute(f"SELECT * FROM {table}").fetchone()


def requirement(**overrides: object) -> Requirement:
    values: dict[str, object] = {
        "id": "RULE-66", "title": "Recovery keeps the data",
        "requirement": "A lost run returns by Back.", "origin": "stated",
    }
    values.update(overrides)
    return Requirement(**values)  # type: ignore[arg-type]


def link(**overrides: object) -> RequirementLink:
    values: dict[str, object] = {"kind": "implemented-by", "node_id": "replay_recover"}
    values.update(overrides)
    return RequirementLink(**values)  # type: ignore[arg-type]


def issue(**overrides: object) -> KnownIssue:
    values: dict[str, object] = {"id": "KI-1", "node_id": "feed", "symptom": "The list flickers."}
    values.update(overrides)
    return KnownIssue(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("model", "columns"),
    [
        (Requirement, (*REQUIREMENT_COLUMNS, "links")),
        (RequirementLink, LINK_COLUMNS[1:]),
        (KnownIssue, ISSUE_COLUMNS),
    ],
)
def test_field_names_equal_column_names(model: type, columns: tuple[str, ...]) -> None:
    assert {f.name for f in fields(model)} == set(columns)


def test_positional_order_matches_the_contract() -> None:
    assert [f.name for f in fields(RequirementLink)] == [
        "kind", "node_id", "target", "fingerprint", "cleared_reason",
    ]
    assert [f.name for f in fields(Requirement)] == [
        "id", "title", "requirement", "origin", "acceptance", "why", "status", "gap",
        "section", "links",
    ]
    assert [f.name for f in fields(KnownIssue)] == [
        "id", "node_id", "symptom", "workaround", "url", "fingerprint", "checked_reason",
    ]


def test_requirement_from_row(conn: sqlite3.Connection) -> None:
    values: dict[str, Any] = {
        "id": "RULE-66", "title": "Recovery keeps the data",
        "requirement": "A lost run returns by Back.", "acceptance": "test_replay passes",
        "why": "Data loss.", "status": "partial", "gap": "Relaunch path.",
        "origin": "inferred", "section": "Recovery",
    }
    row = stored_row(conn, "requirement", REQUIREMENT_COLUMNS, values)
    loaded = Requirement.from_row(row)
    assert loaded == Requirement(**values)
    assert loaded.links == []


def test_requirement_from_row_takes_links(conn: sqlite3.Connection) -> None:
    values: dict[str, object] = dict.fromkeys(REQUIREMENT_COLUMNS, "")
    values.update(id="R1", title="T", requirement="Must hold.", status="done", origin="stated")
    row = stored_row(conn, "requirement", REQUIREMENT_COLUMNS, values)
    links = [link()]
    assert Requirement.from_row(row, links=links).links == links


@pytest.mark.parametrize(
    "values",
    [
        {
            "req_id": "RULE-66", "kind": "implemented-by", "node_id": "replay_recover",
            "target": None, "fingerprint": None, "cleared_reason": "",
        },
        {
            "req_id": "RULE-66", "kind": "tested-by", "node_id": None,
            "target": "../peer/knowledge/code_graph.db#tests_replay",
            "fingerprint": DIGEST, "cleared_reason": " test run 12 passed ",
        },
    ],
)
def test_link_from_row(conn: sqlite3.Connection, values: dict[str, object]) -> None:
    row = stored_row(conn, "requirement_link", LINK_COLUMNS, values)
    expected = {k: v for k, v in values.items() if k != "req_id"}
    assert RequirementLink.from_row(row) == RequirementLink(**expected)  # type: ignore[arg-type]


@pytest.mark.parametrize(("fingerprint", "reason"), [(None, ""), (DIGEST, "read the code")])
def test_known_issue_from_row(
    conn: sqlite3.Connection, fingerprint: str | None, reason: str
) -> None:
    values = {
        "id": "KI-1", "node_id": "feed", "symptom": "The list flickers.",
        "workaround": "Scroll twice.", "url": "https://example.com/issues/1",
        "fingerprint": fingerprint, "checked_reason": reason,
    }
    row = stored_row(conn, "known_issue", ISSUE_COLUMNS, values)
    assert KnownIssue.from_row(row) == KnownIssue(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("model", "table", "columns"),
    [
        (Requirement, "requirement", REQUIREMENT_COLUMNS),
        (RequirementLink, "requirement_link", LINK_COLUMNS),
        (KnownIssue, "known_issue", ISSUE_COLUMNS),
    ],
)
def test_from_row_refuses_a_row_without_the_columns(
    conn: sqlite3.Connection,
    model: type[Requirement | RequirementLink | KnownIssue],
    table: str,
    columns: tuple[str, ...],
) -> None:
    row = stored_row(conn, table, columns[:1], {columns[0]: "x"})
    with pytest.raises(IndexError):
        model.from_row(row)


def test_from_row_refuses_a_stored_row_that_breaks_a_check(conn: sqlite3.Connection) -> None:
    values = {
        "req_id": "R1", "kind": "implemented-by", "node_id": None, "target": None,
        "fingerprint": None, "cleared_reason": "",
    }
    row = stored_row(conn, "requirement_link", LINK_COLUMNS, values)
    with pytest.raises(RequirementFormatError):
        RequirementLink.from_row(row)


def test_link_defaults() -> None:
    built = RequirementLink("tested-by", "n")
    assert (built.node_id, built.target, built.fingerprint, built.cleared_reason) == (
        "n", None, None, "",
    )


def test_requirement_defaults() -> None:
    built = Requirement("R1", "T", "Must hold.", "stated")
    assert (built.acceptance, built.why, built.status, built.gap, built.section) == (
        "", "", "planned", "", "",
    )
    assert built.links == []


def test_requirement_links_default_is_fresh_per_instance() -> None:
    assert requirement().links is not requirement().links


def test_known_issue_defaults() -> None:
    built = KnownIssue("KI-1", "feed", "It breaks.")
    assert (built.workaround, built.url, built.fingerprint, built.checked_reason) == (
        "", "", None, "",
    )


@pytest.mark.parametrize("model", [requirement(), link(), issue()])
def test_instances_are_frozen(model: object) -> None:
    with pytest.raises(FrozenInstanceError):
        model.fingerprint = None  # type: ignore[attr-defined]


def test_format_error_is_a_value_error() -> None:
    assert issubclass(RequirementFormatError, ValueError)


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "implemented-by"},
        {"kind": "tested-by"},
        {"node_id": None, "target": "peer.db#node"},
        {"node_id": None, "target": "p#"},
        {"fingerprint": DIGEST, "cleared_reason": "read the code"},
        {"cleared_reason": "kept without a fingerprint"},
    ],
)
def test_link_accepts(overrides: dict[str, object]) -> None:
    link(**overrides)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"kind": "uses"}, "kind"),
        ({"kind": ""}, "kind"),
        ({"target": "peer.db#node"}, "exactly one"),
        ({"node_id": None}, "exactly one"),
        ({"node_id": None, "target": "peer.db"}, "target"),
        ({"node_id": None, "target": "#node"}, "target"),
        ({"node_id": None, "target": ""}, "target"),
        ({"fingerprint": "abc", "cleared_reason": "r"}, "fingerprint"),
        ({"fingerprint": DIGEST.upper(), "cleared_reason": "r"}, "fingerprint"),
        ({"fingerprint": DIGEST + "\n", "cleared_reason": "r"}, "fingerprint"),
        ({"fingerprint": "", "cleared_reason": "r"}, "fingerprint"),
        ({"fingerprint": DIGEST}, "cleared_reason"),
    ],
)
def test_link_refuses(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(RequirementFormatError, match=message):
        link(**overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": "a.B_c-9"},
        {"title": "x" * 240},
        {"status": "planned", "gap": "all of it"},
        {"status": "partial", "gap": "some of it"},
        {"status": "done"},
        {"origin": "inferred"},
    ],
)
def test_requirement_accepts(overrides: dict[str, object]) -> None:
    requirement(**overrides)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"id": ""}, "id"),
        ({"id": "RULE 66"}, "id"),
        ({"id": "RULE-66\n"}, "id"),
        ({"id": "règle"}, "id"),
        ({"title": ""}, "title"),
        ({"title": "x" * 241}, "title"),
        ({"requirement": ""}, "`requirement`"),
        ({"status": "open"}, "status"),
        ({"status": "done", "gap": "left over"}, "gap"),
        ({"origin": "guessed"}, "origin"),
    ],
)
def test_requirement_refuses(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(RequirementFormatError, match=message):
        requirement(**overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": "a.B_c-9"},
        {"fingerprint": DIGEST, "checked_reason": "reproduced"},
        {"checked_reason": "kept without a fingerprint"},
    ],
)
def test_known_issue_accepts(overrides: dict[str, object]) -> None:
    issue(**overrides)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"id": ""}, "id"),
        ({"id": "KI/1"}, "id"),
        ({"symptom": ""}, "symptom"),
        ({"fingerprint": "g" * 64, "checked_reason": "r"}, "fingerprint"),
        ({"fingerprint": DIGEST[:-1], "checked_reason": "r"}, "fingerprint"),
        ({"fingerprint": DIGEST}, "checked_reason"),
    ],
)
def test_known_issue_refuses(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(RequirementFormatError, match=message):
        issue(**overrides)


def test_values_the_database_accepts_are_kept_verbatim() -> None:
    built = requirement(title="  spaced  ", why=" w ", section=" s ")
    assert (built.title, built.why, built.section) == ("  spaced  ", " w ", " s ")


def test_link_as_dict_omits_empty_values() -> None:
    assert link().as_dict() == {"kind": "implemented-by", "node_id": "replay_recover"}
    assert link(
        node_id=None, target="peer.db#n", fingerprint=DIGEST, cleared_reason="r"
    ).as_dict() == {
        "kind": "implemented-by", "target": "peer.db#n",
        "fingerprint": DIGEST, "cleared_reason": "r",
    }


def test_requirement_as_dict() -> None:
    assert requirement().as_dict() == {
        "id": "RULE-66", "title": "Recovery keeps the data",
        "requirement": "A lost run returns by Back.", "origin": "stated", "status": "planned",
    }
    full = requirement(
        acceptance="a", why="w", status="partial", gap="g", section="s", links=[link()]
    ).as_dict()
    assert full == {
        "id": "RULE-66", "title": "Recovery keeps the data",
        "requirement": "A lost run returns by Back.", "origin": "stated", "status": "partial",
        "acceptance": "a", "why": "w", "gap": "g", "section": "s",
        "links": [{"kind": "implemented-by", "node_id": "replay_recover"}],
    }


def test_known_issue_as_dict() -> None:
    assert issue().as_dict() == {
        "id": "KI-1", "node_id": "feed", "symptom": "The list flickers.",
    }
    assert issue(
        workaround="w", url="u", fingerprint=DIGEST, checked_reason="r"
    ).as_dict() == {
        "id": "KI-1", "node_id": "feed", "symptom": "The list flickers.",
        "workaround": "w", "url": "u", "fingerprint": DIGEST, "checked_reason": "r",
    }
