"""Tests for the requirement write tools: upsert, delete and confirm."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import (
    edit_requirements,
    export,
    requirement_peers,
    staleness,
    tools,
    upgrade,
    writer,
)
from codebase_kg.edit_core import EditError
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Requirement,
    RequirementLink,
)

STORED = "a" * 64
REQUIREMENT_TABLES = {"requirement", "requirement_link", "requirement_fts", "known_issue"}
NEW = {
    "id": "RULE-9",
    "title": "Totals stay exact",
    "requirement": "The total equals the sum of the inputs.",
    "origin": "stated",
}


def _nodes(*pairs: tuple[str, str]) -> list[Node]:
    return [
        Node(id=node_id, kind="module", description="Adds inputs.", anchors=[Anchor(path)])
        for node_id, path in pairs
    ]


def _requirement(req_id: str = "RULE-1", *rows: RequirementLink, **values: str) -> Requirement:
    columns = {
        "title": "Totals stay exact",
        "requirement": "The total equals the sum of the inputs.",
        "acceptance": "The total test passes.",
        "origin": "stated",
    }
    columns.update(values)
    return Requirement(id=req_id, links=list(rows), **columns)


def _local(
    node_id: str, fingerprint: str | None = None, kind: str = "implemented-by"
) -> RequirementLink:
    return RequirementLink(
        kind=kind,
        node_id=node_id,
        fingerprint=fingerprint,
        cleared_reason="read the code" if fingerprint else "",
    )


def _remote(target: str, fingerprint: str | None = None) -> RequirementLink:
    return RequirementLink(
        kind="tested-by",
        target=target,
        fingerprint=fingerprint,
        cleared_reason="read the code" if fingerprint else "",
    )


def _build(
    tmp_path: Path,
    requirements: Sequence[Requirement] = (),
    *,
    version: int = 5,
    known_issues: Sequence[KnownIssue] = (),
) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    for name in ("A.py", "B.py"):
        (src / name).write_text(f"# {name}\n", encoding="utf-8")
    db = tmp_path / "knowledge" / "code_graph.db"
    writer.build(
        db.parent / "peer.db",
        Meta(codebase="peer", root="src", generated="2026-01-01"),
        _nodes(("p", "B.py")),
        source_root=src,
    )
    writer.build(
        db,
        Meta(codebase="calc", root="src", generated="2026-01-01"),
        _nodes(("a", "A.py"), ("b", "B.py")),
        source_root=src,
        requirements=requirements,
        known_issues=known_issues,
        version=version,
    )
    return db


def _upsert(db: Path, *patches: Any) -> dict[str, Any]:
    return edit_requirements.upsert_requirement(db, list(patches))


def _delete(db: Path, *ids: str, dry_run: bool = False) -> dict[str, Any]:
    return edit_requirements.delete_requirement(db, list(ids), dry_run=dry_run)


def _query(db: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _stored(db: Path, req_id: str = "RULE-1") -> Requirement | None:
    found = [r for r in upgrade.read_graph(db).requirements if r.id == req_id]
    return found[0] if found else None


def _link(db: Path, end: str, req_id: str = "RULE-1") -> RequirementLink:
    requirement = _stored(db, req_id)
    assert requirement is not None
    [link] = [x for x in requirement.links if end in (x.node_id, x.target)]
    return link


def _current(db: Path, node_id: str, req_id: str = "RULE-1") -> str:
    requirement = _stored(db, req_id)
    [node] = [n for n in upgrade.read_graph(db).nodes if n.id == node_id]
    assert requirement is not None
    current = staleness.current_link_fingerprint(requirement, node, db.parent.parent / "src")
    assert current is not None
    return current


def _changes(result: dict[str, Any], table: str) -> dict[str, tuple[str, dict[str, tuple]]]:
    return {
        c["key"]: (c["action"], {f["field"]: (f["before"], f["after"]) for f in c["fields"]})
        for c in result["changes"]
        if c["table"] == table
    }


def _assert_untouched(db: Path, before: bytes) -> None:
    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name, "peer.db"]


def _target_state(link: Any, requirement: Any, db: Path) -> str:
    with requirement_peers.PeerSet(db) as peers:
        return peers.target_state(link, requirement)


def _link_issues(db: Path) -> list[dict[str, Any]]:
    graph = upgrade.read_graph(db)
    local = staleness.local_link_states(graph, db.parent.parent / "src")
    issues = []
    for requirement in graph.requirements:
        states = local.get(requirement.id, []) + [
            (link, _target_state(link, requirement, db))
            for link in requirement.links
            if link.target is not None
        ]
        for link, state in states:
            if state == "confirmed":
                continue
            end = "node" if link.node_id is not None else "target"
            issues.append(
                {
                    "req_id": requirement.id,
                    "kind": link.kind,
                    end: link.node_id or link.target,
                    "state": state,
                    "message": f"the link is {state}",
                    "severity": "error" if state == "broken" else "warning",
                }
            )
    return issues


@pytest.fixture
def reported_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supply `requirement_issues` when `kg_validate` does not report the key itself."""
    real = tools.kg_validate

    def validate(graph, *args, **kwargs):
        report = real(graph, *args, **kwargs)
        if "requirement_issues" not in report:
            report["requirement_issues"] = _link_issues(graph.path)
            broken = any(i["severity"] == "error" for i in report["requirement_issues"])
            report["ok"] = report["ok"] and not broken
        return report

    monkeypatch.setattr(tools, "kg_validate", validate)


