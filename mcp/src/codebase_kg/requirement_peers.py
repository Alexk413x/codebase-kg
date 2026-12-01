"""Requirement links into peer graphs (SCHEMA.md §14.3, §14.6). Stdlib only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from . import coverage, export, models, schema, staleness
from .links import (
    ExternalLink,
    LinkError,
    Resolution,
    _check_db_file,
    _quote,
    normalize_target,
    peer_node_table,
    split_target,
)

PEERS_KEY = "peers"


# `_open_read_only` and `_find_node` repeat the body of `links.resolve` instead of sharing it,
# because other plugins copy links.py and it carries no helper for them.
def _open_read_only(peer: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{peer.resolve().as_uri()}?mode=ro", uri=True)


def _find_node(con: sqlite3.Connection, node_id: str) -> tuple[Resolution, str | None]:
    """The outcome of looking `node_id` up in an open peer, and the peer's entity table."""
    table = peer_node_table(con)
    if table is None:
        return Resolution.PEER_UNREADABLE, None
    row = con.execute(
        f"SELECT 1 FROM {_quote(table)} WHERE id = ?",
        (node_id,),
    ).fetchone()
    return (Resolution.OK if row is not None else Resolution.DANGLING), table


def _canonical(path: Path) -> Path:
    try:
        return path.resolve()
    # Before Python 3.13, `resolve` raises RuntimeError on a symlink loop.
    except (OSError, RuntimeError, ValueError):
        return path


def _peer_entries(
    meta: models.Meta, graph_path: str | Path, external_links: Iterable[ExternalLink]
) -> tuple[list[Path], list[str]]:
    """The peer graph paths, and the `meta.peers` entries refused as absolute."""
    db_files: list[str] = []
    absolute: set[str] = set()
    if PEERS_KEY in meta.extra:
        for line in meta.extra[PEERS_KEY].splitlines():
            entry = line.strip()
            if not entry:
                continue
            db_file = normalize_target(entry)
            try:
                _check_db_file(entry, db_file)
            except LinkError:
                absolute.add(entry)
            else:
                db_files.append(db_file)
    else:
        for link in external_links:
            with suppress(LinkError):
                db_files.append(split_target(link.target)[0])
    graph = Path(graph_path)
    found = {_canonical(graph.parent / db_file) for db_file in db_files}
    return sorted(found - {_canonical(graph)}), sorted(absolute)


def peer_paths(
    meta: models.Meta, graph_path: str | Path, external_links: Iterable[ExternalLink]
) -> list[Path]:
    """The graphs whose requirements may link into this one (SCHEMA.md §14.6).

    `meta.peers` names them when the key is present, and the `external_links`
    targets otherwise. A peer that is absent from disk stays in the list.
    """
    return _peer_entries(meta, graph_path, external_links)[0]


def _peer_fingerprint(
    con: sqlite3.Connection, requirement: models.Requirement, node_id: str, peer_dir: Path
) -> str | None:
    try:
        root = con.execute("SELECT value FROM meta WHERE key = 'root'").fetchone()
        paths = [r[0] for r in con.execute("SELECT DISTINCT path FROM anchor ORDER BY path")]
        anchors = con.execute(
            "SELECT path, symbol FROM anchor WHERE node_id = ? ORDER BY ord", (node_id,)
        ).fetchall()
    except sqlite3.Error:
        return None
    if not all(isinstance(path, str) for path in paths):
        return None
    try:
        base = coverage.resolve_source_base(peer_dir, str(root[0]) if root else "", paths)
        if base is None:
            return None
        node = models.Node(
            id=node_id,
            anchors=[models.Anchor(path=path, symbol=symbol) for path, symbol in anchors],
        )
        return staleness.current_link_fingerprint(requirement, node, base)
    except (OSError, ValueError):
        return None


