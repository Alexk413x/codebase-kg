"""The build CLI carries requirement and known-issue rows (SCHEMA.md §14.9)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import build as build_cli
from codebase_kg import export

SHA_A = "0123456789abcdef" * 4
SHA_B = "fedcba9876543210" * 4
PEER = "../../cartographer/knowledge/code_graph.db#tests_pathreplay"
ROW_QUERIES = {
    "requirement": (
        "SELECT id, title, requirement, acceptance, why, status, gap, origin, section"
        " FROM requirement ORDER BY id"
    ),
    "requirement_link": (
        "SELECT req_id, kind, node_id, target, fingerprint, cleared_reason"
        " FROM requirement_link ORDER BY req_id, kind, coalesce(node_id, target)"
    ),
    "requirement_fts": "SELECT req_id, text FROM requirement_fts ORDER BY req_id",
    "known_issue": (
        "SELECT id, node_id, symptom, workaround, url, fingerprint, checked_reason"
        " FROM known_issue ORDER BY id"
    ),
}


def _requirement(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "RULE-1",
        "title": "Recovery keeps the app’s data in every path",
        "requirement": "A run that loses its place returns by Back — never by a reset.\n",
        "origin": "stated",
    }
    row.update(over)
    return row


def _known_issue(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "KI-1",
        "node": "saved",
        "symptom": "A saved article loses its image offline.",
    }
    row.update(over)
    return row


def _doc(**over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "codebase": "x",
        "root": "",
        "generated": "2026-09-20",
        "nodes": [
            {
                "id": "feed", "kind": "Domain", "description": "Ranks the feed.",
                "anchors": ["src/Feed.kt#Feed"], "edges": ["saved"],
            },
            {
                "id": "saved", "kind": "Entity", "description": "A saved article.",
                "anchors": ["src/Saved.kt#Saved"],
            },
        ],
    }
    doc.update(over)
    return doc


def _full_doc() -> dict[str, Any]:
    return _doc(
        requirements=[
            _requirement(
                acceptance="test_replay.py::test_a_relaunch_keeps_the_data",
                why="A reset deletes drafts.",
                status="partial",
                gap="The replay path has no test.",
                section="Recovery",
                links=[
                    {
                        "kind": "implemented-by", "node": "feed",
                        "fingerprint": SHA_A, "cleared_reason": "pytest run:\n  3 passed",
                    },
                    {
                        "kind": "implemented-by", "target": "screens.db#recovery",
                        "fingerprint": None, "cleared_reason": "",
                    },
                    {
                        "kind": "tested-by", "node": "saved",
                        "fingerprint": None, "cleared_reason": "requirement text differs",
                    },
                    {
                        "kind": "tested-by", "target": PEER,
                        "fingerprint": SHA_B, "cleared_reason": "read the peer test ✓",
                    },
                ],
            ),
            _requirement(
                id="RULE-2",
                title="The feed lists the newest article first",
                requirement="The feed sorts articles by publication time, newest first.",
                origin="inferred",
            ),
        ],
        known_issues=[
            _known_issue(
                workaround="Open it once while online.",
                url="https://example.test/issues/APP-42",
                fingerprint=SHA_A,
                checked_reason="reproduced on a device",
            ),
            _known_issue(
                id="KI-2",
                node="feed",
                symptom="Two articles with one timestamp swap places.",
                checked_reason="the files differ from the checked ones",
            ),
        ],
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "Feed.kt").write_text("class Feed\n", encoding="utf-8")
    (tmp_path / "src" / "Saved.kt").write_text("class Saved\n", encoding="utf-8")
    (tmp_path / "knowledge").mkdir()
    return tmp_path


def _write_json(repo: Path, doc: dict[str, Any]) -> Path:
    path = repo / "graph.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _build(source: Path, name: str = "code_graph.db", *args: str) -> Path:
    out = source.parent / "knowledge" / name
    assert build_cli.main([str(source), "-o", str(out), *args]) == 0
    return out


def _export(db: Path) -> Path:
    out = db.parent.parent / f"{db.stem}.export.json"
    assert export.main([str(db), "-o", str(out)]) == 0
    return out


def _rows(db: Path) -> dict[str, list[tuple[Any, ...]]]:
    with closing(sqlite3.connect(db)) as conn:
        return {name: conn.execute(sql).fetchall() for name, sql in ROW_QUERIES.items()}


def _fingerprints(rows: dict[str, list[tuple[Any, ...]]]) -> list[tuple[Any, ...]]:
    links = [(f"{r[0]} {r[1]} {r[2] or r[3]}", r[4], r[5]) for r in rows["requirement_link"]]
    issues = [(r[0], r[5], r[6]) for r in rows["known_issue"]]
    return links + issues


EXPECTED_FINGERPRINTS = [
    ("RULE-1 implemented-by feed", SHA_A, "pytest run:\n  3 passed"),
    ("RULE-1 implemented-by screens.db#recovery", None, ""),
    (f"RULE-1 tested-by {PEER}", SHA_B, "read the peer test ✓"),
    ("RULE-1 tested-by saved", None, "requirement text differs"),
    ("KI-1", SHA_A, "reproduced on a device"),
    ("KI-2", None, "the files differ from the checked ones"),
]


# --- the round trip ----------------------------------------------------------
def test_build_writes_every_row_of_the_document(repo: Path) -> None:
    rows = _rows(_build(_write_json(repo, _full_doc())))

    assert [len(rows[t]) for t in ROW_QUERIES] == [2, 4, 2, 2]
    assert rows["requirement"][0] == (
        "RULE-1",
        "Recovery keeps the app’s data in every path",
        "A run that loses its place returns by Back — never by a reset.\n",
        "test_replay.py::test_a_relaunch_keeps_the_data",
        "A reset deletes drafts.",
        "partial",
        "The replay path has no test.",
        "stated",
        "Recovery",
    )
    assert rows["known_issue"][0] == (
        "KI-1",
        "saved",
        "A saved article loses its image offline.",
        "Open it once while online.",
        "https://example.test/issues/APP-42",
        SHA_A,
        "reproduced on a device",
    )
    assert _fingerprints(rows) == EXPECTED_FINGERPRINTS


def test_a_cli_round_trip_keeps_every_row_and_byte(repo: Path) -> None:
    first_db = _build(_write_json(repo, _full_doc()))
    first = _export(first_db)
    second_db = _build(first, "second.db")
    second = _export(second_db)

    assert second.read_bytes() == first.read_bytes()
    assert _rows(second_db) == _rows(first_db)
    assert _fingerprints(_rows(second_db)) == EXPECTED_FINGERPRINTS
    assert second_db.read_bytes() == first_db.read_bytes()


@pytest.mark.parametrize("flag", ["--rebaseline", "--no-hash"])
def test_a_rebuild_never_computes_a_fingerprint(repo: Path, flag: str) -> None:
    first = _export(_build(_write_json(repo, _full_doc())))
    (repo / "src" / "Feed.kt").write_text("class Feed { fun rank() = 0 }\n", encoding="utf-8")

    rebuilt = _build(first, "second.db", flag)

    assert _fingerprints(_rows(rebuilt)) == EXPECTED_FINGERPRINTS


def test_build_reads_the_rows_from_stdin(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = json.dumps(_full_doc())
    monkeypatch.setattr(build_cli.cli, "read_stdin", lambda: text)
    out = repo / "knowledge" / "code_graph.db"

    assert build_cli.main(["-", "-o", str(out)]) == 0

    assert _fingerprints(_rows(out)) == EXPECTED_FINGERPRINTS


@pytest.mark.parametrize("extra", [{}, {"requirements": [], "known_issues": []}])
def test_a_document_without_rows_exports_no_row_keys(
    repo: Path, extra: dict[str, Any]
) -> None:
    db = _build(_write_json(repo, _doc(**extra)))

    doc = json.loads(_export(db).read_text(encoding="utf-8"))

    assert not {"requirements", "known_issues"} & doc.keys()
    assert all(rows == [] for rows in _rows(db).values())


# --- refusals ----------------------------------------------------------------
def _node(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"id": "saved", "kind": "Entity", "description": "A saved article."}
    row.update(over)
    return row


REFUSALS = [
    pytest.param(
        {"requirements": [_requirement(id="RULE-9", requirement="Added for ACME-1.")]},
        ("requirement 'RULE-9'", "ticket refs"),
        "requirement",
        id="requirement-text-fails-the-cleaner",
    ),
    pytest.param(
        {"known_issues": [_known_issue(id="KI-9", symptom="Broken since ACME-1.")]},
        ("known issue 'KI-9'", "ticket refs"),
        "known issue",
        id="symptom-fails-the-cleaner",
    ),
    pytest.param(
        {"requirements": [_requirement(links=[{"kind": "tested-by", "node": "ghost"}])]},
        ("requirement 'RULE-1'", "'ghost'", "not in the graph"),
        "requirement",
        id="link-to-an-absent-node",
    ),
    pytest.param(
        {"requirements": [_requirement(links=[{"kind": "tested-by", "target": "peer.db#"}])]},
        ("requirement 'RULE-1'", "link kind='tested-by'", "peer.db#"),
        "requirement",
        id="link-target-fails-the-cleaner",
    ),
    pytest.param(
        {"known_issues": [_known_issue(node="ghost")]},
        ("known issue 'KI-1'", "'ghost'", "not in the graph"),
        "known issue",
        id="known-issue-on-an-absent-node",
    ),
    pytest.param(
        {"requirements": [_requirement(), _requirement()]},
        ("duplicate requirement ids: RULE-1",),
        "requirement",
        id="duplicate-requirement-ids",
    ),
    pytest.param(
        {"known_issues": [_known_issue(), _known_issue()]},
        ("duplicate known issue ids: KI-1",),
        "known issue",
        id="duplicate-known-issue-ids",
    ),
    pytest.param(
        {"requirements": [_requirement(links=[{"kind": "tested-by", "node": "saved"}] * 2)]},
        ("requirement 'RULE-1'", "twice"),
        "requirement",
        id="the-same-link-twice",
    ),
    pytest.param(
        {"nodes": [_node(description="Added for ACME-1.")]},
        ("node 'saved'", "ticket refs"),
        "node",
        id="node-text-fails-the-cleaner",
    ),
    pytest.param(
        {"nodes": [_node(id="requirement", edges=["ghost"])]},
        ("node 'requirement' has a dangling edge to 'ghost'",),
        "node",
        id="dangling-edge",
    ),
    pytest.param(
        {"nodes": [_node(), _node()]},
        ("duplicate node ids: saved",),
        "node",
        id="duplicate-node-ids",
    ),
]


@pytest.mark.parametrize(("rows", "expected", "kind"), REFUSALS)
def test_a_refused_row_is_named_and_nothing_is_written(
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    rows: dict[str, Any],
    expected: tuple[str, ...],
    kind: str,
) -> None:
    source = _write_json(repo, _doc(**rows))
    out = repo / "knowledge" / "code_graph.db"

    assert build_cli.main([str(source), "-o", str(out)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "refused to build" in captured.err
    assert captured.err.endswith(
        f"\n[codebase-kg] Nothing was written. Fix that {kind} and run again.\n"
    )
    for text in expected:
        assert text in captured.err
    assert list(out.parent.iterdir()) == []


def test_a_refusal_that_names_no_row_kind_says_row(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(src: Path, dst: Path) -> None:
        raise PermissionError("file is open")

    source = _write_json(repo, _full_doc())
    out = repo / "knowledge" / "code_graph.db"
    monkeypatch.setattr(os, "replace", locked)
    monkeypatch.setattr(time, "sleep", lambda _: None)

    assert build_cli.main([str(source), "-o", str(out)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "refused to build: could not replace" in captured.err
    assert captured.err.endswith(
        "\n[codebase-kg] Nothing was written. Fix that row and run again.\n"
    )
    assert list(out.parent.iterdir()) == []


def test_a_refused_build_leaves_the_existing_graph_untouched(repo: Path) -> None:
    db = _build(_write_json(repo, _full_doc()))
    stored = db.read_bytes()
    source = _write_json(repo, _doc(known_issues=[_known_issue(node="ghost")]))

    assert build_cli.main([str(source), "-o", str(db)]) == 1

    assert db.read_bytes() == stored
    assert list(db.parent.iterdir()) == [db]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ({"requirements": {}}, "`requirements` must be a list"),
        ({"known_issues": ["KI-1"]}, "known_issues[0]: must be an object"),
        (
            {"requirements": [_requirement(status="abandoned")]},
            "requirements[0]: requirement RULE-1: status",
        ),
        (
            {"known_issues": [_known_issue(fingerprint=SHA_A)]},
            "needs a non-empty `checked_reason`",
        ),
    ],
)
def test_a_malformed_row_is_an_invalid_document(
    repo: Path, capsys: pytest.CaptureFixture[str], rows: dict[str, Any], expected: str
) -> None:
    source = _write_json(repo, _doc(**rows))
    out = repo / "knowledge" / "code_graph.db"

    assert build_cli.main([str(source), "-o", str(out)]) == 1

    err = capsys.readouterr().err
    assert "invalid graph document" in err
    assert expected in err
    assert not out.exists()


def test_an_out_path_that_cannot_be_written_is_reported(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = _write_json(repo, _full_doc())
    out = source / "code_graph.db"

    assert build_cli.main([str(source), "-o", str(out)]) == 1

    assert "cannot write" in capsys.readouterr().err
    assert not out.exists()