def test_an_upsert_creates_a_requirement_with_links_and_a_search_row(tmp_path: Path) -> None:
    db = _build(tmp_path)

    result = _upsert(db, {**NEW, "links": [{"kind": "implemented-by", "node": "a"}]})

    assert result["ok"] is True
    assert result["written"] is True
    assert result["validation"]["new_findings"] == []
    assert _stored(db, "RULE-9") == _requirement("RULE-9", _local("a"), acceptance="")
    assert _query(db, "SELECT req_id FROM requirement_fts") == [("RULE-9",)]


def test_a_created_row_and_link_report_every_column_before_and_after(tmp_path: Path) -> None:
    db = _build(tmp_path)

    result = _upsert(db, {**NEW, "links": [{"kind": "tested-by", "target": "peer.db#p"}]})

    assert _changes(result, "requirement") == {
        "RULE-9": (
            "created",
            {
                "id": (None, "RULE-9"),
                "title": (None, NEW["title"]),
                "requirement": (None, NEW["requirement"]),
                "origin": (None, "stated"),
                "acceptance": (None, ""),
                "why": (None, ""),
                "status": (None, "planned"),
                "gap": (None, ""),
                "section": (None, ""),
            },
        )
    }
    assert _changes(result, "requirement_link") == {
        "RULE-9 tested-by peer.db#p": (
            "created",
            {
                "kind": (None, "tested-by"),
                "node_id": (None, None),
                "target": (None, "peer.db#p"),
                "fingerprint": (None, None),
                "cleared_reason": (None, ""),
            },
        )
    }
    assert _changes(result, "meta") == {}


def test_the_first_write_upgrades_a_v4_graph_in_place(tmp_path: Path) -> None:
    db = _build(tmp_path, version=4)

    result = _upsert(db, NEW)

    tables = {name for (name,) in _query(db, "SELECT name FROM sqlite_master")}
    assert REQUIREMENT_TABLES <= tables
    assert _query(db, "SELECT value FROM meta WHERE key = 'schema_version'") == [("5",)]
    assert _changes(result, "meta") == {
        "schema_version": ("updated", {"schema_version": ("4", "5")})
    }
    assert _stored(db, "RULE-9") is not None


def test_an_upsert_changes_only_the_supplied_keys(tmp_path: Path) -> None:
    original = _requirement("RULE-1", _local("a"), why="Money is counted.", section="Totals")
    db = _build(tmp_path, [original])

    result = _upsert(db, {"id": " RULE-1 ", "status": "done"})

    stored = _stored(db)
    assert stored is not None
    assert stored.status == "done"
    assert (stored.why, stored.section, stored.links) == (
        original.why,
        original.section,
        original.links,
    )
    assert _changes(result, "requirement") == {
        "RULE-1": ("updated", {"status": ("planned", "done")})
    }
    assert _changes(result, "requirement_link") == {}


