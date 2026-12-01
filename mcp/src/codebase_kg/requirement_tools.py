"""Read-only requirement and known-issue queries (SCHEMA.md §14, §15). Stdlib only.

A v3 or v4 graph holds no requirements of its own, but the peer links that name its nodes
still count (§14.6). A caller that already resolved the source base passes it as `source_base`, where None means no source tree.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable, Iterator
from contextlib import closing, contextmanager
from functools import cached_property
from pathlib import Path
from typing import Any

from . import coverage, export, models, overlap, requirement_peers, schema, staleness
from .store import CodeGraph, tokenize

SIMILAR_LIMIT = 5
_LOCAL = "."
# Mirrors store._MIN_PREFIX (3), the shortest token that is matched as a prefix.
_MIN_PREFIX = 3
# Marks `source_base` as not passed, because None is a resolved answer.
_NOT_PASSED: Any = object()
_REQUIREMENT_KEYS = ("id", "title", "status", "kind", "state", "graph")
_ISSUE_KEYS = ("id", "symptom", "workaround", "url", "state")
_LINK_STATES = ("confirmed", "suspect", "unconfirmed", "unverifiable", "broken")
_ISSUE_STATES = ("unchecked", "unverifiable", "checked", "recheck")
_REASONS = {
    "suspect": "the code or the requirement text changed since the confirmation",
    "unconfirmed": "nobody has confirmed the link",
    "unverifiable": "a source file or the peer graph is not in reach",
    "broken": "the target is malformed or names no node of the peer graph",
}


class _Source:
    """The files under this graph's source base, each hashed at most once."""

    def __init__(self, base: Path | None) -> None:
        self.base = base
        self._read: dict[str, str | None] = {}

    def link_fingerprint(
        self, requirement: models.Requirement, paths: Iterable[str]
    ) -> str | None:
        if self.base is None:
            return None
        wanted = set(paths)
        missing = wanted - self._read.keys()
        try:
            found = staleness.digest_tree(missing, self.base)
        except (OSError, ValueError):
            return None
        self._read.update((path, found.get(path)) for path in missing)
        digests = {path: sha for path in wanted if (sha := self._read[path]) is not None}
        if len(digests) < len(wanted):
            return None
        return staleness.fingerprint(requirement.requirement, requirement.acceptance, digests)


