"""Requirement links into peer graphs (SCHEMA.md §14.3, §14.6). Stdlib only."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from types import TracebackType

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
PEER_ABSENT_WARNING = (
    "{peer}: peer graph not in this repo — supported, its requirements are unverifiable here"
)
PEER_UNREADABLE_WARNING = (
    "{peer}: peer file is not a graph we can read — unknown, not broken ({reason})"
)
ABSOLUTE_PEER_WARNING = (
    "{entry}: a meta.peers path must be relative to knowledge/, not an absolute path"
)


# Opening a peer and looking a node up repeat the body of `links.resolve` instead of sharing
# it, because other plugins copy links.py and it carries no helper for them.
def _open_read_only(peer: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{peer.resolve().as_uri()}?mode=ro", uri=True)


def _canonical(path: Path) -> Path:
    try:
        return path.resolve()
    # Before Python 3.13, `resolve` raises RuntimeError on a symlink loop.
    except (OSError, RuntimeError, ValueError):
        return path


def _peer_entries(
    meta: models.Meta | None,
    graph_path: str | Path,
    external_links: Iterable[ExternalLink],
) -> tuple[list[Path], list[str]]:
    """The peer graph paths as the filesystem reads them, and the entries refused as absolute.

    The paths are unresolved, because `resolve` folds a `..` that follows a missing
    directory and so turns an absent peer into a hit. They are unique by resolved
    path and sorted by it.
    """
    db_files: list[str] = []
    absolute: set[str] = set()
    if meta is not None and PEERS_KEY in meta.extra:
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
    found: dict[Path, Path] = {}
    for db_file in sorted(set(db_files)):
        path = graph.parent / db_file
        found.setdefault(_canonical(path), path)
    own = _canonical(graph)
    return [found[key] for key in sorted(found) if key != own], sorted(absolute)


def peer_paths(
    meta: models.Meta, graph_path: str | Path, external_links: Iterable[ExternalLink]
) -> list[Path]:
    """The graphs whose requirements may link into this one (SCHEMA.md §14.6).

    `meta.peers` names them when the key is present, and the `external_links`
    targets otherwise. A peer that is absent from disk stays in the list.
    """
    return [_canonical(path) for path in _peer_entries(meta, graph_path, external_links)[0]]


@dataclass(frozen=True)
class PeerRequirementLink:
    """A link held by a peer graph that names a node of this graph."""

    peer: Path
    requirement: models.Requirement
    link: models.RequirementLink


def _named_node(
    target: str | None, peer_dir: Path, graph: Path, node_ids: Collection[str]
) -> str | None:
    """The one of `node_ids` in `graph` that a target held in `peer_dir` names."""
    if target is None:
        return None
    try:
        db_file, node_id = split_target(target)
    except LinkError:
        return None
    # By resolved path, because sibling repos all call their graph code_graph.db.
    if node_id not in node_ids or _canonical(peer_dir / db_file) != graph:
        return None
    return node_id


class _Peer:
    """One peer graph: its connection, opened on first use, and its warning."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.warning = ""
        self.table: str | None = None
        self._conn: sqlite3.Connection | None = None
        self._tried = False

    def absent(self) -> None:
        self.warning = self.warning or PEER_ABSENT_WARNING.format(peer=self.path)

    def unreadable(self, reason: object) -> None:
        self.warning = self.warning or PEER_UNREADABLE_WARNING.format(
            peer=self.path, reason=reason
        )

    def open(self) -> bool:
        """True when the peer is open and has an entity table. A failure is not retried."""
        if not self._tried:
            self._tried = True
            try:
                self._conn = _open_read_only(self.path)
                self._conn.row_factory = sqlite3.Row
                self.table = peer_node_table(self._conn)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.unreadable(exc)
            else:
                if self.table is None:
                    self.unreadable("it has no entity table")
        return self.table is not None

    @property
    def conn(self) -> sqlite3.Connection:
        assert self._conn is not None, "only an open peer is queried"
        return self._conn

    def entity(self, column: str, node_id: str) -> sqlite3.Row | None:
        """`column` of the entity table's row for `node_id`."""
        return self.conn.execute(
            f"SELECT {column} FROM {_quote(self.table or '')} WHERE id = ?", (node_id,)
        ).fetchone()

    @cached_property
    def source_base(self) -> Path | None:
        """The directory this code graph's anchor paths resolve against, if in reach."""
        try:
            root = self.conn.execute("SELECT value FROM meta WHERE key = 'root'").fetchone()
            rows = self.conn.execute("SELECT DISTINCT path FROM anchor ORDER BY path")
            paths = [row[0] for row in rows]
            if not all(isinstance(path, str) for path in paths):
                return None
            return coverage.resolve_source_base(
                self.path.parent, str(root[0]) if root else "", paths
            )
        except (OSError, ValueError, sqlite3.Error):
            return None

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()