def test_an_explicit_null_clears_an_optional_column(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"), why="Money is counted.")])

    _upsert(db, {"id": "RULE-1", "why": None, "links": None})

    stored = _stored(db)
    assert stored is not None
    assert (stored.why, stored.links) == ("", [])


def test_an_upsert_that_changes_nothing_writes_nothing(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a", STORED))])
    before = db.read_bytes()

    result = _upsert(
        db,
        {
            "id": "RULE-1",
            "title": "Totals stay exact",
            "links": [{"kind": "implemented-by", "node": "a"}],
        },
    )

    assert result["written"] is False
    assert result["changes"] == []
    assert result["similar"] == {"RULE-1": []}
    _assert_untouched(db, before)


def test_supplied_links_replace_the_list(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a", STORED))])

    result = _upsert(db, {"id": "RULE-1", "links": [{"kind": "implemented-by", "node": "b"}]})

    stored = _stored(db)
    assert stored is not None
    assert stored.links == [_local("b")]
    changes = _changes(result, "requirement_link")
    assert changes["RULE-1 implemented-by a"][0] == "deleted"
    assert changes["RULE-1 implemented-by a"][1]["fingerprint"] == (STORED, None)
    assert changes["RULE-1 implemented-by b"][0] == "created"
    assert _changes(result, "requirement") == {}


@pytest.mark.parametrize(
    "spelling",
    [
        "peer.db#p",
        "knowledge/peer.db#p",
        "knowledge\\peer.db#p",
        "  peer.db#p ",
        "./peer.db#p",
        ".//peer.db#p",
        "./knowledge/peer.db#p",
    ],
)
def test_a_link_kept_unchanged_keeps_its_fingerprint(tmp_path: Path, spelling: str) -> None:
    db = _build(
        tmp_path, [_requirement("RULE-1", _local("a", STORED), _remote("peer.db#p", STORED))]
    )

    result = _upsert(
        db,
        {
            "id": "RULE-1",
            "why": "Money is counted.",
            "links": [
                {"kind": "implemented-by", "node": "a"},
                {"kind": "tested-by", "target": spelling},
                {"kind": "implemented-by", "node": "b"},
            ],
        },
    )

    assert _link(db, "a") == _local("a", STORED)
    assert _link(db, "peer.db#p") == _remote("peer.db#p", STORED)
    assert _link(db, "b") == _local("b")
    assert list(_changes(result, "requirement_link")) == ["RULE-1 implemented-by b"]


def test_a_link_whose_kind_changes_gets_no_fingerprint(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a", STORED))])

    _upsert(db, {"id": "RULE-1", "links": [{"kind": "tested-by", "node": "a"}]})

    assert _link(db, "a") == _local("a", kind="tested-by")


@pytest.mark.parametrize("key", ["fingerprint", "cleared_reason"])
@pytest.mark.parametrize("value", [STORED, None])
def test_a_patch_that_supplies_a_confirmation_column_is_refused(
    tmp_path: Path, key: str, value: str | None
) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"))])
    before = db.read_bytes()
    link = {"kind": "implemented-by", "node": "a", key: value}

    for patch in ({"id": "RULE-1", "links": [link]}, {"id": "RULE-1", key: value}):
        with pytest.raises(EditError, match=f"`{key}`.*kg_confirm_requirement"):
            _upsert(db, patch)

    _assert_untouched(db, before)


def test_an_upsert_never_writes_a_fingerprint(tmp_path: Path) -> None:
    db = _build(tmp_path)

    _upsert(
        db,
        {
            **NEW,
            "links": [
                {"kind": "implemented-by", "node": "a"},
                {"kind": "tested-by", "target": "peer.db#p"},
            ],
        },
    )

    rows = _query(db, "SELECT fingerprint, cleared_reason FROM requirement_link")
    assert rows == [(None, ""), (None, "")]


@pytest.mark.parametrize(
    ("patch", "hint"),
    [
        ({**NEW, "titel": "x"}, "unknown key 'titel', did you mean 'title'"),
        (
            {**NEW, "links": [{"kind": "implemented-by", "nod": "a"}]},
            "unknown key 'nod', did you mean 'node'",
        ),
        (
            {**NEW, "links": [{"kind": "implemented-by", "node_id": "a"}]},
            "unknown key 'node_id', did you mean 'node'",
        ),
    ],
)
def test_an_unknown_key_is_refused_with_a_hint(
    tmp_path: Path, patch: dict[str, Any], hint: str
) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()

    with pytest.raises(EditError, match=hint):
        _upsert(db, patch)

    _assert_untouched(db, before)


@pytest.mark.parametrize("missing", ["title", "requirement", "origin"])
def test_a_new_requirement_missing_a_required_field_is_refused(
    tmp_path: Path, missing: str
) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()
    patch = {key: value for key, value in NEW.items() if key != missing}

    with pytest.raises(EditError, match=f"RULE-9.*`{missing}` is required"):
        _upsert(db, patch)

    _assert_untouched(db, before)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"status": "finished"}, "status 'finished'"),
        ({"status": "done", "gap": "Rounding."}, "cannot have a gap"),
        ({"origin": "guessed"}, "origin 'guessed'"),
        ({"title": "x" * 241}, "1 to 240 characters"),
        ({"title": None}, "`title` is required"),
        ({"title": 7}, "`title` is required"),
        ({"why": 7}, "`why` must be a string"),
        ({"why": "Added after ACME-431."}, "ticket refs"),
        ({"id": "has space"}, "has space"),
        ({"links": "a"}, "`links` must be a list"),
        ({"links": ["a"]}, "must be an object"),
        ({"links": [{"kind": "implemented-by"}]}, "exactly one of `node` and `target`"),
        (
            {"links": [{"kind": "implemented-by", "node": "a", "target": "peer.db#p"}]},
            "exactly one of `node` and `target`",
        ),
        ({"links": [{"kind": "uses", "node": "a"}]}, "link kind 'uses'"),
        ({"links": [{"node": "a"}]}, "`kind` is required"),
        ({"links": [{"kind": "tested-by", "target": 7}]}, "`target` must be a string"),
        ({"links": [{"kind": "tested-by", "target": "peer.db"}]}, "<db-file>#<node-id>"),
        ({"links": [{"kind": "tested-by", "target": "/abs/peer.db#p"}]}, "absolute path"),
        ({"links": [{"kind": "tested-by", "node": "ghost"}]}, "'ghost', which is not in the graph"),
        (
            {
                "links": [
                    {"kind": "tested-by", "target": "peer.db#p"},
                    {"kind": "tested-by", "target": "knowledge/peer.db#p"},
                ]
            },
            "listed twice",
        ),
        (
            {
                "links": [
                    {"kind": "tested-by", "target": "peer.db#p"},
                    {"kind": "tested-by", "target": "./peer.db#p"},
                ]
            },
            "listed twice",
        ),
    ],
)
def test_an_invalid_value_is_refused_and_writes_nothing(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()

    with pytest.raises(EditError, match=message):
        _upsert(db, {**NEW, **change})

    _assert_untouched(db, before)


@pytest.mark.parametrize("patch", [{}, {"id": "  "}, {"id": None}, {"id": 4}, "RULE-9", None])
def test_a_patch_without_a_usable_id_is_refused(tmp_path: Path, patch: Any) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()

    with pytest.raises(EditError, match="requirement"):
        _upsert(db, patch)

    _assert_untouched(db, before)


@pytest.mark.parametrize(
    ("requirements", "message"),
    [
        ([], "`requirements` is empty"),
        (NEW, "must be a list"),
        ("RULE-9", "must be a list"),
        (None, "must be a list"),
    ],
)
def test_an_upsert_needs_a_non_empty_list(
    tmp_path: Path, requirements: Any, message: str
) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()

    with pytest.raises(EditError, match=message):
        edit_requirements.upsert_requirement(db, requirements)

    _assert_untouched(db, before)


def test_a_batch_writes_every_requirement_in_one_edit(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1")])

    result = _upsert(db, {"id": "RULE-1", "status": "done"}, NEW)

    assert {key: value[0] for key, value in _changes(result, "requirement").items()} == {
        "RULE-1": "updated",
        "RULE-9": "created",
    }
    assert _query(db, "SELECT id, status FROM requirement ORDER BY id") == [
        ("RULE-1", "done"),
        ("RULE-9", "planned"),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "RULE-3", "title": "No rule text", "origin": "stated"},
        {**NEW, "id": "RULE-3", "links": [{"kind": "tested-by", "node": "ghost"}]},
        {**NEW, "id": "RULE-3", "titel": "x"},
    ],
)
def test_a_bad_third_requirement_writes_none_of_the_batch(
    tmp_path: Path, bad: dict[str, Any]
) -> None:
    db = _build(tmp_path, version=4)
    before = db.read_bytes()

    with pytest.raises(EditError, match="RULE-3"):
        _upsert(db, NEW, {**NEW, "id": "RULE-2"}, bad)

    _assert_untouched(db, before)


