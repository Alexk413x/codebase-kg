"""Similar requirements and duplicate implementations (SCHEMA.md §14.5). Stdlib only.

Every check reads the graph and gives the same result on every run. A v3 or v4
graph has no requirement tables, so each check returns an empty list for it.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator, Sequence
from itertools import combinations

from .schema import (
    REQUIREMENT_FTS_TABLE,
    REQUIREMENT_LINK_TABLE,
    REQUIREMENT_TABLE,
    has_requirement_table,
)

STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "each", "every", "for", "from",
    "in", "is", "it", "must", "no", "not", "of", "on", "or", "should", "that", "the",
    "this", "to", "when", "with",
})

_WORD = re.compile(r"[^\W_]+")
_CANDIDATE_LIMIT = 200

_CANDIDATES = f"""
SELECT r.id, r.title, r.requirement
FROM {REQUIREMENT_FTS_TABLE}
JOIN {REQUIREMENT_TABLE} AS r ON r.id = {REQUIREMENT_FTS_TABLE}.req_id
WHERE {REQUIREMENT_FTS_TABLE} MATCH ? AND r.id IS NOT ?
ORDER BY bm25({REQUIREMENT_FTS_TABLE}), r.id
LIMIT ?
"""

# A target link has a NULL `node_id`, so the `<` comparison leaves it out.
_DUPLICATES = f"""
SELECT one.req_id, one.node_id, two.node_id
FROM {REQUIREMENT_LINK_TABLE} AS one
JOIN {REQUIREMENT_LINK_TABLE} AS two
  ON two.req_id = one.req_id AND one.node_id < two.node_id
WHERE one.kind = 'implemented-by' AND two.kind = 'implemented-by'
  AND NOT EXISTS (SELECT 1 FROM edge WHERE src = one.node_id AND dst = two.node_id)
  AND NOT EXISTS (SELECT 1 FROM edge WHERE src = two.node_id AND dst = one.node_id)
ORDER BY one.req_id, one.node_id, two.node_id
"""


def tokens(text: str) -> frozenset[str]:
    """The lowercased words of `text`, without stop words."""
    return frozenset(word.lower() for word in _WORD.findall(text)) - STOP_WORDS


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    """The shared fraction of two token sets, 0.0 when both are empty."""
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _requirement_tokens(title: str, requirement: str) -> frozenset[str]:
    return tokens(f"{title} {requirement}")


def nearest(
    conn: sqlite3.Connection,
    title: str,
    requirement: str,
    limit: int = 5,
    exclude_id: str | None = None,
) -> list[dict[str, object]]:
    """The requirements most similar to the given text, as `id`, `title` and `score`."""
    query = _requirement_tokens(title, requirement)
    if limit <= 0 or not query or not has_requirement_table(conn):
        return []
    match = " OR ".join(f'"{word}"' for word in sorted(query))
    try:
        rows = conn.execute(_CANDIDATES, (match, exclude_id, _CANDIDATE_LIMIT)).fetchall()
    except sqlite3.OperationalError:
        # Covers a graph without `requirement_fts` and a query SQLite refuses.
        return []
    scored: list[tuple[float, str, str]] = []
    for row in rows:
        score = jaccard(query, _requirement_tokens(row[1], row[2]))
        if score > 0:
            scored.append((round(score, 4), row[0], row[1]))
    scored.sort(key=lambda hit: (-hit[0], hit[1]))
    return [{"id": id_, "title": title, "score": score} for score, id_, title in scored[:limit]]


def _candidate_pairs(
    sets: Sequence[tuple[str, frozenset[str]]], threshold: float
) -> Iterator[tuple[int, int]]:
    """The index pairs of `sets` that can score at `threshold` or more, `i < j`.

    A positive threshold needs a shared token, and a pair scores at most the size of the
    smaller set over the size of the larger.
    """
    if threshold <= 0:
        yield from combinations(range(len(sets)), 2)
        return
    holders: dict[str, list[int]] = {}
    for i, (_, words) in enumerate(sets):
        for word in words:
            holders.setdefault(word, []).append(i)
    for i, (_, words) in enumerate(sets):
        sharing = {j for word in words for j in holders[word] if j > i}
        for j in sharing:
            small, large = sorted((len(words), len(sets[j][1])))
            if small / large >= threshold:
                yield i, j


def requirement_pairs(
    conn: sqlite3.Connection, threshold: float = 0.4
) -> list[dict[str, object]]:
    """Every requirement pair at or above `threshold`, as `a`, `b` and `score`."""
    if not has_requirement_table(conn):
        return []
    rows = conn.execute(
        f"SELECT id, title, requirement FROM {REQUIREMENT_TABLE} ORDER BY id"
    ).fetchall()
    sets = [(row[0], _requirement_tokens(row[1], row[2])) for row in rows]
    pairs: list[tuple[float, str, str]] = []
    for i, j in _candidate_pairs(sets, threshold):
        score = jaccard(sets[i][1], sets[j][1])
        if score >= threshold:
            pairs.append((round(score, 4), sets[i][0], sets[j][0]))
    pairs.sort(key=lambda pair: (-pair[0], pair[1], pair[2]))
    return [{"a": a, "b": b, "score": score} for score, a, b in pairs]


def duplicate_implementations(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Nodes that implement one requirement and share no edge, as `req_id`, `a` and `b`."""
    if not has_requirement_table(conn):
        return []
    return [
        {"req_id": row[0], "a": row[1], "b": row[2]} for row in conn.execute(_DUPLICATES)
    ]
