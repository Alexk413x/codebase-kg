"""Export a `code_graph.db` back to the authoring JSON. Stdlib only.

    python -m codebase_kg.export                        # knowledge/code_graph.db -> stdout
    python -m codebase_kg.export -o graph.json
    python -m codebase_kg.export path/to.db --ids feed_ranker,saved_article

This is the read half of the refresh loop: export → edit the JSON → build. It is
lossless, so a build of an unedited export reproduces the same file byte for byte.

`--ids` exports a subset, for the common case of reworking a handful of nodes
without loading a large graph into context. Note that a subset build would drop
edges to the nodes left out, so `--ids` is for inspection and for editing that is
merged back into a full document — not for rebuilding the graph from.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
from collections.abc import Collection
from pathlib import Path

from . import cli, codec
from .models import KnownIssue, Requirement, RequirementFormatError, RequirementLink
from .schema import (
    KNOWN_ISSUE_TABLE,
    REQUIREMENT_LINK_TABLE,
    REQUIREMENT_TABLE,
    has_known_issue_table,
    has_requirement_table,
)
from .store import CodeGraph, StoreError, discover_graph

DEFAULT_SOURCE = Path("knowledge") / "code_graph.db"


def read_requirements(
    conn: sqlite3.Connection, linking: Collection[str] | None = None
) -> list[Requirement]:
    """Every requirement with its links; `conn` needs `sqlite3.Row` rows.

    `linking` keeps the requirements with a link to one of those node ids.
    """
    if not has_requirement_table(conn):
        return []
    args: tuple[str, ...] = () if linking is None else tuple(linking)
    marks = ",".join("?" * len(args))

    def scoped(column: str) -> str:
        if linking is None:
            return ""
        return (
            f" WHERE {column} IN"
            f" (SELECT req_id FROM {REQUIREMENT_LINK_TABLE} WHERE node_id IN ({marks}))"
        )

    links: dict[str, list[RequirementLink]] = {}
    for row in conn.execute(
        f"SELECT * FROM {REQUIREMENT_LINK_TABLE}{scoped('req_id')}"
        " ORDER BY req_id, kind, coalesce(node_id, target)",
        args,
    ):
        links.setdefault(row["req_id"], []).append(RequirementLink.from_row(row))
    return [
        Requirement.from_row(row, links=links.get(row["id"], []))
        for row in conn.execute(
            f"SELECT * FROM {REQUIREMENT_TABLE}{scoped('id')} ORDER BY id", args
        )
    ]


def read_known_issues(conn: sqlite3.Connection) -> list[KnownIssue]:
    """Every known issue; `conn` needs `sqlite3.Row` rows."""
    if not has_known_issue_table(conn):
        return []
    return [
        KnownIssue.from_row(row)
        for row in conn.execute(f"SELECT * FROM {KNOWN_ISSUE_TABLE} ORDER BY id")
    ]


def document_digest(doc: dict[str, object]) -> str:
    """SHA-256 of an export document as written, without its `exported_from` key.

    The digest is of the content, not of the database file. A build compares it with
    the graph it would replace, so a change to any row shows, and a row reordered by
    SQLite does not.
    """
    body = {k: v for k, v in doc.items() if k != "exported_from"}
    return hashlib.sha256((cli.dumps(body, indent=2) + "\n").encode("utf-8")).hexdigest()


def graph_document(source: Path, ids: Collection[str] | None = None) -> dict[str, object]:
    """The export document for the graph at `source`, with its `exported_from` digest.

    Raises `StoreError`, `sqlite3.DatabaseError`, `RequirementFormatError` or any other
    error the read raises. The caller reports it.
    """
    graph = CodeGraph(source)
    try:
        nodes = graph.all_nodes() if ids is None else graph.nodes(list(ids))
        doc = codec.to_dict(
            graph.meta,
            nodes,
            graph.sources(),
            requirements=graph.read(read_requirements),
            known_issues=graph.read(read_known_issues),
        )
    finally:
        graph.close()
    doc["exported_from"] = document_digest(doc)
    return doc


def graph_digest(source: Path) -> str | None:
    """The digest a build compares with, or None when `source` cannot be read."""
    try:
        doc = graph_document(source)
    except Exception:  # noqa: BLE001 - an unreadable graph has no digest to match
        return None
    return str(doc["exported_from"])


def main(argv: list[str] | None = None) -> int:
    cli.use_utf8()
    ap = argparse.ArgumentParser(
        prog="python -m codebase_kg.export",
        description="Export a code_graph.db to the JSON authoring format.",
    )
    ap.add_argument(
        "source", nargs="?", help=f"path to the graph (default: {DEFAULT_SOURCE})"
    )
    ap.add_argument("-o", "--out", help="write here instead of stdout")
    ap.add_argument("--ids", help="comma-separated node ids to export (default: all)")
    ap.add_argument("--indent", type=int, default=2, help="JSON indent (default: 2)")
    args = ap.parse_args(argv)

    # An explicit path is taken as given; otherwise walk up, so the command
    # works from a subdirectory the way the MCP server already does.
    if args.source:
        source = Path(args.source)
    else:
        found = discover_graph()
        if found is None:
            sys.stderr.write(
                f"[codebase-kg] no {DEFAULT_SOURCE.as_posix()} in this directory "
                "or any parent\n"
            )
            return 1
        source = found
    ids = None
    if args.ids:
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    try:
        doc = graph_document(source, ids)
    except StoreError as exc:
        sys.stderr.write(f"[codebase-kg] {exc}\n")
        return 1
    except (sqlite3.DatabaseError, RequirementFormatError) as exc:
        sys.stderr.write(f"[codebase-kg] cannot export {source}: {exc}\n")
        return 1
    except Exception as exc:  # noqa: BLE001 - git's textconv driver needs a message, not a traceback
        sys.stderr.write(
            f"[codebase-kg] cannot export {source}: {type(exc).__name__}: {exc}\n"
        )
        return 1

    if ids:
        missing = sorted(set(ids) - {n["id"] for n in doc["nodes"]})  # type: ignore[index]
        if missing:
            sys.stderr.write(f"[codebase-kg] no such node(s): {', '.join(missing)}\n")

    text = cli.dumps(doc, indent=args.indent)
    if args.out:
        try:
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"[codebase-kg] cannot write {args.out}: {exc}\n")
            return 1
        print(f"[codebase-kg] wrote {args.out} ({len(doc['nodes'])} nodes)")  # type: ignore[arg-type]
    else:
        # Bytes, not console-encoded text: git's textconv driver reads this
        # stdout directly, and a cp1252 console cannot encode the em-dashes and
        # arrows that descriptions routinely contain.
        cli.write_out(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