def target_fingerprint(
    requirement: models.Requirement, target: str, graph_path: str | Path
) -> tuple[Resolution, str | None]:
    """Follow a requirement link's `target` and fingerprint the node it names.

    `graph_path` is the graph that holds the requirement. `(OK, None)` means the
    node exists but its source cannot be fingerprinted from here.
    """
    try:
        db_file, node_id = split_target(target)
    except LinkError:
        return Resolution.MALFORMED, None

    peer = Path(graph_path).parent / db_file
    try:
        if not peer.is_file():
            return Resolution.PEER_ABSENT, None
        con = _open_read_only(peer)
    except (OSError, ValueError, sqlite3.Error):
        return Resolution.PEER_UNREADABLE, None
    try:
        outcome, table = _find_node(con, node_id)
        if outcome is not Resolution.OK:
            return outcome, None
        # Only a code graph's `anchor` rows belong to the entity the target names.
        if table != schema.NODE_TABLE:
            return outcome, None
        return outcome, _peer_fingerprint(con, requirement, node_id, _canonical(peer).parent)
    except sqlite3.Error:
        return Resolution.PEER_UNREADABLE, None
    finally:
        con.close()


def target_link_state(
    link: models.RequirementLink, requirement: models.Requirement, graph_path: str | Path
) -> str:
    """The SCHEMA.md §14.3 state of a `target` link held by the graph at `graph_path`."""
    outcome, current = target_fingerprint(requirement, link.target or "", graph_path)
    if outcome in (Resolution.MALFORMED, Resolution.DANGLING):
        return "broken"
    if outcome is not Resolution.OK:
        return "unverifiable"
    return staleness.link_state(link.fingerprint, current)


@dataclass(frozen=True)
class PeerRequirementLink:
    """A link held by a peer graph that names a node of this graph."""

    peer: Path
    requirement: models.Requirement
    link: models.RequirementLink


def _names(target: str | None, peer_dir: Path, graph: Path, node_id: str) -> bool:
    if target is None:
        return False
    try:
        db_file, named = split_target(target)
    except LinkError:
        return False
    # By resolved path, because sibling repos all call their graph code_graph.db.
    return named == node_id and _canonical(peer_dir / db_file) == graph


def _links_naming(peer: Path, graph: Path, node_id: str) -> list[PeerRequirementLink]:
    con = _open_read_only(peer)
    try:
        con.row_factory = sqlite3.Row
        if peer_node_table(con) is None:
            raise sqlite3.DatabaseError("it has no entity table")
        found: list[PeerRequirementLink] = []
        for requirement in export.read_requirements(con):
            named = [
                x for x in requirement.links if _names(x.target, peer.parent, graph, node_id)
            ]
            if not named:
                continue
            rule = (requirement.requirement, requirement.acceptance)
            if not all(isinstance(text, str) for text in rule):
                raise TypeError(f"requirement {requirement.id!r}: rule text is not a string")
            found += [PeerRequirementLink(peer, requirement, x) for x in named]
        return found
    finally:
        con.close()


def peer_requirement_links(
    graph_path: str | Path,
    node_id: str,
    meta: models.Meta,
    external_links: Iterable[ExternalLink],
) -> tuple[list[PeerRequirementLink], list[str]]:
    """The peer requirement links that name `node_id` of the graph at `graph_path`.

    Returns the links, ordered by peer, requirement id and link kind, and one
    warning for each peer that had to be skipped.
    """
    peers, absolute = _peer_entries(meta, graph_path, external_links)
    warnings = [
        f"{entry}: a meta.peers path must be relative to knowledge/, not an absolute path"
        for entry in absolute
    ]
    graph = _canonical(Path(graph_path))
    found: list[PeerRequirementLink] = []
    for peer in peers:
        try:
            if not peer.is_file():
                warnings.append(
                    f"{peer}: peer graph not in this repo — supported, "
                    "its requirements are unverifiable here"
                )
                continue
            found += _links_naming(peer, graph, node_id)
        # TypeError and IndexError come from rows the models cannot build.
        except (OSError, ValueError, TypeError, IndexError, sqlite3.Error) as exc:
            warnings.append(
                f"{peer}: peer file is not a graph we can read — unknown, not broken ({exc})"
            )
    return found, warnings