def test_the_same_requirement_twice_in_one_upsert_is_refused(tmp_path: Path) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()

    with pytest.raises(EditError, match="twice in one call: RULE-9"):
        _upsert(db, NEW, {"id": " RULE-9", "why": "Money is counted."})

    _assert_untouched(db, before)


def test_a_cross_reference_to_a_requirement_is_not_a_ticket(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1")])

    result = _upsert(
        db,
        {**NEW, "why": "RULE-1 and RULE-10 depend on it."},
        {**NEW, "id": "RULE-10"},
    )

    assert result["written"] is True


def test_an_upsert_returns_five_similar_requirements_without_itself(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement(f"RULE-{i}") for i in range(1, 8)])

    result = _upsert(db, {"id": "RULE-3", "why": "Money is counted."})

    found = [hit["id"] for hit in result["similar"]["RULE-3"]]
    assert list(result["similar"]) == ["RULE-3"]
    assert len(found) == 5
    assert "RULE-3" not in found
    assert set(result["similar"]["RULE-3"][0]) == {"id", "title", "score"}


def test_similar_requirements_cover_the_graph_after_the_whole_batch(tmp_path: Path) -> None:
    db = _build(tmp_path)

    result = _upsert(db, NEW, {**NEW, "id": "RULE-10"})

    assert [hit["id"] for hit in result["similar"]["RULE-9"]] == ["RULE-10"]
    assert [hit["id"] for hit in result["similar"]["RULE-10"]] == ["RULE-9"]