class PeerSet(AbstractContextManager["PeerSet"]):
    """A read-only session over the peers of the graph at `graph_path`, for one call.

    Each peer is opened at most once, and each peer source file is hashed at most once.
    """

    def __init__(
        self,
        graph_path: str | Path,
        meta: models.Meta | None = None,
        external_links: Iterable[ExternalLink] = (),
    ) -> None:
        self._graph = Path(graph_path)
        self._paths, self._absolute = _peer_entries(meta, graph_path, external_links)
        # Insertion order is the order of `warnings`.
        self._peers: dict[Path, _Peer] = {}
        self._digests: dict[Path, str | None] = {}
        self._listed = False
        self._closed = False

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close every connection. Following a peer afterwards raises RuntimeError."""
        self._closed = True
        for peer in self._peers.values():
            peer.close()

    @property
    def paths(self) -> list[Path]:
        """The list `peer_paths` returns."""
        return [_canonical(path) for path in self._paths]

    @property
    def warnings(self) -> list[str]:
        """Each peer that had to be skipped, in the order the set first touched it.

        Once `requirement_links` has run, the refused `meta.peers` entries come first.
        """
        absolute = self._absolute if self._listed else []
        refused = [ABSOLUTE_PEER_WARNING.format(entry=entry) for entry in absolute]
        return refused + [peer.warning for peer in self._peers.values() if peer.warning]

    def requirement_links(
        self, node_ids: Collection[str]
    ) -> dict[str, list[PeerRequirementLink]]:
        """The links of the peers in `paths` that name one of `node_ids`, by node id.

        Each list is ordered by peer, requirement id and link kind.
        """
        found: dict[str, list[PeerRequirementLink]] = {node_id: [] for node_id in node_ids}
        self._listed = True
        graph = _canonical(self._graph)
        for path in self._paths:
            outcome, peer = self._reach(path)
            if outcome is not Resolution.OK:
                continue
            try:
                rows = _links_naming(peer, graph, found.keys())
            # TypeError and IndexError come from rows the models cannot build.
            except (OSError, ValueError, TypeError, IndexError, sqlite3.Error) as exc:
                peer.unreadable(exc)
                continue
            for node_id, row in rows:
                found[node_id].append(row)
        return found

    def target_fingerprint(
        self, requirement: models.Requirement, target: str
    ) -> tuple[Resolution, str | None]:
        """Follow a requirement link's `target` and fingerprint the node it names.

        `(OK, None)` means the node exists but its source cannot be fingerprinted
        from here. A node with no source files, such as an entity of a graph that is
        not a code graph, gets the fingerprint of the requirement text alone. The
        target may name a peer outside `paths`.
        """
        outcome, peer, node_id = self._lookup(target)
        if peer is None:
            return outcome, None
        # Only a code graph's `anchor` rows belong to the entity the target names.
        if peer.table != schema.NODE_TABLE:
            return outcome, self._text_fingerprint(requirement)
        return outcome, self._fingerprint(peer, requirement, node_id)

    def target_state(
        self, link: models.RequirementLink, requirement: models.Requirement
    ) -> str:
        """The SCHEMA.md §14.3 state of a `target` link held by this graph."""
        outcome, current = self.target_fingerprint(requirement, link.target or "")
        if outcome in (Resolution.MALFORMED, Resolution.DANGLING):
            return "broken"
        return staleness.link_state(link.fingerprint, current)

    def target_description(self, target: str) -> str | None:
        """The description of the entity `target` names, or None when out of reach."""
        _, peer, node_id = self._lookup(target)
        if peer is None:
            return None
        # An entity table of another graph kind may carry no description column.
        try:
            row = peer.entity("description", node_id)
        except sqlite3.Error:
            return None
        return row[0] if row is not None and isinstance(row[0], str) else None

    def _reach(self, path: Path) -> tuple[Resolution, _Peer]:
        """The peer at `path`, opened on first use, and whether it can be queried."""
        if self._closed:
            raise RuntimeError("the PeerSet is closed")
        key = _canonical(path)
        if key not in self._peers:
            self._peers[key] = _Peer(key)
        peer = self._peers[key]
        try:
            # The unresolved path, as in `links.resolve`: `resolve` folds a `..` that
            # follows a missing directory, which would turn an absent peer into a hit.
            if not path.is_file():
                peer.absent()
                return Resolution.PEER_ABSENT, peer
        except (OSError, ValueError) as exc:
            peer.unreadable(exc)
            return Resolution.PEER_UNREADABLE, peer
        return (Resolution.OK if peer.open() else Resolution.PEER_UNREADABLE), peer

    def _lookup(self, target: str) -> tuple[Resolution, _Peer | None, str]:
        """The outcome of following `target`; the peer is given only when it is OK."""
        try:
            db_file, node_id = split_target(target)
        except LinkError:
            return Resolution.MALFORMED, None, ""
        outcome, peer = self._reach(self._graph.parent / db_file)
        if outcome is not Resolution.OK:
            return outcome, None, node_id
        try:
            row = peer.entity("1", node_id)
        except sqlite3.Error as exc:
            peer.unreadable(exc)
            return Resolution.PEER_UNREADABLE, None, node_id
        if row is None:
            return Resolution.DANGLING, None, node_id
        return Resolution.OK, peer, node_id

    @staticmethod
    def _text_fingerprint(requirement: models.Requirement) -> str:
        return staleness.fingerprint(requirement.requirement, requirement.acceptance, {})

    def _fingerprint(
        self, peer: _Peer, requirement: models.Requirement, node_id: str
    ) -> str | None:
        try:
            anchors = peer.conn.execute(
                "SELECT path, symbol FROM anchor WHERE node_id = ? ORDER BY ord", (node_id,)
            ).fetchall()
            if not all(isinstance(path, str) for path, _ in anchors):
                return None
            node = models.Node(
                id=node_id,
                anchors=[models.Anchor(path=path, symbol=symbol) for path, symbol in anchors],
            )
            paths = sorted({anchor.path for anchor in node.anchors})
            if not paths:
                return self._text_fingerprint(requirement)
            base = peer.source_base
            if base is None:
                return None
            read = {path: self._digest(base, path) for path in paths}
            digests = {path: sha for path, sha in read.items() if sha is not None}
            if len(digests) < len(read):
                return None
            return staleness.fingerprint(
                requirement.requirement, requirement.acceptance, digests
            )
        except (OSError, ValueError, sqlite3.Error):
            return None

    def _digest(self, base: Path, path: str) -> str | None:
        file = base / path
        if file not in self._digests:
            self._digests[file] = staleness.digest_tree([path], base).get(path)
        return self._digests[file]


def _links_naming(
    peer: _Peer, graph: Path, node_ids: Collection[str]
) -> list[tuple[str, PeerRequirementLink]]:
    found: list[tuple[str, PeerRequirementLink]] = []
    for requirement in export.read_requirements(peer.conn):
        named = [
            (node_id, link)
            for link in requirement.links
            if (node_id := _named_node(link.target, peer.path.parent, graph, node_ids))
            is not None
        ]
        if not named:
            continue
        rule = (requirement.requirement, requirement.acceptance)
        if not all(isinstance(text, str) for text in rule):
            raise TypeError(f"requirement {requirement.id!r}: rule text is not a string")
        found += [
            (node_id, PeerRequirementLink(peer.path, requirement, link))
            for node_id, link in named
        ]
    return found


def target_fingerprint(
    requirement: models.Requirement, target: str, graph_path: str | Path
) -> tuple[Resolution, str | None]:
    """`PeerSet.target_fingerprint` for one target of the graph at `graph_path`."""
    with PeerSet(graph_path) as peers:
        return peers.target_fingerprint(requirement, target)


def target_link_state(
    link: models.RequirementLink, requirement: models.Requirement, graph_path: str | Path
) -> str:
    """The SCHEMA.md §14.3 state of a `target` link held by the graph at `graph_path`."""
    with PeerSet(graph_path) as peers:
        return peers.target_state(link, requirement)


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
    with PeerSet(graph_path, meta, external_links) as peers:
        return peers.requirement_links([node_id])[node_id], peers.warnings
