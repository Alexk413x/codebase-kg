"""A build from an export does not overwrite a graph written after that export."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from codebase_kg import build, export
from codebase_kg.models import Anchor, Meta, Node
from codebase_kg.writer import build as write_graph


def _graph(db: Path) -> None:
    write_graph(
        db,
        Meta(codebase="before", root="src", generated="2026-07-30"),
        [Node(id="known", kind="K", anchors=[Anchor("ui/Known.kt", "Known")])],
    )


def _server_write(db: Path) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE meta SET value = 'server write' WHERE key = 'codebase'")


def test_a_build_refuses_a_graph_written_after_its_export(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    db = tmp_path / "code_graph.db"
    doc = tmp_path / "export.json"
    _graph(db)
    assert export.main([str(db), "-o", str(doc)]) == 0
    _server_write(db)

    assert build.main([str(doc), "-o", str(db)]) == 1
    assert "is not the graph this export was made from" in capsys.readouterr().err
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key = 'codebase'").fetchone() == ("server write",)


def test_a_build_from_an_unchanged_graph_still_writes(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    doc = tmp_path / "export.json"
    _graph(db)
    assert export.main([str(db), "-o", str(doc)]) == 0

    assert build.main([str(doc), "-o", str(db)]) == 0