def test_a_text_edit_turns_confirmed_links_suspect_and_still_writes(
    tmp_path: Path, reported_issues: None
) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"), _remote("peer.db#p"))])
    edit_requirements.confirm_requirement(db, "RULE-1", "read the code")
    confirmed = _stored(db)

    result = _upsert(db, {"id": "RULE-1", "requirement": "The total is rounded to two places."})

    assert result["written"] is True
    stored = _stored(db)
    assert stored is not None and confirmed is not None
    assert stored.links == confirmed.links
    local = _link(db, "a")
    assert staleness.link_state(local.fingerprint, _current(db, "a")) == "suspect"
    remote = _link(db, "peer.db#p")
    assert _target_state(remote, stored, db) == "suspect"


def test_a_new_validation_finding_refuses_the_upsert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()
    real = tools.kg_validate

    def validate(graph, *args, **kwargs):
        report = real(graph, *args, **kwargs)
        if graph.path.suffix == ".edit":
            report["description_issues"] = [{"node": "a", "issue": "broken by the write"}]
        return report

    monkeypatch.setattr(tools, "kg_validate", validate)

    with pytest.raises(EditError, match="broken by the write"):
        _upsert(db, NEW)

    _assert_untouched(db, before)


def test_a_broken_target_link_refuses_the_upsert(tmp_path: Path, reported_issues: None) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()

    with pytest.raises(EditError, match="requirement RULE-9 tested-by peer.db#ghost: broken"):
        _upsert(db, {**NEW, "links": [{"kind": "tested-by", "target": "peer.db#ghost"}]})

    _assert_untouched(db, before)


def test_an_upsert_to_a_missing_graph_is_refused(tmp_path: Path) -> None:
    with pytest.raises(EditError, match="no code graph"):
        _upsert(tmp_path / "code_graph.db", NEW)


def test_an_unexpected_write_failure_propagates_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _build(tmp_path)
    before = db.read_bytes()

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(writer, "insert_requirements", fail)

    with pytest.raises(OSError, match="disk full"):
        _upsert(db, NEW)

    _assert_untouched(db, before)


def test_a_delete_previews_by_default_and_writes_nothing(tmp_path: Path) -> None:
    db = _build(
        tmp_path, [_requirement("RULE-1", _local("a", STORED)), _requirement("RULE-2")]
    )
    before = db.read_bytes()

    result = edit_requirements.delete_requirement(db, ["RULE-2", "RULE-1"])

    assert (result["ok"], result["written"], result["dry_run"]) == (True, False, True)
    first, second = result["would_delete"]
    assert first["requirement"]["id"] == "RULE-1"
    assert first["requirement"]["title"] == "Totals stay exact"
    assert "links" not in first["requirement"]
    assert first["links"] == [
        {
            "kind": "implemented-by",
            "node_id": "a",
            "target": None,
            "fingerprint": STORED,
            "cleared_reason": "read the code",
        }
    ]
    assert (second["requirement"]["id"], second["links"]) == ("RULE-2", [])
    assert "dry_run=false" in result["next"]
    _assert_untouched(db, before)


def test_a_delete_removes_each_row_its_links_and_its_search_row(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        [
            _requirement("RULE-1", _local("a"), _remote("peer.db#p")),
            _requirement("RULE-2", _local("b")),
            _requirement("RULE-3", why="RULE-2 depends on it."),
        ],
    )

    result = _delete(db, "RULE-1", "RULE-3")

    assert (result["written"], result["dry_run"]) == (True, False)
    assert _query(db, "SELECT id FROM requirement") == [("RULE-2",)]
    assert _query(db, "SELECT req_id, node_id FROM requirement_link") == [("RULE-2", "b")]
    assert _query(db, "SELECT req_id FROM requirement_fts") == [("RULE-2",)]
    rows = _changes(result, "requirement")
    assert {key: value[0] for key, value in rows.items()} == {
        "RULE-1": "deleted",
        "RULE-3": "deleted",
    }
    assert rows["RULE-1"][1]["title"] == ("Totals stay exact", None)
    links = _changes(result, "requirement_link")
    assert {key: value[0] for key, value in links.items()} == {
        "RULE-1 implemented-by a": "deleted",
        "RULE-1 tested-by peer.db#p": "deleted",
    }
    assert links["RULE-1 implemented-by a"][1]["node_id"] == ("a", None)