class _Session:
    """What one call has read: the graph, its peers and the digests of its files."""

    def __init__(
        self,
        graph: CodeGraph,
        conn: sqlite3.Connection,
        peers: requirement_peers.PeerSet,
        repo_root: str | None,
        source_base: Path | None,
    ) -> None:
        self.graph = graph
        self.conn = conn
        self.peers = peers
        self._repo_root = repo_root
        self._source_base = source_base
        self._nodes: dict[str, models.Node] = {}
        self._issue_states: dict[tuple[str, str | None], str] = {}

    @cached_property
    def has_requirements(self) -> bool:
        return schema.has_requirement_table(self.conn)

    @cached_property
    def requirements(self) -> list[models.Requirement]:
        return export.read_requirements(self.conn)

    @cached_property
    def known_issues(self) -> list[models.KnownIssue]:
        return export.read_known_issues(self.conn)

    @cached_property
    def source(self) -> _Source:
        base = self._source_base
        if base is _NOT_PASSED:
            base = coverage.resolve_source_base(
                self.graph.path.parent,
                self.graph.meta.root,
                self.graph.anchor_paths(),
                self._repo_root,
            )
        return _Source(base)

    def nodes(self, ids: Iterable[str | None]) -> dict[str, models.Node]:
        """Load the nodes named in `ids` and return every node loaded so far."""
        missing = sorted({i for i in ids if i is not None} - self._nodes.keys())
        self._nodes.update((n.id, n) for n in self.graph.nodes(missing, with_edges=False))
        return self._nodes

    def local_state(
        self,
        requirement: models.Requirement,
        link: models.RequirementLink,
        node: models.Node,
    ) -> str:
        """The state of a link from `requirement` to a node of this graph."""
        current = self.source.link_fingerprint(requirement, [a.path for a in node.anchors])
        return staleness.link_state(link.fingerprint, current)

    def state(self, requirement: models.Requirement, link: models.RequirementLink) -> str:
        """The state of a link held by this graph."""
        if link.node_id is None:
            return self.peers.target_state(link, requirement)
        node = self.nodes([link.node_id]).get(link.node_id)
        if node is None:
            return "unverifiable"
        return self.local_state(requirement, link, node)

    def description(self, link: models.RequirementLink) -> str | None:
        """The description of the node a link held by this graph names."""
        if link.node_id is None:
            return self.peers.target_description(link.target or "")
        node = self.nodes([link.node_id]).get(link.node_id)
        return None if node is None else node.description

    def link_states(
        self,
    ) -> Iterator[tuple[models.Requirement, models.RequirementLink, str]]:
        self.nodes(link.node_id for r in self.requirements for link in r.links)
        for requirement in self.requirements:
            for link in requirement.links:
                yield requirement, link, self.state(requirement, link)

    def served(self, node_ids: Collection[str]) -> list[dict[str, str]]:
        """The requirement links, local and from peers, that name one of `node_ids`."""
        if not node_ids:
            return []
        wanted = set(node_ids)
        nodes = self.nodes(wanted)
        rows = [
            _served_row(r, link, link.node_id, self.state(r, link), _LOCAL)
            for r in self.requirements
            for link in r.links
            if link.node_id is not None and link.node_id in wanted
        ]
        inbound = [
            (found, node_id)
            for node_id, links in self.peers.requirement_links(wanted).items()
            for found in links
        ]
        for found, node_id in sorted(inbound, key=lambda pair: _peer_order(pair[0])):
            node = nodes.get(node_id)
            if node is not None:
                state = self.local_state(found.requirement, found.link, node)
                rows.append(
                    _served_row(
                        found.requirement, found.link, node_id, state, str(found.peer)
                    )
                )
        return rows

    def issue_state(self, issue: models.KnownIssue) -> str:
        key = (issue.node_id, issue.fingerprint)
        if key not in self._issue_states:
            node = self.nodes([issue.node_id]).get(issue.node_id)
            base = self.source.base
            state = "unchecked" if issue.fingerprint is None else "unverifiable"
            if node is not None and base is not None:
                state = staleness.known_issue_state(issue, node, base)
            self._issue_states[key] = state
        return self._issue_states[key]

    def issue_rows(self, node_ids: Collection[str] | None = None) -> list[dict[str, str]]:
        wanted = None if node_ids is None else set(node_ids)
        issues = [i for i in self.known_issues if wanted is None or i.node_id in wanted]
        self.nodes(i.node_id for i in issues)
        return [
            {
                "id": i.id,
                "node": i.node_id,
                "symptom": i.symptom,
                "workaround": i.workaround,
                "url": i.url,
                "state": self.issue_state(i),
                "checked_reason": i.checked_reason,
            }
            for i in issues
        ]


@contextmanager
def _session(
    graph: CodeGraph,
    repo_root: str | None = None,
    source_base: Path | None = _NOT_PASSED,
) -> Iterator[_Session]:
    external = [link for _, link in graph.external_links()]
    peers = requirement_peers.PeerSet(graph.path, graph.meta, external)
    # `export` and `overlap` take a connection, and `CodeGraph` exposes none.
    database = closing(sqlite3.connect(f"{graph.path.as_uri()}?mode=ro", uri=True))
    with database as conn, peers:
        conn.row_factory = sqlite3.Row
        yield _Session(graph, conn, peers, repo_root, source_base)


def _peer_order(
    found: requirement_peers.PeerRequirementLink,
) -> tuple[Path, str, str, str]:
    return found.peer, found.requirement.id, found.link.kind, found.link.target or ""


def _served_row(
    requirement: models.Requirement,
    link: models.RequirementLink,
    node_id: str,
    state: str,
    source: str,
) -> dict[str, str]:
    return {
        "id": requirement.id,
        "title": requirement.title,
        "status": requirement.status,
        "origin": requirement.origin,
        "kind": link.kind,
        "node": node_id,
        "state": state,
        "graph": source,
    }


def _pick(row: dict[str, str], keys: tuple[str, ...]) -> dict[str, str]:
    return {key: row[key] for key in keys}


def _end(link: models.RequirementLink) -> dict[str, str]:
    if link.node_id is not None:
        return {"node": link.node_id}
    return {"target": link.target or ""}


def _link_row(
    link: models.RequirementLink, state: str, description: str | None
) -> dict[str, Any]:
    return {
        "kind": link.kind,
        **_end(link),
        "state": state,
        "cleared_reason": link.cleared_reason,
        "confirmed": link.fingerprint is not None,
        "description": description,
    }


