"""In-place schema upgrade for an existing `code_graph.db`. Stdlib only.

    python -m codebase_kg.upgrade                             # knowledge/code_graph.db
    python -m codebase_kg.upgrade path/to.db --source-root .
    python -m codebase_kg.upgrade --covers 'app/src/**/*.kt' --covers '**/*.gradle.kts'

A v2 graph carries no declared coverage and no anchor hashes, so it cannot
answer either of the questions v3 added — "which files was this supposed to
cover?" and "has the source moved under this description?". A v3 graph has no
`reference` table, and neither a v3 nor a v4 graph has the `requirement` or
`known_issue` tables. This rebuilds any of them as the current version,
preserving every node, anchor, edge, link, reference, requirement and known
issue verbatim, and stamping hashes from the working tree if it can find one.
It never writes or alters a requirement or known-issue fingerprint.

A v3 or v4 graph still opens without this (`schema.MIN_READABLE_VERSION`), and
a write tool that needs a missing table upgrades it in place. Running this is
how to move one deliberately.

It reads the old file with plain sqlite3 rather than through `CodeGraph`. The
store refuses a schema version it does not speak, and that check is worth
keeping strict — an upgrader is exactly the one caller that legitimately needs
to read an older shape, so it does so explicitly instead of loosening the rule
for everyone.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from . import cli, export, links, writer
from .coverage import resolve_source_base
from .links import ExternalLink
from .models import Anchor, KnownIssue, Meta, Node, Reference, Requirement
from .schema import (
    REFERENCE_TABLE,
    REQUIREMENT_LINK_TABLE,
    REQUIREMENT_TABLE,
    SCHEMA_VERSION,
    has_requirement_table,
)

DEFAULT_TARGET = Path("knowledge") / "code_graph.db"


class UpgradeError(RuntimeError):
    """The file cannot be upgraded. Nothing was written."""


@dataclass(frozen=True)
class GraphContents:
    version: int
    meta: Meta
    nodes: list[Node]
    sources: dict[str, str]
    requirements: list[Requirement]
    known_issues: list[KnownIssue]


def read_graph(path: Path) -> GraphContents:
    """The contents of a graph of any schema written so far.

    Table presence is probed rather than assumed, so every older shape reads
    through the same path and yields empty values for the tables it lacks.
    """
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise UpgradeError(f"cannot open {path}: {exc}") from exc
    conn.row_factory = sqlite3.Row
    try:
        try:
            rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
        except sqlite3.DatabaseError as exc:
            raise UpgradeError(f"{path} is not a code graph database ({exc})") from exc
        version = int(rows.get("schema_version", 0) or 0)
        if version > SCHEMA_VERSION:
            raise UpgradeError(
                f"{path} is schema v{version}, newer than the v{SCHEMA_VERSION} "
                "this version writes; update the plugin. Nothing was written."
            )
        _refuse_orphan_links(conn)
        return GraphContents(
            version=version,
            meta=Meta.from_rows(rows),
            nodes=_read_nodes(conn),
            sources=_read_sources(conn),
            requirements=export.read_requirements(conn),
            known_issues=export.read_known_issues(conn),
        )
    except UpgradeError:
        raise
    except Exception as exc:
        raise UpgradeError(f"cannot read {path}: {exc}") from exc
    finally:
        conn.close()


def read_any_version(path: Path) -> tuple[int, Meta, list[Node], dict[str, str]]:
    graph = read_graph(path)
    return graph.version, graph.meta, graph.nodes, graph.sources


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _read_sources(conn: sqlite3.Connection) -> dict[str, str]:
    if "source" not in _table_names(conn):
        return {}
    return {r["path"]: r["sha"] for r in conn.execute("SELECT path, sha FROM source")}


def _read_nodes(conn: sqlite3.Connection) -> list[Node]:
    tables = _table_names(conn)
    anchors: dict[str, list[Anchor]] = {}
    for r in conn.execute("SELECT node_id, path, symbol FROM anchor ORDER BY node_id, ord"):
        anchors.setdefault(r["node_id"], []).append(Anchor(path=r["path"], symbol=r["symbol"]))
    edges: dict[str, list[str]] = {}
    for r in conn.execute("SELECT src, dst FROM edge ORDER BY src, dst"):
        edges.setdefault(r["src"], []).append(r["dst"])

    # Probed like `source`: a graph written before `external_link` existed has no
    # such table, and an upgrade that dropped these rows would silently sever
    # every cross-graph link in the file.
    outbound: dict[str, list[ExternalLink]] = {}
    if links.TABLE in tables:
        for node_id, link in links.all_links(conn):
            outbound.setdefault(node_id, []).append(link)

    cited: dict[str, list[Reference]] = {}
    if REFERENCE_TABLE in tables:
        for r in conn.execute(
            f"SELECT node_id, kind, title, url, path, symbol FROM {REFERENCE_TABLE}"
            " ORDER BY node_id, ord"
        ):
            cited.setdefault(r["node_id"], []).append(Reference.from_row(r))

    return [
        Node.from_row(
            r,
            anchors=anchors.get(r["id"], []),
            edges=edges.get(r["id"], []),
            links=outbound.get(r["id"], []),
            references=cited.get(r["id"], []),
        )
        for r in conn.execute("SELECT * FROM node ORDER BY id")
    ]


def _refuse_orphan_links(conn: sqlite3.Connection) -> None:
    """A rebuild drops a link whose requirement row is gone, and reports success."""
    if not has_requirement_table(conn):
        return
    orphans = [
        r["req_id"]
        for r in conn.execute(
            f"SELECT DISTINCT req_id FROM {REQUIREMENT_LINK_TABLE}"
            f" WHERE req_id NOT IN (SELECT id FROM {REQUIREMENT_TABLE}) ORDER BY req_id"
        )
    ]
    if orphans:
        raise UpgradeError(f"requirement links name no requirement row: {', '.join(orphans)}")


def main(argv: list[str] | None = None) -> int:
    cli.use_utf8()
    ap = argparse.ArgumentParser(
        prog="python -m codebase_kg.upgrade",
        description=f"Upgrade a code_graph.db to schema v{SCHEMA_VERSION}.",
    )
    ap.add_argument("target", nargs="?", help=f"graph to upgrade (default: {DEFAULT_TARGET})")
    ap.add_argument(
        "--covers",
        action="append",
        default=[],
        help="glob of files the graph should cover, relative to `root` (repeatable). "
        "Without this the upgraded graph still cannot report coverage gaps.",
    )
    ap.add_argument(
        "--exempt",
        action="append",
        default=[],
        help="glob of files deliberately left uncovered (repeatable)",
    )
    ap.add_argument("--source-root", help="repo root the anchor paths resolve from")
    ap.add_argument(
        "--force", action="store_true", help="rebuild even if already at the current version"
    )
    args = ap.parse_args(argv)

    target = Path(args.target) if args.target else DEFAULT_TARGET
    if not target.is_file():
        sys.stderr.write(f"[codebase-kg] no graph at {target}\n")
        return 1

    try:
        graph = read_graph(target)
    except UpgradeError as exc:
        sys.stderr.write(f"[codebase-kg] {exc}\n")
        return 1
    version, meta, nodes = graph.version, graph.meta, graph.nodes

    if version == SCHEMA_VERSION and not (args.covers or args.exempt or args.force):
        print(f"[codebase-kg] {target} is already schema v{version}; nothing to do.")
        return 0

    if args.covers:
        meta.covers = args.covers
    if args.exempt:
        meta.exempt = args.exempt

    rels = [a.path for n in nodes for a in n.anchors]
    base = resolve_source_base(target.resolve().parent, meta.root, rels, args.source_root)

    try:
        report = writer.build(
            target,
            meta,
            nodes,
            source_root=base,
            sources=graph.sources,
            requirements=graph.requirements,
            known_issues=graph.known_issues,
            version=SCHEMA_VERSION,
        )
    except writer.BuildError as exc:
        _report_unwritten(target, f"refused to upgrade: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - the command reports every failure as a message
        _report_unwritten(target, f"upgrade failed: {type(exc).__name__}: {exc}")
        return 1

    print(f"[codebase-kg] upgraded {target}: schema v{version} -> v{SCHEMA_VERSION}")
    print(f"  nodes {report.nodes}   edges {report.edges}   anchors {report.anchors}")
    if base is None:
        print("  no source tree found — anchors carry no baseline hash.")
    else:
        print(f"  hashed {report.hashed}/{report.anchors} anchor(s) against {base}")
    if meta.covers:
        print(f"  covers  {len(meta.covers)} pattern(s)")
        if meta.exempt:
            print(f"  exempt  {len(meta.exempt)} pattern(s)")
    else:
        print("  no `covers` declared — coverage gaps stay invisible. Pass --covers.")
    return 0


def _report_unwritten(target: Path, reason: str) -> None:
    sys.stderr.write(
        f"[codebase-kg] {reason}\n"
        f"[codebase-kg] Nothing was written; {target} is untouched.\n"
    )


if __name__ == "__main__":
    sys.exit(main())