def test_a_delete_preview_lists_the_texts_that_cite_the_ids(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        [
            _requirement("RULE-1"),
            _requirement("RULE-2", why="RULE-1 depends on it."),
            _requirement("RULE-3"),
        ],
        known_issues=[
            KnownIssue(id="KI-1", node_id="a", symptom="Breaks when RULE-1 holds."),
            KnownIssue(id="KI-2", node_id="a", symptom="Breaks."),
        ],
    )
    before = db.read_bytes()

    result = _delete(db, "RULE-1", "RULE-3", dry_run=True)

    assert result["cited_by"] == [
        {"kind": "requirement", "id": "RULE-2", "cites": ["RULE-1"]},
        {"kind": "known_issue", "id": "KI-1", "cites": ["RULE-1"]},
    ]
    assert "refused" in result["next"]
    _assert_untouched(db, before)


def test_a_delete_preview_with_no_citation_lists_none(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1"), _requirement("RULE-2")])

    result = _delete(db, "RULE-1", dry_run=True)

    assert result["cited_by"] == []
    assert "dry_run=false" in result["next"]


def test_deleting_a_cited_requirement_is_refused_and_says_why(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        [_requirement("RULE-1"), _requirement("RULE-2", why="RULE-1 depends on it.")],
        known_issues=[KnownIssue(id="KI-1", node_id="a", symptom="Breaks when RULE-1 holds.")],
    )
    before = db.read_bytes()

    with pytest.raises(EditError) as caught:
        _delete(db, "RULE-1")

    message = str(caught.value)
    assert "would leave their citations as ticket refs" in message
    assert "requirement 'RULE-2' cites RULE-1" in message
    assert "known issue 'KI-1' cites RULE-1" in message
    assert "Change the citing text first" in message
    _assert_untouched(db, before)


def test_a_cited_requirement_deletes_once_its_citers_change_or_go(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        [
            _requirement("RULE-1"),
            _requirement("RULE-2", why="RULE-1 depends on it."),
            _requirement("RULE-3", why="RULE-2 depends on it."),
        ],
    )

    _upsert(db, {"id": "RULE-3", "why": "The total depends on it."})
    _delete(db, "RULE-1", "RULE-2")

    assert _query(db, "SELECT id FROM requirement") == [("RULE-3",)]


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("version", [4, 5])
def test_deleting_a_requirement_that_is_not_there_is_refused(
    tmp_path: Path, dry_run: bool, version: int
) -> None:
    db = _build(tmp_path, version=version)
    before = db.read_bytes()

    with pytest.raises(EditError, match="no requirement 'RULE-1'"):
        _delete(db, "RULE-1", dry_run=dry_run)

    _assert_untouched(db, before)


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize(
    ("ids", "message"),
    [
        (["RULE-1", "GONE-A", "GONE-B"], "no requirement 'GONE-A', 'GONE-B'"),
        (["RULE-1", " RULE-1"], "twice in one call: RULE-1"),
        ([], "`ids` is empty"),
        (["RULE-1", " "], "non-empty string"),
        ([1], "non-empty string"),
        ("RULE-1", "must be a list"),
        (None, "must be a list"),
    ],
)
def test_a_bad_id_list_deletes_nothing(
    tmp_path: Path, ids: Any, message: str, dry_run: bool
) -> None:
    db = _build(tmp_path, [_requirement("RULE-1")])
    before = db.read_bytes()

    with pytest.raises(EditError, match=message):
        edit_requirements.delete_requirement(db, ids, dry_run=dry_run)

    _assert_untouched(db, before)


def test_a_preview_of_a_missing_graph_is_refused_and_creates_nothing(tmp_path: Path) -> None:
    with pytest.raises(EditError, match="cannot preview the delete: no code graph"):
        _delete(tmp_path / "code_graph.db", "RULE-1", dry_run=True)

    assert list(tmp_path.iterdir()) == []


def test_a_preview_of_a_file_that_is_not_a_database_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    db.write_bytes(b"not a database\n" * 100)

    with pytest.raises(EditError, match="cannot preview the delete: .*not a code graph"):
        _delete(db, "RULE-1", dry_run=True)

    assert db.read_bytes() == b"not a database\n" * 100


def test_a_database_error_during_a_preview_is_refused(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1")])
    conn = sqlite3.connect(str(db))
    with conn:
        conn.execute("DROP TABLE requirement_link")
    conn.close()
    before = db.read_bytes()

    with pytest.raises(EditError, match="cannot preview the delete: no such table") as refused:
        _delete(db, "RULE-1", dry_run=True)

    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    _assert_untouched(db, before)


def test_an_unexpected_preview_failure_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _build(tmp_path, [_requirement("RULE-1")])
    before = db.read_bytes()

    def fail(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(export, "read_requirements", fail)

    with pytest.raises(OSError, match="disk full"):
        _delete(db, "RULE-1", dry_run=True)

    _assert_untouched(db, before)


def test_deleting_a_requirement_another_one_cites_is_refused(tmp_path: Path) -> None:
    db = _build(
        tmp_path, [_requirement("RULE-1"), _requirement("RULE-2", why="RULE-1 depends on it.")]
    )
    before = db.read_bytes()

    with pytest.raises(EditError, match="ticket refs: requirement .RULE-2. cites RULE-1"):
        _delete(db, "RULE-1")

    _assert_untouched(db, before)


@pytest.mark.parametrize("req_id", ["", "  ", None, 5])
def test_confirm_requires_a_usable_id(tmp_path: Path, req_id: Any) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"))])
    before = db.read_bytes()

    with pytest.raises(EditError, match="non-empty string"):
        edit_requirements.confirm_requirement(db, req_id, "read")

    _assert_untouched(db, before)


def test_confirm_strips_the_id(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"))])

    result = edit_requirements.confirm_requirement(db, " RULE-1 ", "read")

    assert result["written"] is True


@pytest.mark.parametrize("reason", ["", "  \n\t", None, 5])
def test_confirm_requires_a_reason(tmp_path: Path, reason: Any) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"))])
    before = db.read_bytes()

    with pytest.raises(EditError, match="RULE-1.*a reason is required"):
        edit_requirements.confirm_requirement(db, "RULE-1", reason)

    _assert_untouched(db, before)


def test_confirm_fingerprints_every_link_and_reports_each_state(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"), _remote("peer.db#p"))])

    result = edit_requirements.confirm_requirement(db, "RULE-1", "  the total test passes ")

    assert result["written"] is True
    assert result["links"] == [
        {
            "kind": "implemented-by",
            "node": "a",
            "state_before": "unconfirmed",
            "state_after": "confirmed",
        },
        {
            "kind": "tested-by",
            "target": "peer.db#p",
            "state_before": "unconfirmed",
            "state_after": "confirmed",
        },
    ]
    local = _link(db, "a")
    assert local.fingerprint == _current(db, "a")
    assert local.cleared_reason == "the total test passes"
    stored = _stored(db)
    assert stored is not None
    with requirement_peers.PeerSet(db) as peers:
        _, peer_current = peers.target_fingerprint(stored, "peer.db#p")
    assert _link(db, "peer.db#p").fingerprint == peer_current
    assert _changes(result, "requirement_link")["RULE-1 implemented-by a"] == (
        "updated",
        {
            "fingerprint": (None, local.fingerprint),
            "cleared_reason": ("", "the total test passes"),
        },
    )
    assert _changes(result, "requirement") == {}


def test_the_first_confirmation_reports_only_the_rows_it_moves(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"), _local("b"))])

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read", links=["b"])

    assert [c["key"] for c in result["changes"]] == ["RULE-1 implemented-by b"]


@pytest.mark.parametrize(
    "name",
    ["peer.db#p", "knowledge/peer.db#p", "knowledge\\peer.db#p", " peer.db#p ", "./peer.db#p"],
)
def test_confirm_changes_only_the_named_links(tmp_path: Path, name: str) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"), _remote("peer.db#p"))])

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read", links=[name])

    assert [link["target"] for link in result["links"]] == ["peer.db#p"]
    assert _link(db, "a") == _local("a")
    assert _link(db, "peer.db#p").fingerprint is not None


def test_confirm_by_node_name_covers_every_kind_of_link_to_it(tmp_path: Path) -> None:
    db = _build(
        tmp_path,
        [_requirement("RULE-1", _local("a"), _local("a", kind="tested-by"), _local("b"))],
    )

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read", links=[" a "])

    assert [(x["kind"], x["node"]) for x in result["links"]] == [
        ("implemented-by", "a"),
        ("tested-by", "a"),
    ]
    assert _link(db, "b") == _local("b")


@pytest.mark.parametrize(
    ("links", "message"),
    [
        (["a", "ghost"], "'ghost' is not a link of it. Its links: a"),
        (["peer.db#p"], "'peer.db#p' is not a link"),
        ([], "`links` is empty"),
        ("a", "must be a list"),
        ([{"node": "a"}], "must be a list"),
    ],
)
def test_confirm_refuses_a_bad_link_selection(tmp_path: Path, links: Any, message: str) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"))])
    before = db.read_bytes()

    with pytest.raises(EditError, match=message):
        edit_requirements.confirm_requirement(db, "RULE-1", "read", links=links)

    _assert_untouched(db, before)


@pytest.mark.parametrize("version", [4, 5])
def test_confirming_a_requirement_that_is_not_there_is_refused(
    tmp_path: Path, version: int
) -> None:
    db = _build(tmp_path, version=version)
    before = db.read_bytes()

    with pytest.raises(EditError, match="no requirement 'RULE-1'"):
        edit_requirements.confirm_requirement(db, "RULE-1", "read")

    _assert_untouched(db, before)


def test_confirming_a_requirement_without_links_is_refused(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1")])
    before = db.read_bytes()

    with pytest.raises(EditError, match="no links"):
        edit_requirements.confirm_requirement(db, "RULE-1", "read")

    _assert_untouched(db, before)


def test_confirm_clears_a_suspect_link(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a", STORED))])

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read again")

    [link] = result["links"]
    assert (link["state_before"], link["state_after"]) == ("suspect", "confirmed")
    assert _link(db, "a").cleared_reason == "read again"


def test_confirming_twice_with_the_same_reason_writes_nothing(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"))])
    edit_requirements.confirm_requirement(db, "RULE-1", "read")
    before = db.read_bytes()

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read")

    assert result["written"] is False
    assert result["links"][0]["state_after"] == "confirmed"
    _assert_untouched(db, before)


@pytest.mark.parametrize(
    ("target", "state"),
    [("absent.db#p", "unverifiable"), ("peer.db#ghost", "broken")],
)
def test_confirm_reports_a_link_it_cannot_fingerprint_and_keeps_it(
    tmp_path: Path, target: str, state: str
) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a"), _remote(target, STORED))])

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read")

    assert result["written"] is True
    assert result["links"][1] == {
        "kind": "tested-by",
        "target": target,
        "state_before": state,
        "state_after": state,
    }
    assert _link(db, target) == _remote(target, STORED)
    assert _link(db, "a").fingerprint is not None


def test_confirm_stores_the_text_fingerprint_for_a_link_into_a_non_code_graph(
    tmp_path: Path,
) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _remote("screens.db#home"))])
    peer = sqlite3.connect(str(db.parent / "screens.db"))
    try:
        peer.executescript(
            "CREATE TABLE meta (key TEXT, value TEXT);"
            "INSERT INTO meta VALUES ('node_table', 'screen');"
            "CREATE TABLE screen (id TEXT PRIMARY KEY); INSERT INTO screen VALUES ('home');"
        )
        peer.commit()
    finally:
        peer.close()

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read the screen")

    assert result["written"] is True
    assert [(x["state_before"], x["state_after"]) for x in result["links"]] == [
        ("unconfirmed", "confirmed")
    ]
    requirement = _requirement("RULE-1")
    expected = staleness.fingerprint(requirement.requirement, requirement.acceptance, {})
    assert _link(db, "screens.db#home").fingerprint == expected


def test_confirm_keeps_a_link_whose_source_file_is_missing(tmp_path: Path) -> None:
    db = _build(tmp_path, [_requirement("RULE-1", _local("a", STORED), _local("b"))])
    (tmp_path / "src" / "A.py").unlink()

    result = edit_requirements.confirm_requirement(db, "RULE-1", "read")

    assert [x["state_after"] for x in result["links"]] == ["unverifiable", "confirmed"]
    assert _link(db, "a") == _local("a", STORED)


@pytest.mark.parametrize("removed", [("A.py", "B.py"), ("A.py",)])
def test_confirm_is_refused_when_no_named_link_can_be_fingerprinted(
    tmp_path: Path, removed: tuple[str, ...]
) -> None:
    db = _build(
        tmp_path, [_requirement("RULE-1", _local("a"), _remote("absent.db#p"), _local("b"))]
    )
    for name in removed:
        (tmp_path / "src" / name).unlink()
    before = db.read_bytes()

    with pytest.raises(EditError, match=r"a \(unconfirmed\), absent.db#p \(unconfirmed\)"):
        edit_requirements.confirm_requirement(db, "RULE-1", "read", links=["a", "absent.db#p"])

    _assert_untouched(db, before)