def _requirement_row(requirement: models.Requirement, state: str) -> dict[str, str]:
    return {
        "id": requirement.id,
        "title": requirement.title,
        "requirement": requirement.requirement,
        "acceptance": requirement.acceptance,
        "why": requirement.why,
        "status": requirement.status,
        "gap": requirement.gap,
        "origin": requirement.origin,
        "section": requirement.section,
        "state": state,
    }


def _node_ids(graph: CodeGraph, node_or_path: str) -> list[str]:
    if graph.node(node_or_path) is not None:
        return [node_or_path]
    return [node.id for node, _ in graph.by_path(node_or_path)]


def kg_requirement(
    graph: CodeGraph,
    id: str,
    repo_root: str | None = None,
    *,
    source_base: Path | None = _NOT_PASSED,
) -> dict[str, Any]:
    """One requirement, its links with their states, and the nearest similar ones."""
    with _session(graph, repo_root, source_base) as session:
        requirement = next((r for r in session.requirements if r.id == id), None)
        if requirement is None:
            return {
                "found": False,
                "id": id,
                "error": f"no requirement has the id {id!r}",
                "similar": overlap.nearest(session.conn, id, "", limit=SIMILAR_LIMIT),
            }
        session.nodes(link.node_id for link in requirement.links)
        links = [
            _link_row(link, session.state(requirement, link), session.description(link))
            for link in requirement.links
        ]
        state = staleness.requirement_state(row["state"] for row in links)
        return {
            "requirement": _requirement_row(requirement, state),
            "links": links,
            "similar": overlap.nearest(
                session.conn,
                requirement.title,
                requirement.requirement,
                limit=SIMILAR_LIMIT,
                exclude_id=id,
            ),
            "warnings": session.peers.warnings,
        }


def kg_requirements_for(
    graph: CodeGraph,
    node_or_path: str,
    repo_root: str | None = None,
    *,
    source_base: Path | None = _NOT_PASSED,
) -> dict[str, Any]:
    """The requirements served by a node, or by the nodes anchoring a path."""
    node_ids = _node_ids(graph, node_or_path)
    with _session(graph, repo_root, source_base) as session:
        requirements = session.served(node_ids)
        return {
            "node_ids": node_ids,
            "requirements": requirements,
            "warnings": session.peers.warnings,
        }


def kg_overlaps(graph: CodeGraph, threshold: float = 0.4) -> dict[str, Any]:
    """Similar requirement pairs and possible duplicate implementations (§14.5)."""
    if not 0 <= threshold <= 1:
        return {"error": f"threshold must be between 0 and 1, not {threshold!r}"}
    with _session(graph) as session:
        return {
            "threshold": threshold,
            "requirement_pairs": overlap.requirement_pairs(session.conn, threshold),
            "duplicate_implementations": overlap.duplicate_implementations(session.conn),
        }


def kg_known_issues(
    graph: CodeGraph,
    node_or_path: str | None = None,
    repo_root: str | None = None,
    *,
    source_base: Path | None = _NOT_PASSED,
) -> dict[str, Any]:
    node_ids = None if node_or_path is None else _node_ids(graph, node_or_path)
    with _session(graph, repo_root, source_base) as session:
        return {"known_issues": session.issue_rows(node_ids)}


def node_requirements(
    graph: CodeGraph,
    node_id: str,
    repo_root: str | None = None,
    *,
    source_base: Path | None = _NOT_PASSED,
) -> tuple[list[dict[str, str]], list[str]]:
    """The requirements one node serves, and a warning for each peer skipped."""
    with _session(graph, repo_root, source_base) as session:
        rows = [_pick(row, _REQUIREMENT_KEYS) for row in session.served([node_id])]
        return rows, session.peers.warnings


def node_known_issues(
    graph: CodeGraph,
    node_id: str,
    repo_root: str | None = None,
    *,
    source_base: Path | None = _NOT_PASSED,
) -> list[dict[str, str]]:
    with _session(graph, repo_root, source_base) as session:
        return [_pick(row, _ISSUE_KEYS) for row in session.issue_rows([node_id])]


