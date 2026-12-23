"""The vendored pre-push staleness check.

Two properties matter most: it reports the right files, and it never blocks on
anything but a stale mapped file.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import push_gate, staleness, upgrade
from codebase_kg.models import Anchor, Meta, Node, Requirement
from codebase_kg.models import RequirementLink as ModelLink
from codebase_kg.writer import build

# The checker is vendorable and lives outside the mcp package.
HOOKS = Path(__file__).resolve().parent.parent.parent / "git-hooks"
sys.path.insert(0, str(HOOKS))

import kg_pre_push as g

ZEROS = "0" * 40


# --- advisory posture --------------------------------------------------------
# These run against real commits: the rule reads the graph each pushed commit carries.
def test_main_never_blocks_even_with_findings(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    # The whole point of the rewrite: findings are reported, the push proceeds.
    first = _commit_graph(repo, ORIGINAL)
    (repo / "src" / "ui" / "Brand.kt").write_text("class Brand {}\n", encoding="utf-8")
    tip = _commit_all("brand")

    assert _push(monkeypatch, tip, first) == 0
    assert "Brand.kt" in capsys.readouterr().err


def test_main_is_silent_when_nothing_drifted(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    tip = _commit_graph(repo, ORIGINAL)

    assert _push(monkeypatch, tip, tip) == 0
    assert capsys.readouterr().err == ""


def test_repo_without_a_graph_is_not_checked(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    (repo / "notes.txt").write_text("x\n", encoding="utf-8")
    tip = _commit_all("notes")

    assert _push(monkeypatch, tip, ZEROS) == 0
    assert capsys.readouterr().err == ""


def test_unreadable_graph_stays_quiet(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    (repo / "knowledge").mkdir()
    (repo / "knowledge" / "code_graph.db").write_text("junk", encoding="utf-8")
    (repo / "src" / "ui" / "Known.kt").write_text(ORIGINAL, encoding="utf-8")
    tip = _commit_all("junk graph")

    assert _push(monkeypatch, tip, ZEROS) == 0
    assert capsys.readouterr().err == ""


# --- analyze (pure) ----------------------------------------------------------
ANCHORED = {"ui/Known.kt", "domain/Ranker.kt"}
BASELINES = {"ui/Known.kt": "a" * 64, "domain/Ranker.kt": "b" * 64}


def test_new_unmapped_source_is_reported() -> None:
    f = g.analyze([("A", "src/ui/Brand.kt")], "src", None, ANCHORED)
    assert f.unmapped == ["src/ui/Brand.kt"] and f.deleted == [] and f.drifted == []


def test_new_source_that_is_already_anchored_is_not_reported() -> None:
    assert g.analyze([("A", "src/ui/Known.kt")], "src", None, ANCHORED).unmapped == []


def test_deleted_but_still_anchored_source_is_reported() -> None:
    assert g.analyze([("D", "src/ui/Known.kt")], "src", None, ANCHORED).deleted == [
        "src/ui/Known.kt"
    ]


def test_deleted_unanchored_source_is_not_reported() -> None:
    assert g.analyze([("D", "src/ui/Scratch.kt")], "src", None, ANCHORED).deleted == []


def test_paths_outside_root_are_ignored() -> None:
    assert g.analyze([("A", "docs/Notes.kt")], "src", None, ANCHORED).unmapped == []


def test_the_graph_itself_is_never_a_trigger() -> None:
    f = g.analyze([("A", "knowledge/code_graph.db")], "", "knowledge/code_graph.db", ANCHORED)
    assert f.unmapped == []


# --- status M: the two thirds of a change set the check used to drop ----------
# `analyze` keyed the unmapped bucket on `A` and had no drift bucket at all, so
# a change set of modifications produced silence. That is how a graph fell 48
# commits behind while the hook ran on every one of them.
def test_modifying_a_file_no_node_covers_is_reported() -> None:
    """Keying on `A` meant a file that predates the graph was invisible forever
    — it is never "added" again, so it was never mentioned again."""
    assert g.analyze([("M", "src/ui/Brand.kt")], "src", None, ANCHORED).unmapped == [
        "src/ui/Brand.kt"
    ]


def test_modifying_a_mapped_file_past_its_baseline_is_drift() -> None:
    f = g.analyze(
        [("M", "src/ui/Known.kt")], "src", None, ANCHORED,
        baselines=BASELINES, current={"src/ui/Known.kt": "c" * 64},
    )
    assert f.drifted == ["src/ui/Known.kt"] and f.unmapped == []


def test_a_mapped_file_matching_its_baseline_is_silent() -> None:
    """Touched by the change set, byte-identical to what was mapped — a
    whitespace-only commit or a revert. Nothing to say."""
    f = g.analyze(
        [("M", "src/ui/Known.kt")], "src", None, ANCHORED,
        baselines=BASELINES, current={"src/ui/Known.kt": "a" * 64},
    )
    assert f.drifted == []


def test_no_baseline_means_no_claim() -> None:
    """A graph built with no source tree in reach records no digests. That reads
    as "no baseline", never as "unchanged" — SCHEMA.md §6.3."""
    f = g.analyze(
        [("M", "src/ui/Known.kt")], "src", None, ANCHORED,
        baselines={}, current={"src/ui/Known.kt": "c" * 64},
    )
    assert f.drifted == []


def test_an_unreadable_current_digest_makes_no_claim() -> None:
    """`digests_for` drops what git could not resolve. A file it could not read
    must not be reported as drifted on the strength of the baseline alone."""
    f = g.analyze(
        [("M", "src/ui/Known.kt")], "src", None, ANCHORED, baselines=BASELINES, current={}
    )
    assert f.drifted == []


def test_drift_and_gaps_are_reported_together() -> None:
    f = g.analyze(
        [("M", "src/ui/Known.kt"), ("M", "src/ui/Brand.kt"), ("D", "src/domain/Ranker.kt")],
        "src", None, ANCHORED,
        baselines=BASELINES, current={"src/ui/Known.kt": "c" * 64},
    )
    assert f.drifted == ["src/ui/Known.kt"]
    assert f.unmapped == ["src/ui/Brand.kt"]
    assert f.deleted == ["src/domain/Ranker.kt"]


# --- drift_candidates: only hash what a comparison could use ------------------
def test_drift_candidates_are_the_mapped_in_scope_non_deletions() -> None:
    got = g.drift_candidates(
        [
            ("M", "src/ui/Known.kt"),      # mapped → worth hashing
            ("M", "src/ui/Brand.kt"),      # unmapped → the gap bucket, no digest needed
            ("D", "src/domain/Ranker.kt"),  # deleted → no blob to hash
            ("M", "docs/Notes.kt"),        # outside root
        ],
        "src", None, ANCHORED,
    )
    assert got == ["src/ui/Known.kt"]


@pytest.mark.parametrize(
    ("changed", "bucket"),
    [
        ([("A", "src/ui/Known.kt"), ("M", "src/ui/Known.kt")], "drifted"),
        ([("A", "src/ui/Brand.kt"), ("M", "src/ui/Brand.kt")], "unmapped"),
        ([("D", "src/ui/Known.kt"), ("D", "src/ui/Known.kt")], "deleted"),
    ],
)
def test_a_path_is_reported_once_however_many_statuses_it_has(
    changed: list[tuple[str, str]], bucket: str
) -> None:
    """A push spanning several commits reports one path under more than one
    status. Counting it twice makes the header wrong — a real push of one
    modified file announced "2 mapped file(s)" and listed it twice."""
    f = g.analyze(
        changed, "src", None, ANCHORED,
        baselines=BASELINES, current={"src/ui/Known.kt": "c" * 64},
    )
    assert getattr(f, bucket) == [changed[0][1]]


def test_drift_candidates_deduplicates() -> None:
    """A rename splits into D+A on the same path pair; a multi-ref push unions
    change sets. Hashing the same blob twice is pure waste."""
    got = g.drift_candidates(
        [("A", "src/ui/Known.kt"), ("M", "src/ui/Known.kt")], "src", None, ANCHORED
    )
    assert got == ["src/ui/Known.kt"]


# --- is_source ---------------------------------------------------------------
def test_is_source_under_root() -> None:
    assert g.is_source("app/src/main/java/com/x/Foo.kt", "app/src/main/java/com/x", None)


def test_is_source_excludes_the_graph() -> None:
    assert not g.is_source("knowledge/code_graph.db", "", "knowledge/code_graph.db")


def test_is_source_excludes_outside_root() -> None:
    assert not g.is_source("docs/readme.kt", "app/src", None)


def test_is_source_excludes_docs_and_build_dirs() -> None:
    assert not g.is_source("app/src/README.md", "app/src", None)
    assert not g.is_source("app/src/build/Generated.kt", "app/src", None)


# --- _rel_to_root ------------------------------------------------------------
def test_rel_to_root_strips_the_root_prefix() -> None:
    assert g._rel_to_root("app/src/main/Foo.kt", "app/src/main") == "Foo.kt"


def test_rel_to_root_is_identity_without_a_root() -> None:
    assert g._rel_to_root("src/Foo.kt", "") == "src/Foo.kt"


def test_rel_to_root_leaves_paths_outside_root_alone() -> None:
    assert g._rel_to_root("other/Foo.kt", "app/src") == "other/Foo.kt"


# --- changed_files (status parsing) ------------------------------------------
def test_changed_files_parses_status_letters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(g, "_git", lambda *a: "A\tsrc/New.kt\nM\tsrc/Old.kt\nD\tsrc/Gone.kt\n")
    assert g.changed_files("x...y") == [
        ("A", "src/New.kt"), ("M", "src/Old.kt"), ("D", "src/Gone.kt")
    ]


def test_changed_files_splits_a_rename(monkeypatch: pytest.MonkeyPatch) -> None:
    # A rename is both: the old path may still be anchored, the new one may not
    # be mapped yet.
    monkeypatch.setattr(g, "_git", lambda *a: "R100\tsrc/Old.kt\tsrc/New.kt\n")
    assert g.changed_files("x...y") == [("D", "src/Old.kt"), ("A", "src/New.kt")]


# --- stdin ref parsing -------------------------------------------------------
def test_parse_push_refs_parses_ref_lines() -> None:
    text = (
        "refs/heads/main aaa111 refs/heads/main bbb222\n"
        "\n"
        "garbage\n"
        f"refs/heads/gone {ZEROS} refs/heads/gone ccc333\n"
    )
    assert g.parse_push_refs(text) == [
        ("refs/heads/main", "aaa111", "refs/heads/main", "bbb222"),
        ("refs/heads/gone", ZEROS, "refs/heads/gone", "ccc333"),
    ]


def test_parse_push_refs_empty_stdin() -> None:
    assert g.parse_push_refs("") == []


# --- changed_files_for_push --------------------------------------------------
def test_push_to_existing_ref_diffs_remote_to_local(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_git(*args: str) -> str:
        calls.append(args)
        return "A\tsrc/A.kt\nM\tsrc/B.kt\n" if args[0] == "diff" else ""

    monkeypatch.setattr(g, "_git", fake_git)
    refs = [("refs/heads/x", "aaa111", "refs/heads/x", "bbb222")]
    # The pushed branch's own range — NOT the checked-out branch, NOT @{u}..HEAD.
    assert g.changed_files_for_push(refs) == [("A", "src/A.kt"), ("M", "src/B.kt")]
    assert ("diff", "--name-status", "bbb222...aaa111") in calls


def test_new_branch_push_diffs_from_remote_default_merge_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_git(*args: str) -> str:
        if args[0] == "merge-base" and args[1] == "origin/HEAD":
            return "base123\n"
        if args[0] == "diff" and args[-1] == "base123..aaa111":
            return "A\tsrc/New.kt\n"
        return ""

    monkeypatch.setattr(g, "_git", fake_git)
    refs = [("refs/heads/new", "aaa111", "refs/heads/new", ZEROS)]
    assert g.changed_files_for_push(refs) == [("A", "src/New.kt")]


def test_new_branch_without_remote_base_lists_unpushed_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_git(*args: str) -> str:
        if args[0] == "merge-base":
            return ""  # no origin/HEAD|main|master at all
        if args[0] == "rev-list":
            return "c1\nc2\n"
        if args[0] == "diff-tree":
            return {"c1": "A\tsrc/A.kt\n", "c2": "A\tsrc/A.kt\nA\tsrc/B.kt\n"}[args[-1]]
        return ""

    monkeypatch.setattr(g, "_git", fake_git)
    refs = [("refs/heads/new", "aaa111", "refs/heads/new", ZEROS)]
    assert g.changed_files_for_push(refs) == [("A", "src/A.kt"), ("A", "src/B.kt")]


def test_deleted_ref_push_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_git(*args: str) -> str:
        raise AssertionError("a ref deletion pushes no commits — no git calls expected")

    monkeypatch.setattr(g, "_git", fake_git)
    assert g.changed_files_for_push([("(delete)", ZEROS, "refs/heads/x", "bbb222")]) == []


# --- push_range fallback (manual invocation, no stdin) -----------------------
def test_push_range_prefers_upstream_three_dot(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_git(*args: str) -> str:
        return "origin/main\n" if args[0] == "rev-parse" and "--abbrev-ref" in args else ""

    monkeypatch.setattr(g, "_git", fake_git)
    assert g.push_range() == "@{u}...HEAD"


def test_push_range_none_when_no_base_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(g, "_git", lambda *a: "")
    assert g.push_range() is None


# --- graph reading -----------------------------------------------------------
def test_read_graph_returns_root_anchors_and_the_coverage_declaration(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    build(
        db,
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [Node(id="a", kind="K", anchors=[Anchor("ui/Known.kt", "Known")])],
    )
    assert g.read_graph(db) == ("src", {"ui/Known.kt"}, [], [], {}, {"ui/Known.kt": ["a"]})


def test_read_graph_returns_the_source_baselines(tmp_path: Path) -> None:
    """The digests are the whole point of the drift check, and nothing read them
    before — the table was written at build time and never opened again by
    either hook."""
    src = tmp_path / "src" / "ui"
    src.mkdir(parents=True)
    (src / "Known.kt").write_text("class Known", encoding="utf-8")
    db = tmp_path / "knowledge" / "code_graph.db"
    db.parent.mkdir()
    build(
        db,
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [Node(id="a", kind="K", anchors=[Anchor("ui/Known.kt", "Known")])],
        source_root=tmp_path / "src",
    )
    graph = g.read_graph(db)
    assert graph is not None
    baselines = graph.baselines
    assert set(baselines) == {"ui/Known.kt"}
    assert baselines["ui/Known.kt"] == hashlib.sha256(b"class Known").hexdigest()


def test_read_graph_of_a_non_database_is_none(tmp_path: Path) -> None:
    junk = tmp_path / "code_graph.db"
    junk.write_text("nope", encoding="utf-8")
    assert g.read_graph(junk) is None


def test_find_graph_rel_honors_legacy_kg_path(tmp_path: Path) -> None:
    (tmp_path / "custom").mkdir()
    db = tmp_path / "custom" / "g.db"
    build(db, Meta(codebase="x"), [Node(id="a", kind="K")])
    assert g.find_graph_rel(tmp_path, {"kg_path": "custom/g.db"}) == "custom/g.db"


def test_find_graph_rel_none_when_absent(tmp_path: Path) -> None:
    assert g.find_graph_rel(tmp_path, {}) is None


# --- requirement links: reading ----------------------------------------------
def test_read_requirement_links_returns_node_links_with_anchor_paths(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    build(
        db,
        Meta(codebase="x"),
        [
            Node(
                id="ranker",
                kind="K",
                anchors=[
                    Anchor("ui/Z.kt", "Z"),
                    Anchor("domain\\Ranker.kt", "Ranker"),
                    Anchor("domain/Ranker.kt", "rank"),
                ],
            ),
            Node(id="empty", kind="K"),
        ],
        requirements=[
            _requirement(
                "R-2",
                ModelLink("tested-by", node_id="empty"),
                ModelLink("implemented-by", target="other.db#peer"),
            ),
            _requirement(
                "R-1",
                ModelLink(
                    "implemented-by", node_id="ranker", fingerprint="a" * 64, cleared_reason="read"
                ),
                ModelLink("tested-by", node_id="empty"),
            ),
        ],
    )

    assert g.read_requirement_links(db) == [
        g.RequirementLink("R-1", "Title R-1", "Must R-1.", "Test R-1.", "empty", None, ()),
        g.RequirementLink(
            "R-1", "Title R-1", "Must R-1.", "Test R-1.", "ranker", "a" * 64,
            ("domain/Ranker.kt", "ui/Z.kt"),
        ),
        g.RequirementLink("R-2", "Title R-2", "Must R-2.", "Test R-2.", "empty", None, ()),
    ]


def test_read_requirement_links_keeps_both_kinds_of_link_to_one_node(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    build(
        db,
        Meta(codebase="x"),
        [Node(id="a", kind="K")],
        requirements=[
            _requirement(
                "R-1",
                ModelLink("tested-by", node_id="a", fingerprint="b" * 64, cleared_reason="read"),
                ModelLink("implemented-by", node_id="a"),
            )
        ],
    )

    assert [link.fingerprint for link in g.read_requirement_links(db)] == [None, "b" * 64]


def test_a_link_to_a_node_that_is_not_in_the_graph_has_no_anchors(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    build(
        db,
        Meta(codebase="x"),
        [Node(id="a", kind="K", anchors=[Anchor("A.kt")])],
        requirements=[_requirement("R-1", ModelLink("implemented-by", node_id="a"))],
    )
    _sql(db, "DELETE FROM node WHERE id = 'a'")

    (link,) = g.read_requirement_links(db)
    assert link.node_id == "a"
    assert link.anchors is None


@pytest.mark.parametrize("version", [3, 4])
def test_a_graph_without_requirement_tables_has_no_links(tmp_path: Path, version: int) -> None:
    db = tmp_path / "code_graph.db"
    build(db, Meta(codebase="x"), [Node(id="a", kind="K")], version=version)

    assert g.read_requirement_links(db) == []


@pytest.mark.parametrize("table", ["requirement", "requirement_link", "anchor", "node"])
def test_a_graph_missing_one_table_has_no_links(tmp_path: Path, table: str) -> None:
    db = tmp_path / "code_graph.db"
    build(
        db,
        Meta(codebase="x"),
        [Node(id="a", kind="K", anchors=[Anchor("A.kt")])],
        requirements=[_requirement("R-1", ModelLink("implemented-by", node_id="a"))],
    )
    _sql(db, f"DROP TABLE {table}")

    assert g.read_requirement_links(db) == []


def test_an_unreadable_graph_has_no_links(tmp_path: Path) -> None:
    junk = tmp_path / "code_graph.db"
    junk.write_text("not a database", encoding="utf-8")

    assert g.read_requirement_links(junk) == []
    assert g.read_requirement_links(tmp_path / "absent.db") == []
    assert g.read_requirement_links(tmp_path) == []
    assert not (tmp_path / "absent.db").exists()


def test_reading_links_does_not_change_the_graph(tmp_path: Path) -> None:
    db = tmp_path / "code_graph.db"
    build(
        db,
        Meta(codebase="x"),
        [Node(id="a", kind="K")],
        requirements=[_requirement("R-1", ModelLink("implemented-by", node_id="a"))],
    )
    before = db.read_bytes()

    g.read_requirement_links(db)

    assert db.read_bytes() == before


# --- requirement links: states -----------------------------------------------
DIGESTS = {"a.kt": "1" * 64, "b.kt": "2" * 64}
BOTH = ("a.kt", "b.kt")
CONFIRMED = staleness.fingerprint("Must.", "Test.", DIGESTS)


@pytest.mark.parametrize(
    ("link_fields", "digests", "state"),
    [
        ({"fingerprint": None}, DIGESTS, "unconfirmed"),
        ({"fingerprint": None}, {}, "unconfirmed"),
        ({}, DIGESTS, "confirmed"),
        ({}, DIGESTS | {"other.kt": "9" * 64}, "confirmed"),
        ({}, DIGESTS | {"a.kt": "3" * 64}, "suspect"),
        ({"requirement": "Must differ."}, DIGESTS, "suspect"),
        ({"acceptance": "Test differently."}, DIGESTS, "suspect"),
        ({"title": "Renamed"}, DIGESTS, "confirmed"),
        ({}, {"a.kt": "1" * 64}, "unverifiable"),
        ({"anchors": None}, DIGESTS, "unverifiable"),
        ({"anchors": None, "fingerprint": None}, DIGESTS, "unverifiable"),
        ({"anchors": ()}, {}, "suspect"),
        (
            {"anchors": (), "fingerprint": staleness.fingerprint("Must.", "Test.", {})},
            {},
            "confirmed",
        ),
    ],
)
def test_link_states_of_one_link(
    link_fields: dict[str, object], digests: dict[str, str], state: str
) -> None:
    link = _hook_link(**link_fields)

    assert g.link_states([link], digests) == [(link, state)]


def test_link_states_keeps_the_input_order() -> None:
    links = [_hook_link(requirement_id="R-9"), _hook_link(requirement_id="R-1", anchors=None)]

    assert g.link_states(iter(links), DIGESTS) == [
        (links[0], "confirmed"),
        (links[1], "unverifiable"),
    ]


def test_link_states_match_the_package_for_the_same_graph(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    for name in ("same.kt", "edited.kt", "gone.kt"):
        (src / name).write_text(f"class {name[:-3]}", encoding="utf-8")
    nodes = [
        Node(id="same", kind="K", anchors=[Anchor("same.kt")]),
        Node(id="edited", kind="K", anchors=[Anchor("edited.kt"), Anchor("same.kt")]),
        Node(id="gone", kind="K", anchors=[Anchor("gone.kt")]),
        Node(id="empty", kind="K"),
        Node(id="deleted", kind="K"),
    ]
    paths = ["same.kt", "edited.kt", "gone.kt"]
    before = staleness.digest_tree(paths, src)
    requirements = []
    for number, node in enumerate(nodes):
        text = f"R-{number}"
        stored = staleness.fingerprint(
            f"Must {text}.",
            f"Test {text}.",
            {a.path: before[a.path] for a in node.anchors},
        )
        requirements.append(
            _requirement(
                text,
                ModelLink(
                    "implemented-by", node_id=node.id, fingerprint=stored, cleared_reason="read"
                ),
                ModelLink("tested-by", node_id=node.id),
            )
        )
    db = tmp_path / "code_graph.db"
    build(db, Meta(codebase="x"), nodes, requirements=requirements)
    _sql(db, "DELETE FROM node WHERE id = 'deleted'")
    (src / "edited.kt").write_text("class Rewritten", encoding="utf-8")
    (src / "gone.kt").unlink()

    links = g.read_requirement_links(db)
    mine = {
        (link.requirement_id, link.node_id, link.fingerprint): state
        for link, state in g.link_states(links, staleness.digest_tree(g.link_paths(links), src))
    }
    package = staleness.local_link_states(upgrade.read_graph(db), src)
    theirs = {
        (requirement_id, link.node_id, link.fingerprint): state
        for requirement_id, rows in package.items()
        for link, state in rows
    }

    assert mine == theirs
    assert set(mine.values()) == {"confirmed", "suspect", "unconfirmed", "unverifiable"}


def test_suspect_count_counts_each_suspect_link() -> None:
    edited = DIGESTS | {"a.kt": "3" * 64}
    links = [
        _hook_link(),
        _hook_link(requirement_id="R-2"),
        _hook_link(fingerprint=None),
        _hook_link(anchors=None),
    ]

    assert g.suspect_count(links, edited) == 2
    assert g.suspect_count(links, DIGESTS) == 0
    assert g.suspect_count([], DIGESTS) == 0


def test_suspect_text_is_the_line_the_hooks_share() -> None:
    assert g.suspect_text(3) == "3 requirement links are suspect; kg_requirement shows them"
    assert g.suspect_text(1) == "1 requirement links are suspect; kg_requirement shows them"


def test_link_paths_are_sorted_and_distinct() -> None:
    links = [
        _hook_link(anchors=("b.kt", "c.kt")),
        _hook_link(anchors=("a.kt", "b.kt")),
        _hook_link(anchors=()),
        _hook_link(anchors=None),
    ]

    assert g.link_paths(links) == ["a.kt", "b.kt", "c.kt"]
    assert g.link_paths([]) == []


def test_link_paths_leave_out_links_without_a_fingerprint() -> None:
    links = [
        _hook_link(anchors=("a.kt",), fingerprint=None),
        _hook_link(anchors=("b.kt",)),
    ]

    assert g.link_paths(links) == ["b.kt"]


def test_requirements_by_path_lists_distinct_pairs_for_anchored_paths_only() -> None:
    links = [
        _hook_link(requirement_id="R-2", title="Second", anchors=("a.kt",)),
        _hook_link(requirement_id="R-1", title="First", anchors=BOTH),
        _hook_link(requirement_id="R-1", title="First", node_id="n2", anchors=("a.kt",)),
        _hook_link(requirement_id="R-3", title="Third", anchors=None),
    ]

    assert g.requirements_by_path(links, iter(["a.kt", "b.kt", "unlinked.kt"])) == {
        "a.kt": [("R-1", "First"), ("R-2", "Second")],
        "b.kt": [("R-1", "First")],
    }
    assert g.requirements_by_path(links, []) == {}


def test_requirements_on_changed_names_each_changed_file_and_skips_the_rest(
    tmp_path: Path,
) -> None:
    db = tmp_path / "code_graph.db"
    build(
        db,
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [
            Node(id="a", kind="K", anchors=[Anchor("a.kt", "A")]),
            Node(id="b", kind="K", anchors=[Anchor("b.kt", "B")]),
        ],
        requirements=[
            _requirement("R-2", ModelLink("implemented-by", node_id="a")),
            _requirement(
                "R-1", ModelLink("implemented-by", node_id="a"), ModelLink("tested-by", node_id="b")
            ),
        ],
    )
    changed = [("M", "src/b.kt"), ("A", "src/a.kt"), ("M", "src/other.kt"), ("M", "b.kt")]

    assert g.requirements_on_changed(db, "src", changed) == [
        ("src/a.kt", "R-1 (Title R-1), R-2 (Title R-2)"),
        ("src/b.kt", "R-1 (Title R-1)"),
    ]
    assert g.requirements_on_changed(db, "src", []) == []


def test_requirements_on_changed_masks_unprintable_characters_and_caps_the_title(
    tmp_path: Path,
) -> None:
    db = tmp_path / "code_graph.db"
    hostile = Requirement(
        id="R-1",
        title="Red \x1b[31m line\nbreak " + "x" * 200,
        requirement="Must hold.",
        origin="stated",
        links=[ModelLink("implemented-by", node_id="a")],
    )
    build(
        db,
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [Node(id="a", kind="K", anchors=[Anchor("a.kt", "A")])],
        requirements=[hostile],
    )

    [(rel, named)] = g.requirements_on_changed(db, "src", [("M", "src/a.kt")])

    assert rel == "src/a.kt"
    assert named.startswith("R-1 (Red ?[31m line?break xxx")
    assert named.endswith(")")
    assert len(named) == len("R-1 ()") + g.TITLE_CAP
    assert named.isprintable()


# --- pre-push end to end -----------------------------------------------------
SUSPECT_LINE = "[codebase-kg] 1 requirement links are suspect; kg_requirement shows them\n"
ORIGINAL = "class Known { fun a() {} }\n"
EDITED = "class Known { fun b() {} }\n"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.invalid")
    for name in ("SKIP_KG", "KG_STALE_ACK", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    (root / "src" / "ui").mkdir(parents=True)
    monkeypatch.chdir(root)
    _run_git("init", "-q", "-b", "main")
    return root


def test_a_passing_push_prints_the_suspect_count(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    tip = _commit_graph(repo, EDITED, confirmed_for=ORIGINAL)

    assert _push(monkeypatch, tip, first) == 0
    assert capsys.readouterr().err == SUSPECT_LINE


def test_a_blocked_push_stays_blocked_and_prints_the_suspect_count_last(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    tip = _commit_source(repo, EDITED)

    assert _push(monkeypatch, tip, first) == 1
    err = capsys.readouterr().err
    assert "PUSH BLOCKED" in err
    assert err.endswith(SUSPECT_LINE)


def test_an_acknowledged_push_passes_and_prints_the_suspect_count(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    tip = _commit_source(repo, EDITED)
    monkeypatch.setenv("KG_STALE_ACK", "1")

    assert _push(monkeypatch, tip, first) == 0
    assert capsys.readouterr().err.endswith(SUSPECT_LINE)


def test_changed_requirement_text_is_suspect_with_unchanged_code(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    _sql(repo / "knowledge" / "code_graph.db", "UPDATE requirement SET acceptance = 'Other.'")
    tip = _commit_all("text")

    assert _push(monkeypatch, tip, first) == 0
    assert capsys.readouterr().err == SUSPECT_LINE


def test_a_push_with_no_suspect_link_prints_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    tip = _commit_graph(repo, ORIGINAL)

    assert _push(monkeypatch, tip, tip) == 0
    assert capsys.readouterr().err == ""


def test_the_digests_come_from_the_pushed_tip(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    clean = _commit_graph(repo, ORIGINAL)
    (repo / "src" / "ui" / "Known.kt").write_text(EDITED, encoding="utf-8")

    assert _push(monkeypatch, clean, clean) == 0
    assert capsys.readouterr().err == ""

    edited = _commit_source(repo, EDITED)
    _run_git("checkout", "-q", "-b", "other", clean)

    assert _push(monkeypatch, edited, clean) == 1
    assert capsys.readouterr().err.endswith(SUSPECT_LINE)


@pytest.mark.parametrize("version", [3, 4])
@pytest.mark.parametrize(("source", "code"), [(ORIGINAL, 0), (EDITED, 1)])
def test_an_older_graph_prints_no_requirement_line(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    version: int,
    source: str,
    code: int,
) -> None:
    first = _commit_graph(repo, ORIGINAL, version=version)
    tip = _commit_source(repo, source) if source != ORIGINAL else first

    assert _push(monkeypatch, tip, first) == code
    err = capsys.readouterr().err
    assert "requirement" not in err


@pytest.mark.parametrize("version", [4, 5])
def test_requirement_links_add_no_git_read(
    repo: Path, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    first = _commit_graph(repo, ORIGINAL, version=version)
    tip = _commit_source(repo, EDITED)
    batches: list[list[str]] = []
    real = g.blob_digests

    def counting(specs: list[str]) -> dict[str, str]:
        batches.append(specs)
        return real(specs)

    monkeypatch.setattr(g, "blob_digests", counting)

    assert _push(monkeypatch, tip, first) == 1
    known = f"{tip}:src/ui/Known.kt"
    assert batches == [[known], [known]]


@pytest.mark.parametrize("failing", ["read_requirement_links", "suspect_count"])
@pytest.mark.parametrize(("source", "code"), [(ORIGINAL, 0), (EDITED, 1)])
def test_a_failing_requirement_check_leaves_the_exit_code_alone(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    failing: str,
    source: str,
    code: int,
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    tip = _commit_source(repo, source) if source != ORIGINAL else first

    def boom(*_args: object) -> None:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(g, failing, boom)

    assert _push(monkeypatch, tip, first) == code
    err = capsys.readouterr().err
    assert "[codebase-kg] requirement check did not run: kaboom\n" in err
    assert "staleness check did not run" not in err


def test_repo_digests_are_keyed_by_anchor_path(repo: Path) -> None:
    tip = _commit_graph(repo, ORIGINAL)
    graph = g.read_graph(repo / "knowledge" / "code_graph.db")
    assert graph is not None

    assert g.repo_digests(graph, "src", [tip]) == {
        "ui/Known.kt": g.content_sha(ORIGINAL.encode("utf-8"))
    }
    assert g.repo_staleness(graph, "src", [tip]) == ([], [], [])


# --- helpers -----------------------------------------------------------------
def _requirement(requirement_id: str, *links: ModelLink) -> Requirement:
    return Requirement(
        id=requirement_id,
        title=f"Title {requirement_id}",
        requirement=f"Must {requirement_id}.",
        acceptance=f"Test {requirement_id}.",
        origin="stated",
        links=list(links),
    )


def _hook_link(**fields: Any) -> g.RequirementLink:
    values: dict[str, Any] = {
        "requirement_id": "R-1",
        "title": "Title",
        "requirement": "Must.",
        "acceptance": "Test.",
        "node_id": "n",
        "fingerprint": CONFIRMED,
        "anchors": BOTH,
    }
    return g.RequirementLink(**(values | fields))


def _sql(db: Path, statement: str) -> None:
    conn = sqlite3.connect(db)
    try:
        with conn:
            conn.execute(statement)
    finally:
        conn.close()


def _run_git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, encoding="utf-8", check=True
    ).stdout.strip()


def _commit_all(message: str) -> str:
    _run_git("add", "-A")
    _run_git("commit", "-q", "-m", message)
    return _run_git("rev-parse", "HEAD")


def _commit_source(repo: Path, source: str) -> str:
    (repo / "src" / "ui" / "Known.kt").write_bytes(source.encode("utf-8"))
    return _commit_all("source")


def _commit_graph(
    repo: Path, source: str, *, confirmed_for: str | None = None, version: int = 5
) -> str:
    """Commit `source` with a graph baselined on it and one confirmed requirement link."""
    (repo / "src" / "ui" / "Known.kt").write_bytes(source.encode("utf-8"))
    digest = g.content_sha((confirmed_for or source).encode("utf-8"))
    link = ModelLink(
        "implemented-by",
        node_id="known",
        fingerprint=staleness.fingerprint("Must R-1.", "Test R-1.", {"ui/Known.kt": digest}),
        cleared_reason="read",
    )
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [Node(id="known", kind="K", anchors=[Anchor("ui/Known.kt", "Known")])],
        source_root=repo / "src",
        requirements=[_requirement("R-1", link)] if version >= 5 else [],
        version=version,
    )
    return _commit_all("graph")


def _push(monkeypatch: pytest.MonkeyPatch, local: str, remote: str) -> int:
    monkeypatch.setattr(
        g.sys, "stdin", _Stdin(f"refs/heads/main {local} refs/heads/main {remote}\n")
    )
    return g.main()


class _Stdin:
    def __init__(self, text: str) -> None:
        self._text = text

    def isatty(self) -> bool:
        return False

    def read(self) -> str:
        return self._text


def _repo_with_graph(tmp_path: Path) -> Path:
    db = tmp_path / "knowledge" / "code_graph.db"
    build(
        db,
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [Node(id="a", kind="K", anchors=[Anchor("Known.kt", "Known")])],
    )
    return tmp_path


def _fake_git(repo: Path, diff_output: str):
    def fake_git(*args: str) -> str:
        if args[0] == "rev-parse" and "--show-toplevel" in args:
            return str(repo) + "\n"
        if args[0] == "diff":
            return diff_output + "\n" if diff_output else ""
        return ""

    return fake_git


# --- known-bug regressions: one rule for both gates ---------------------------
PUSH_FORMS = [
    ("git push", [("refs/heads/main", "TIP", "refs/heads/main", "BASE")], True),
    ("git push origin main", [("refs/heads/main", "TIP", "refs/heads/main", "BASE")], True),
    ("git push origin +main:main", [("refs/heads/main", "TIP", "refs/heads/main", "BASE")], True),
    ("git push origin feature", [("refs/heads/feature", "TIP", "refs/heads/feature", ZEROS)], True),
    ("git push origin HEAD:refs/heads/release", [("refs/heads/main", "TIP", "refs/heads/release", ZEROS)], True),
    (
        "git push --all origin",
        [("refs/heads/feature", "TIP", "refs/heads/feature", ZEROS), ("refs/heads/main", "TIP", "refs/heads/main", "BASE")],
        True,
    ),
    ("git push origin :old", [("(delete)", ZEROS, "refs/heads/old", "TIP")], False),
]


@pytest.mark.parametrize(("command", "refs", "expected"), PUSH_FORMS)
def test_both_gates_give_one_answer_for_a_stale_push(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
    command: str, refs: list[tuple[str, str, str, str]], expected: bool,
) -> None:
    base = _commit_graph(repo, ORIGINAL)
    tip = _commit_source(repo, EDITED)
    _run_git("branch", "feature", tip)
    stdin = {"TIP": tip, "BASE": base}
    lines = "".join(f"{lr} {stdin.get(lo, lo)} {rr} {stdin.get(rs, rs)}\n" for lr, lo, rr, rs in refs)
    monkeypatch.setattr(g.sys, "stdin", _Stdin(lines))
    hook_blocks = g.main() == 1
    capsys.readouterr()

    gate_out = push_gate.call({"tool_name": "Bash", "command": command, "cwd": str(repo)})
    gate_denies = '"permissionDecision": "deny"' in gate_out["content"][0]["text"]

    assert hook_blocks is gate_denies is expected, command


@pytest.mark.parametrize("ack", ["\u00b2", "\u0661"])
def test_a_non_ascii_digit_ack_does_not_open_the_git_hook(
    repo: Path, monkeypatch: pytest.MonkeyPatch, ack: str
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    tip = _commit_source(repo, EDITED)
    monkeypatch.setenv("KG_STALE_ACK", ack)

    assert _push(monkeypatch, tip, first) == 1


@pytest.mark.parametrize(("branch", "code"), [("main", 1), ("feature", 0)])
def test_without_refs_the_checked_out_branch_decides(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, branch: str, code: int
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    _commit_source(repo, EDITED)
    _run_git("update-ref", "refs/remotes/origin/main", first)
    _run_git("checkout", "-q", "-B", branch)
    monkeypatch.setattr(g.sys, "argv", ["kg_pre_push.py", "origin", "https://example.invalid/r.git"])
    monkeypatch.setattr(g.sys, "stdin", _Stdin(""))

    assert g.main() == code
    assert ("Warning only" in capsys.readouterr().err) is (code == 0)


def test_a_refreshed_graph_that_is_not_committed_does_not_clear_the_push(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    first = _commit_graph(repo, ORIGINAL)
    tip = _commit_source(repo, EDITED)
    _sql(repo / "knowledge" / "code_graph.db", "UPDATE source SET sha = sha")
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [Node(id="known", kind="K", anchors=[Anchor("ui/Known.kt", "Known")])],
        source_root=repo / "src",
    )

    assert _push(monkeypatch, tip, first) == 1
    assert "PUSH BLOCKED" in capsys.readouterr().err
