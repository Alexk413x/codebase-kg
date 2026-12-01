"""Similar requirements and duplicate implementations (SCHEMA.md §14.5)."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from itertools import combinations
from pathlib import Path
from typing import Any, cast

import pytest
from codebase_kg import overlap
from codebase_kg.models import Anchor, Meta, Node, Requirement, RequirementLink
from codebase_kg.overlap import (
    STOP_WORDS,
    duplicate_implementations,
    jaccard,
    nearest,
    requirement_pairs,
    tokens,
)
from codebase_kg.writer import build

Builder = Any


def _requirement(
    req_id: str,
    title: str,
    text: str | None = None,
    *,
    links: list[RequirementLink] | None = None,
    **kwargs: Any,
) -> Requirement:
    return Requirement(
        id=req_id, title=title, requirement=text or title, origin="stated",
        links=links or [], **kwargs,
    )


def _node(node_id: str, *edges: str) -> Node:
    return Node(
        id=node_id, kind="Domain", description="A component.",
        anchors=[Anchor(f"src/{node_id}.kt", None)], edges=list(edges),
    )


def _implements(node_id: str) -> RequirementLink:
    return RequirementLink(kind="implemented-by", node_id=node_id)


@pytest.fixture
def graph(tmp_path: Path) -> Iterator[Builder]:
    opened: list[sqlite3.Connection] = []

    def make(
        requirements: list[Requirement] | None = None,
        nodes: list[Node] | None = None,
        version: int | None = None,
    ) -> sqlite3.Connection:
        path = tmp_path / f"graph{len(opened)}.db"
        build(
            path, Meta(codebase="x", root="", generated="2026-09-20"), nodes or [],
            requirements=requirements or [], version=version,
        )
        conn = sqlite3.connect(path)
        opened.append(conn)
        return conn

    yield make
    for conn in opened:
        conn.close()


RANKED = [
    _requirement("C", "upload queue retries"),
    _requirement("B", "upload queue retries items forever"),
    _requirement("A", "upload queue retries items forever"),
    _requirement("D", "feed sorts articles"),
]


def test_tokens_lowercase_and_split_on_punctuation_and_underscore() -> None:
    assert tokens("Upload_Queue: RETRIES, re-send (twice)!") == frozenset(
        {"upload", "queue", "retries", "re", "send", "twice"}
    )


def test_tokens_do_not_split_identifiers_on_case() -> None:
    assert tokens("QuartzUploadWorker") == frozenset({"quartzuploadworker"})


def test_tokens_drop_stop_words_in_any_case() -> None:
    assert tokens("The queue MUST retry each item") == frozenset({"queue", "retry", "item"})


def test_stop_words_cover_the_fixed_list() -> None:
    listed = [
        "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are",
        "be", "it", "that", "this", "with", "as", "by", "at", "from", "must",
        "should", "when", "every", "each", "not", "no",
    ]
    assert isinstance(STOP_WORDS, frozenset)
    assert set(listed) <= STOP_WORDS
    assert tokens(" ".join(listed)) == frozenset()


@pytest.mark.parametrize("text", ["", "   ", "!!! ___ --- \"*\"", "the and of"])
def test_tokens_of_text_without_words_is_empty(text: str) -> None:
    assert tokens(text) == frozenset()


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ({"a1", "b1"}, {"a1", "b1"}, 1.0),
        ({"a1", "b1"}, {"c1"}, 0.0),
        ({"a1", "b1", "c1"}, {"b1", "c1", "d1"}, 0.5),
        ({"a1"}, set(), 0.0),
        (set(), set(), 0.0),
    ],
)
def test_jaccard(a: set[str], b: set[str], expected: float) -> None:
    assert jaccard(frozenset(a), frozenset(b)) == expected


def test_nearest_ranks_by_score_then_id(graph: Builder) -> None:
    conn = graph(RANKED)
    found = nearest(conn, "upload queue", "retries items forever")
    assert found == [
        {"id": "A", "title": "upload queue retries items forever", "score": 1.0},
        {"id": "B", "title": "upload queue retries items forever", "score": 1.0},
        {"id": "C", "title": "upload queue retries", "score": 0.6},
    ]
    assert nearest(conn, "upload queue", "retries items forever") == found


def test_nearest_scores_title_with_requirement_text_and_rounds(graph: Builder) -> None:
    conn = graph([_requirement("A", "alpha", "beta gamma")])
    assert nearest(conn, "alpha", "") == [{"id": "A", "title": "alpha", "score": 0.3333}]


def test_nearest_sorts_on_the_rounded_score(
    graph: Builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = graph([_requirement("A", "shared low"), _requirement("B", "shared high")])
    monkeypatch.setattr(
        overlap, "jaccard", lambda a, b: 0.500002 if "high" in b else 0.500001
    )
    assert [r["id"] for r in nearest(conn, "shared", "")] == ["A", "B"]


def test_nearest_honours_limit(graph: Builder) -> None:
    conn = graph(RANKED)
    assert [r["id"] for r in nearest(conn, "upload queue retries items forever", "", limit=2)] == [
        "A",
        "B",
    ]


def test_nearest_defaults_to_five(graph: Builder) -> None:
    conn = graph([_requirement(f"R{i}", "upload queue") for i in range(7)])
    assert [r["id"] for r in nearest(conn, "upload", "queue")] == ["R0", "R1", "R2", "R3", "R4"]


@pytest.mark.parametrize("limit", [0, -1])
def test_nearest_with_a_non_positive_limit_is_empty(graph: Builder, limit: int) -> None:
    assert nearest(graph(RANKED), "upload queue", "", limit=limit) == []


def test_nearest_leaves_out_the_excluded_id(graph: Builder) -> None:
    conn = graph(RANKED)
    found = nearest(conn, "upload queue retries items forever", "", exclude_id="A")
    assert [r["id"] for r in found] == ["B", "C"]


def test_nearest_bounds_the_candidates(graph: Builder, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = graph(RANKED)
    monkeypatch.setattr(overlap, "_CANDIDATE_LIMIT", 1)
    assert len(nearest(conn, "upload queue retries items forever", "")) == 1


def test_the_excluded_id_does_not_use_a_candidate_slot(
    graph: Builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = graph([_requirement("A", "upload queue"), _requirement("B", "upload queue")])
    monkeypatch.setattr(overlap, "_CANDIDATE_LIMIT", 1)
    assert [r["id"] for r in nearest(conn, "upload", "queue", exclude_id="A")] == ["B"]


def test_nearest_drops_a_candidate_that_matches_only_outside_the_scored_text(
    graph: Builder,
) -> None:
    conn = graph([_requirement("A", "feed order", acceptance="zebra test passes")])
    assert nearest(conn, "zebra", "") == []


@pytest.mark.parametrize("version", [3, 4])
def test_nearest_on_an_older_graph_is_empty(graph: Builder, version: int) -> None:
    assert nearest(graph(version=version), "upload", "queue") == []


def test_nearest_without_the_search_index_is_empty(graph: Builder) -> None:
    conn = graph(RANKED)
    conn.execute("DROP TABLE requirement_fts")
    assert nearest(conn, "upload", "queue") == []


@pytest.mark.parametrize(
    ("title", "text"),
    [("", ""), ("!!!", "*** ( ) - : \""), ("The", "of and not"), ("___", "...")],
)
def test_nearest_without_query_tokens_is_empty(graph: Builder, title: str, text: str) -> None:
    assert nearest(graph(RANKED), title, text) == []


@pytest.mark.parametrize(
    "text",
    [
        '"upload',
        'upload" OR "',
        "upload*",
        "(upload",
        "upload)",
        "NEAR(upload queue, 2)",
        "upload AND NOT queue",
        "-upload",
        "text:upload",
        "req_id : upload",
        "^upload + queue",
        "{upload} \x00 queue",
        "İstanbul upload",
    ],
)
def test_nearest_accepts_search_syntax_in_the_input(graph: Builder, text: str) -> None:
    found = nearest(graph(RANKED), text, text)
    assert "C" in [r["id"] for r in found]


def test_nearest_answers_a_very_long_input(graph: Builder) -> None:
    conn = graph(RANKED)
    filler = " ".join(f"filler{i}" for i in range(5000))
    found = nearest(conn, "upload queue retries", filler)
    assert sorted(str(r["id"]) for r in found) == ["A", "B", "C"]
    assert all(cast(float, r["score"]) > 0 for r in found)


def _failing(conn: sqlite3.Connection, needle: str, error: Exception) -> sqlite3.Connection:
    return cast(sqlite3.Connection, _FailingConnection(conn, needle, error))


class _FailingConnection:
    """Passes statements through, except the ones containing `needle`."""

    def __init__(self, conn: sqlite3.Connection, needle: str, error: Exception) -> None:
        self._conn = conn
        self._needle = needle
        self._error = error

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if self._needle in sql:
            raise self._error
        return self._conn.execute(sql, *args)


def test_nearest_is_empty_when_the_match_query_fails(graph: Builder) -> None:
    conn = _failing(graph(RANKED), "MATCH", sqlite3.OperationalError("too large"))
    assert nearest(conn, "upload", "queue") == []


@pytest.mark.parametrize(
    ("needle", "error"),
    [
        ("sqlite_master", sqlite3.OperationalError("locked")),
        ("MATCH", sqlite3.DatabaseError("malformed")),
        ("MATCH", RuntimeError("unexpected")),
    ],
)
def test_nearest_raises_other_errors(graph: Builder, needle: str, error: Exception) -> None:
    conn = _failing(graph(RANKED), needle, error)
    with pytest.raises(type(error)):
        nearest(conn, "upload", "queue")


@pytest.mark.parametrize("function", [requirement_pairs, duplicate_implementations])
def test_the_listings_raise_database_errors(graph: Builder, function: Any) -> None:
    conn = _FailingConnection(graph(RANKED), "requirement", sqlite3.OperationalError("locked"))
    with pytest.raises(sqlite3.OperationalError):
        function(conn)


def test_requirement_pairs_are_ordered_by_score_then_ids(graph: Builder) -> None:
    assert requirement_pairs(graph(RANKED)) == [
        {"a": "A", "b": "B", "score": 1.0},
        {"a": "A", "b": "C", "score": 0.6},
        {"a": "B", "b": "C", "score": 0.6},
    ]


def test_requirement_pairs_include_the_threshold_and_nothing_below(graph: Builder) -> None:
    conn = graph(
        [
            _requirement("A", "one two three", "one two three"),
            _requirement("B", "one two four five"),
        ]
    )
    assert requirement_pairs(conn) == [{"a": "A", "b": "B", "score": 0.4}]
    assert requirement_pairs(conn, threshold=0.4) == [{"a": "A", "b": "B", "score": 0.4}]
    assert requirement_pairs(conn, threshold=0.4001) == []


def test_requirement_pairs_compare_the_unrounded_score(graph: Builder) -> None:
    conn = graph([_requirement("A", "alpha"), _requirement("B", "alpha beta gamma")])
    assert requirement_pairs(conn, threshold=0.3333) == [{"a": "A", "b": "B", "score": 0.3333}]
    assert requirement_pairs(conn, threshold=0.33334) == []


def test_requirement_pairs_agree_with_every_pair_scored(graph: Builder) -> None:
    rng = random.Random(7)
    vocabulary = [f"word{n}" for n in range(14)]
    requirements = [
        _requirement(
            f"R{n:02}",
            " ".join(rng.sample(vocabulary, rng.randint(1, 8))),
            " ".join(rng.sample(vocabulary, rng.randint(0, 6))) or None,
        )
        for n in range(40)
    ]
    conn = graph(requirements)
    sets = [
        (r.id, tokens(f"{r.title} {r.requirement}")) for r in sorted(requirements, key=lambda r: r.id)
    ]
    for threshold in (0.0, 0.1, 0.25, 0.4, 0.6, 0.9, 1.0):
        scored = [
            (round(jaccard(left, right), 4), a, b)
            for (a, left), (b, right) in combinations(sets, 2)
            if jaccard(left, right) >= threshold
        ]
        scored.sort(key=lambda pair: (-pair[0], pair[1], pair[2]))
        expected = [{"a": a, "b": b, "score": score} for score, a, b in scored]
        assert requirement_pairs(conn, threshold) == expected, threshold


def test_requirement_pairs_sort_on_the_rounded_score(
    graph: Builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = graph(
        [_requirement("A", "low"), _requirement("B", "low"), _requirement("C", "low high")]
    )
    monkeypatch.setattr(
        overlap, "jaccard", lambda a, b: 0.500002 if "high" in a | b else 0.500001
    )
    assert [(p["a"], p["b"]) for p in requirement_pairs(conn)] == [
        ("A", "B"),
        ("A", "C"),
        ("B", "C"),
    ]


def test_requirement_pairs_tokenize_each_requirement_once(
    graph: Builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = graph(RANKED)
    seen: list[str] = []

    def counting(text: str) -> frozenset[str]:
        seen.append(text)
        return tokens(text)

    monkeypatch.setattr(overlap, "tokens", counting)
    requirement_pairs(conn)
    assert len(seen) == len(RANKED)


def test_requirement_pairs_of_one_requirement_is_empty(graph: Builder) -> None:
    assert requirement_pairs(graph(RANKED[:1]), threshold=0.0) == []


@pytest.mark.parametrize("version", [3, 4])
def test_requirement_pairs_on_an_older_graph_is_empty(graph: Builder, version: int) -> None:
    assert requirement_pairs(graph(version=version), threshold=0.0) == []


def test_duplicates_are_implementing_nodes_with_no_edge(graph: Builder) -> None:
    conn = graph(
        [_requirement("A", "rule", links=[_implements("two"), _implements("one")])],
        [_node("one"), _node("two")],
    )
    assert duplicate_implementations(conn) == [{"req_id": "A", "a": "one", "b": "two"}]


@pytest.mark.parametrize(
    "nodes",
    [[_node("one", "two"), _node("two")], [_node("one"), _node("two", "one")]],
    ids=["forward", "backward"],
)
def test_an_edge_in_either_direction_is_not_a_duplicate(
    graph: Builder, nodes: list[Node]
) -> None:
    conn = graph(
        [_requirement("A", "rule", links=[_implements("one"), _implements("two")])], nodes
    )
    assert duplicate_implementations(conn) == []


def test_tested_by_and_target_links_are_not_duplicates(graph: Builder) -> None:
    links = [
        _implements("one"),
        RequirementLink(kind="tested-by", node_id="two"),
        RequirementLink(kind="tested-by", node_id="three"),
        RequirementLink(kind="implemented-by", target="screens.db#two"),
        RequirementLink(kind="implemented-by", target="screens.db#three"),
    ]
    conn = graph(
        [_requirement("A", "rule", links=links)],
        [_node("one"), _node("two"), _node("three")],
    )
    assert duplicate_implementations(conn) == []


def test_nodes_of_different_requirements_are_not_duplicates(graph: Builder) -> None:
    conn = graph(
        [
            _requirement("A", "rule", links=[_implements("one")]),
            _requirement("B", "other", links=[_implements("two")]),
        ],
        [_node("one"), _node("two")],
    )
    assert duplicate_implementations(conn) == []


def test_duplicates_are_ordered_by_requirement_then_nodes(graph: Builder) -> None:
    every = [_implements("c"), _implements("a"), _implements("b")]
    conn = graph(
        [
            _requirement("B", "second", links=every),
            _requirement("A", "first", links=[_implements("c"), _implements("b")]),
        ],
        [_node("a"), _node("b"), _node("c")],
    )
    assert [(d["req_id"], d["a"], d["b"]) for d in duplicate_implementations(conn)] == [
        ("A", "b", "c"),
        ("B", "a", "b"),
        ("B", "a", "c"),
        ("B", "b", "c"),
    ]


@pytest.mark.parametrize("version", [3, 4])
def test_duplicates_on_an_older_graph_are_empty(graph: Builder, version: int) -> None:
    assert duplicate_implementations(graph(nodes=[_node("one")], version=version)) == []


@pytest.mark.parametrize("row_factory", [None, sqlite3.Row])
def test_every_check_reads_a_read_only_graph_with_any_row_factory(
    graph: Builder, row_factory: Any
) -> None:
    conn = graph(
        [
            _requirement("A", "upload queue", links=[_implements("one"), _implements("two")]),
            _requirement("B", "upload queue"),
        ],
        [_node("one"), _node("two")],
    )
    conn.row_factory = row_factory
    conn.execute("PRAGMA query_only = ON")
    assert [r["id"] for r in nearest(conn, "upload", "queue")] == ["A", "B"]
    assert requirement_pairs(conn) == [{"a": "A", "b": "B", "score": 1.0}]
    assert duplicate_implementations(conn) == [{"req_id": "A", "a": "one", "b": "two"}]
    assert conn.total_changes == 0