def node_fields(
    graph: CodeGraph,
    node_ids: Collection[str],
    repo_root: str | None = None,
    *,
    source_base: Path | None = _NOT_PASSED,
) -> tuple[dict[str, dict[str, list[dict[str, str]]]], list[str]]:
    """What `node_requirements` and `node_known_issues` give, for several nodes at once."""
    with _session(graph, repo_root, source_base) as session:
        fields: dict[str, dict[str, list[dict[str, str]]]] = {
            i: {"requirements": [], "known_issues": []} for i in node_ids
        }
        for row in session.served(fields):
            fields[row["node"]]["requirements"].append(_pick(row, _REQUIREMENT_KEYS))
        for row in session.issue_rows(fields):
            fields[row["node"]]["known_issues"].append(_pick(row, _ISSUE_KEYS))
        return fields, session.peers.warnings


def search_requirements(graph: CodeGraph, query: str, limit: int = 10) -> list[dict[str, Any]]:
    tokens = tokenize(query)
    if not tokens or limit <= 0:
        return []
    # The expression `CodeGraph.search_ids` builds: quoting keeps input from being FTS syntax.
    match = " OR ".join(f'"{t}"*' if len(t) >= _MIN_PREFIX else f'"{t}"' for t in tokens)
    fts = schema.REQUIREMENT_FTS_TABLE
    with _session(graph) as session:
        if not session.has_requirements:
            return []
        try:
            rows = session.conn.execute(
                f"SELECT r.id, r.title, r.status, bm25({fts}) AS rank FROM {fts}"
                f" JOIN {schema.REQUIREMENT_TABLE} r ON r.id = {fts}.req_id"
                f" WHERE {fts} MATCH ? ORDER BY rank, r.id LIMIT ?",
                (match, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
    # FTS5 bm25 is near 1e-6 for a term found in most rows, so decimal places would give 0.
    return [
        {
            "id": row["id"],
            "title": row["title"],
            "status": row["status"],
            "score": float(f"{-float(row['rank']):.6g}"),
        }
        for row in rows
    ]


def requirement_stats(
    graph: CodeGraph,
    repo_root: str | None = None,
    changed_node_ids: Collection[str] = frozenset(),
    *,
    source_base: Path | None = _NOT_PASSED,
) -> dict[str, Any]:
    """Requirement, link and known-issue counts; every key is present."""
    by_status: dict[str, int] = dict.fromkeys(("planned", "partial", "done"), 0)
    by_origin: dict[str, int] = dict.fromkeys(("stated", "inferred"), 0)
    by_link_state: dict[str, int] = dict.fromkeys(_LINK_STATES, 0)
    by_issue_state: dict[str, int] = dict.fromkeys(_ISSUE_STATES, 0)
    serving: set[str] = set()
    unserved_changes = 0
    with _session(graph, repo_root, source_base) as session:
        for requirement in session.requirements:
            by_status[requirement.status] += 1
            by_origin[requirement.origin] += 1
            serving.update(x.node_id for x in requirement.links if x.node_id is not None)
        for _, _, state in session.link_states():
            by_link_state[state] += 1
        ids = session.conn.execute(f"SELECT id FROM {schema.NODE_TABLE}")
        every_id = {row["id"] for row in ids}
        named = session.peers.requirement_links(every_id)
        serving.update(node_id for node_id, links in named.items() if links)
        serving &= every_id
        unserved_changes = len(set(changed_node_ids) - serving)
        for issue in session.known_issues:
            by_issue_state[session.issue_state(issue)] += 1
        return {
            "total": sum(by_status.values()),
            "by_status": by_status,
            "by_origin": by_origin,
            "by_link_state": by_link_state,
            "nodes_serving": len(serving),
            "changed_nodes_serving_none": unserved_changes,
            "known_issues": {
                "total": len(session.known_issues),
                "by_state": by_issue_state,
            },
        }


def requirement_issues(
    graph: CodeGraph,
    repo_root: str | None = None,
    *,
    source_base: Path | None = _NOT_PASSED,
) -> list[dict[str, Any]]:
    """Every link that is not confirmed; only a broken one counts against `ok`."""
    with _session(graph, repo_root, source_base) as session:
        issues = [
            {
                "req_id": requirement.id,
                "kind": link.kind,
                **_end(link),
                "state": state,
                "message": (
                    f"requirement {requirement.id}: the {link.kind} link to "
                    f"{link.node_id or link.target} is {state}: {_REASONS[state]}"
                ),
                "counts_against_ok": state == "broken",
            }
            for requirement, link, state in session.link_states()
            if state != "confirmed"
        ]
    return sorted(
        issues, key=lambda x: (x["req_id"], x["kind"], x.get("node") or x.get("target"))
    )
