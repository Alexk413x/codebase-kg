"""Requirement links into peer graphs (SCHEMA.md §12, §14.3, §14.6)."""

from __future__ import annotations

import ast
import os
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from codebase_kg import links, requirement_peers, staleness, tools
from codebase_kg.links import ExternalLink, Resolution
from codebase_kg.models import Anchor, Meta, Node, Requirement, RequirementLink
from codebase_kg.requirement_peers import PeerRequirementLink
from codebase_kg.store import CodeGraph
from codebase_kg.writer import build

PEER_TARGET = "../../there/knowledge/code_graph.db#adder"
PEER_ENTRY = "../../there/knowledge/code_graph.db"
HERE_TARGET = "../../here/knowledge/code_graph.db#screen_total"
STORED = [None, "a" * 64]
STORED_STATES = [(None, "unconfirmed"), ("a" * 64, "unverifiable")]


def _meta(root: str = "", peers: str | None = None) -> Meta:
    extra = {} if peers is None else {"peers": peers}
    return Meta(codebase="calc", root=root, generated="2026-01-01", extra=extra)


def _node(node_id: str, *paths: str) -> Node:
    return Node(
        id=node_id,
        kind="module",
        description="Adds the inputs of a sum.",
        anchors=[Anchor(path=p) for p in paths],
    )


def _requirement(req_id: str = "RULE-1", *rows: RequirementLink) -> Requirement:
    return Requirement(
        id=req_id,
        title="Totals stay exact",
        requirement="The total equals the sum of the inputs.",
        acceptance="The total test passes.",
        origin="stated",
        links=list(rows),
    )


def _implements(target: str, fingerprint: str | None = None) -> RequirementLink:
    return RequirementLink(
        kind="implemented-by",
        target=target,
        fingerprint=fingerprint,
        cleared_reason="read the code" if fingerprint else "",
    )


def _graph_path(base: Path, repo: str) -> Path:
    return base / repo / "knowledge" / "code_graph.db"


def _repo(
    base: Path,
    name: str,
    nodes: list[Node],
    *,
    root: str = "",
    requirements: Sequence[Requirement] = (),
    peers: str | None = None,
    version: int | None = None,
) -> Path:
    source_root = base / name / root
    for node in nodes:
        for anchor in node.anchors:
            source = source_root / anchor.path
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(f"# {anchor.path}\n", encoding="utf-8")
    path = _graph_path(base, name)
    build(
        path,
        _meta(root, peers),
        nodes,
        source_root=source_root,
        requirements=requirements,
        version=version,
    )
    return path


def _sql(path: Path, script: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    try:
        con.executescript(script)
        con.commit()
    finally:
        con.close()


@pytest.fixture
def here(tmp_path: Path) -> Path:
    return _repo(tmp_path, "here", [_node("screen_total", "total.py")])


@pytest.fixture
def there(tmp_path: Path) -> Path:
    return _repo(tmp_path, "there", [_node("adder", "add.py", "sum.py"), _node("other", "other.py")])


def _local_fingerprint(requirement: Requirement, path: Path, node_id: str) -> str | None:
    graph = CodeGraph(path)
    try:
        node = graph.node(node_id)
        assert node is not None
        base = tools._resolve_source_base(graph, None)
        assert base is not None
        return staleness.current_link_fingerprint(requirement, node, base)
    finally:
        graph.close()


def _state(requirement: Requirement, graph: Path, target: str, stored: str | None = None) -> str:
    return requirement_peers.target_link_state(_implements(target, stored), requirement, graph)


def _confirm(requirement: Requirement, graph: Path, target: str = PEER_TARGET) -> str:
    outcome, current = requirement_peers.target_fingerprint(requirement, target, graph)
    assert outcome is Resolution.OK
    assert current is not None
    return current


# --- target_fingerprint and target_link_state --------------------------------


def test_a_target_link_with_the_current_fingerprint_is_confirmed(here: Path, there: Path) -> None:
    requirement = _requirement()
    stored = _confirm(requirement, here)
    assert _state(requirement, here, PEER_TARGET, stored) == "confirmed"


def test_a_target_link_with_no_fingerprint_is_unconfirmed(here: Path, there: Path) -> None:
    assert _state(_requirement(), here, PEER_TARGET) == "unconfirmed"


def test_editing_a_peer_source_file_makes_the_link_suspect(
    here: Path, there: Path, tmp_path: Path
) -> None:
    requirement = _requirement()
    stored = _confirm(requirement, here)
    (tmp_path / "there" / "sum.py").write_text("changed = True\n", encoding="utf-8")
    assert _state(requirement, here, PEER_TARGET, stored) == "suspect"


def test_editing_the_requirement_text_makes_the_link_suspect(here: Path, there: Path) -> None:
    requirement = _requirement()
    stored = _confirm(requirement, here)
    edited = replace(requirement, requirement="The total is rounded to two places.")
    assert _state(edited, here, PEER_TARGET, stored) == "suspect"


def test_editing_a_file_of_another_peer_node_keeps_the_link_confirmed(
    here: Path, there: Path, tmp_path: Path
) -> None:
    requirement = _requirement()
    stored = _confirm(requirement, here)
    (tmp_path / "there" / "other.py").write_text("changed = True\n", encoding="utf-8")
    assert _state(requirement, here, PEER_TARGET, stored) == "confirmed"


@pytest.mark.parametrize("root", ["", "app/src"])
def test_the_target_fingerprint_equals_the_local_one(
    here: Path, tmp_path: Path, root: str
) -> None:
    peer = _repo(tmp_path, "there", [_node("adder", "add.py", "sum.py")], root=root)
    requirement = _requirement()
    expected = _local_fingerprint(requirement, peer, "adder")
    assert expected is not None
    assert requirement_peers.target_fingerprint(requirement, PEER_TARGET, here) == (
        Resolution.OK,
        expected,
    )
    assert _state(requirement, here, PEER_TARGET, expected) == "confirmed"


def test_a_peer_node_without_anchors_has_the_local_text_fingerprint(
    here: Path, tmp_path: Path
) -> None:
    peer = _repo(tmp_path, "there", [_node("adder"), _node("other", "other.py")])
    requirement = _requirement()
    expected = _local_fingerprint(requirement, peer, "adder")
    assert expected is not None
    assert requirement_peers.target_fingerprint(requirement, PEER_TARGET, here) == (
        Resolution.OK,
        expected,
    )


def test_a_missing_file_of_another_node_leaves_the_fingerprint_alone(
    here: Path, there: Path, tmp_path: Path
) -> None:
    requirement = _requirement()
    stored = _confirm(requirement, here)
    (tmp_path / "there" / "other.py").unlink()
    assert _state(requirement, here, PEER_TARGET, stored) == "confirmed"


def test_the_peer_resolves_from_the_directory_of_the_graph_holding_the_requirement(
    here: Path, there: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    requirement = _requirement()
    expected = _confirm(requirement, here)
    monkeypatch.chdir(tmp_path / "here")
    relative = "knowledge/code_graph.db"
    assert requirement_peers.target_fingerprint(requirement, PEER_TARGET, relative) == (
        Resolution.OK,
        expected,
    )


@pytest.mark.parametrize(
    "target",
    [
        PEER_TARGET,
        "..\\..\\there\\knowledge\\code_graph.db#adder",
    ],
)
def test_a_backslash_target_follows_the_same_peer(here: Path, there: Path, target: str) -> None:
    outcome, current = requirement_peers.target_fingerprint(_requirement(), target, here)
    assert outcome is Resolution.OK
    assert current == _local_fingerprint(_requirement(), there, "adder")


def test_a_target_naming_an_absent_node_is_broken(here: Path, there: Path) -> None:
    target = f"{PEER_ENTRY}#missing"
    assert requirement_peers.target_fingerprint(_requirement(), target, here) == (
        Resolution.DANGLING,
        None,
    )
    assert _state(_requirement(), here, target, "a" * 64) == "broken"


@pytest.mark.parametrize(
    "target",
    [
        "code_graph.db#",
        "/abs/knowledge/code_graph.db#adder",
        "C:/repo/knowledge/code_graph.db#adder",
        "\\\\server\\share\\code_graph.db#adder",
    ],
)
def test_a_malformed_or_absolute_target_is_broken(here: Path, target: str) -> None:
    assert requirement_peers.target_fingerprint(_requirement(), target, here) == (
        Resolution.MALFORMED,
        None,
    )
    assert _state(_requirement(), here, target) == "broken"


@pytest.mark.parametrize("stored", STORED)
def test_an_absent_peer_is_unverifiable(here: Path, stored: str | None) -> None:
    assert requirement_peers.target_fingerprint(_requirement(), PEER_TARGET, here) == (
        Resolution.PEER_ABSENT,
        None,
    )
    assert _state(_requirement(), here, PEER_TARGET, stored) == "unverifiable"


@pytest.mark.parametrize("stored", STORED)
def test_a_peer_that_is_not_a_database_is_unverifiable(
    here: Path, tmp_path: Path, stored: str | None
) -> None:
    peer = _graph_path(tmp_path, "there")
    peer.parent.mkdir(parents=True)
    peer.write_bytes(b"not a database, " * 100)
    assert requirement_peers.target_fingerprint(_requirement(), PEER_TARGET, here) == (
        Resolution.PEER_UNREADABLE,
        None,
    )
    assert _state(_requirement(), here, PEER_TARGET, stored) == "unverifiable"


@pytest.mark.parametrize("stored", STORED)
def test_an_empty_database_peer_is_unreadable(
    here: Path, tmp_path: Path, stored: str | None
) -> None:
    _sql(_graph_path(tmp_path, "there"), "CREATE TABLE unrelated (x);")
    assert requirement_peers.target_fingerprint(_requirement(), PEER_TARGET, here) == (
        Resolution.PEER_UNREADABLE,
        None,
    )
    assert _state(_requirement(), here, PEER_TARGET, stored) == "unverifiable"


@pytest.mark.parametrize("stored", STORED)
def test_a_peer_path_the_filesystem_rejects_is_unverifiable(
    here: Path, stored: str | None
) -> None:
    target = f"{'x' * 5000}.db#adder"
    assert _state(_requirement(), here, target, stored) == "unverifiable"


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("unable to open"), PermissionError("denied")]
)
def test_a_peer_that_cannot_be_opened_is_unreadable_and_warns(
    here: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    peer = _peer_with_requirements(tmp_path, "there")

    def refuse(path: Path) -> sqlite3.Connection:
        raise error

    monkeypatch.setattr(requirement_peers, "_open_read_only", refuse)

    target = f"{PEER_ENTRY}#screen_total"
    assert requirement_peers.target_fingerprint(_requirement(), target, here) == (
        Resolution.PEER_UNREADABLE,
        None,
    )
    rows, warnings = _requirements_for(here)
    assert rows == []
    [warning] = warnings
    assert str(peer.resolve()) in warning
    assert str(error) in warning


def test_a_missing_peer_source_file_is_unverifiable_once_confirmed(
    here: Path, there: Path, tmp_path: Path
) -> None:
    requirement = _requirement()
    stored = _confirm(requirement, here)
    (tmp_path / "there" / "sum.py").unlink()
    assert requirement_peers.target_fingerprint(requirement, PEER_TARGET, here) == (
        Resolution.OK,
        None,
    )
    assert _state(requirement, here, PEER_TARGET, stored) == "unverifiable"


def test_a_missing_peer_source_file_leaves_a_new_link_unconfirmed(
    here: Path, there: Path, tmp_path: Path
) -> None:
    (tmp_path / "there" / "sum.py").unlink()
    assert requirement_peers.target_fingerprint(_requirement(), PEER_TARGET, here) == (
        Resolution.OK,
        None,
    )
    assert _state(_requirement(), here, PEER_TARGET) == "unconfirmed"


@pytest.mark.parametrize(("stored", "state"), STORED_STATES)
def test_a_peer_with_no_source_tree_has_no_fingerprint(
    here: Path, there: Path, tmp_path: Path, stored: str | None, state: str
) -> None:
    for name in ("add.py", "sum.py", "other.py"):
        (tmp_path / "there" / name).unlink()
    assert requirement_peers.target_fingerprint(_requirement(), PEER_TARGET, here) == (
        Resolution.OK,
        None,
    )
    assert _state(_requirement(), here, PEER_TARGET, stored) == state


def _entity(table: str) -> str:
    return (
        f"CREATE TABLE {table} (id TEXT PRIMARY KEY); INSERT INTO {table} VALUES ('adder');"
        "CREATE TABLE meta (key TEXT, value TEXT);"
    )


def _anchor_rows(path: str) -> str:
    return (
        "CREATE TABLE anchor (node_id TEXT, ord INTEGER, path TEXT, symbol TEXT);"
        f"INSERT INTO anchor VALUES ('adder', 0, {path}, NULL);"
    )


@pytest.mark.parametrize(
    "script",
    [
        _entity("screen"),
        _entity("screen") + _anchor_rows("'add.py'"),
        _entity("node"),
        _entity("node") + "CREATE TABLE anchor (node_id TEXT, path TEXT);",
        _entity("node") + _anchor_rows("x'00ff'"),
    ],
    ids=["screen", "screen-with-anchor", "no-anchor-table", "odd-anchor-table", "blob-path"],
)
@pytest.mark.parametrize(("stored", "state"), STORED_STATES)
def test_a_peer_that_cannot_be_fingerprinted_follows_the_stored_fingerprint(
    here: Path, tmp_path: Path, script: str, stored: str | None, state: str
) -> None:
    _sql(_graph_path(tmp_path, "there"), script)
    (tmp_path / "there" / "add.py").write_text("total = 0\n", encoding="utf-8")
    assert requirement_peers.target_fingerprint(_requirement(), PEER_TARGET, here) == (
        Resolution.OK,
        None,
    )
    assert _state(_requirement(), here, PEER_TARGET, stored) == state


@pytest.mark.parametrize(
    ("target", "outcome"),
    [
        (PEER_TARGET, Resolution.OK),
        (f"{PEER_ENTRY}#missing", Resolution.DANGLING),
        ("gone.db#adder", Resolution.PEER_ABSENT),
        ("garbage.db#adder", Resolution.PEER_UNREADABLE),
        ("unrelated.db#adder", Resolution.PEER_UNREADABLE),
        ("code_graph.db#", Resolution.MALFORMED),
        ("/abs/code_graph.db#adder", Resolution.MALFORMED),
        ("legacy.db#adder", Resolution.OK),
        ("legacy.db#missing", Resolution.DANGLING),
        ("quoted.db#adder", Resolution.OK),
        ("undeclared.db#adder", Resolution.PEER_UNREADABLE),
    ],
)
def test_target_fingerprint_reports_the_same_outcome_as_resolve(
    here: Path, there: Path, target: str, outcome: Resolution
) -> None:
    knowledge = here.parent
    (knowledge / "garbage.db").write_bytes(b"not a database, " * 100)
    _sql(knowledge / "unrelated.db", "CREATE TABLE unrelated (x);")
    _sql(knowledge / "legacy.db", _entity("screen"))
    _sql(
        knowledge / "quoted.db",
        _entity('"odd ""name"""')
        + "INSERT INTO meta VALUES ('node_table', 'odd \"name\"');",
    )
    _sql(
        knowledge / "undeclared.db",
        _entity("node") + "INSERT INTO meta VALUES ('node_table', 'absent');",
    )

    resolved = links.resolve(knowledge, target)
    fingerprinted, _ = requirement_peers.target_fingerprint(_requirement(), target, here)

    assert fingerprinted is resolved
    assert resolved is outcome


# --- peer_paths --------------------------------------------------------------


def _resolved(tmp_path: Path, *repos: str) -> list[Path]:
    return [_graph_path(tmp_path, repo).resolve() for repo in repos]


def test_meta_peers_wins_over_external_link_targets(here: Path, tmp_path: Path) -> None:
    meta = _meta(peers=PEER_ENTRY)
    external = [ExternalLink("../../elsewhere/knowledge/code_graph.db#x")]
    assert requirement_peers.peer_paths(meta, here, external) == _resolved(tmp_path, "there")


@pytest.mark.parametrize("value", ["", "  \n\n"])
def test_an_empty_meta_peers_means_no_peers(here: Path, value: str) -> None:
    external = [ExternalLink(PEER_TARGET)]
    assert requirement_peers.peer_paths(_meta(peers=value), here, external) == []


def test_without_meta_peers_the_external_link_targets_name_the_peers(
    here: Path, tmp_path: Path
) -> None:
    external = [
        ExternalLink(PEER_TARGET),
        ExternalLink("screens.db#home"),
        ExternalLink(f"{PEER_ENTRY}#other"),
    ]
    expected = sorted(
        [*_resolved(tmp_path, "there"), (here.parent / "screens.db").resolve()]
    )
    assert requirement_peers.peer_paths(_meta(), here, iter(external)) == expected


def test_peer_paths_normalizes_separators_and_the_knowledge_prefix(here: Path) -> None:
    meta = _meta(peers="knowledge/screens.db\r\n..\\..\\there\\knowledge\\code_graph.db\n")
    expected = sorted(
        [
            (here.parent / "screens.db").resolve(),
            (here.parent / PEER_ENTRY).resolve(),
        ]
    )
    assert requirement_peers.peer_paths(meta, here, []) == expected


def test_peer_paths_drops_duplicates_and_the_graph_itself(here: Path, tmp_path: Path) -> None:
    meta = _meta(
        peers="\n".join(
            [
                "code_graph.db",
                "knowledge/code_graph.db",
                "../knowledge/code_graph.db",
                PEER_ENTRY,
                f"  {PEER_ENTRY}  ",
                "../../there/./knowledge/code_graph.db",
            ]
        )
    )
    assert requirement_peers.peer_paths(meta, here, []) == _resolved(tmp_path, "there")


def test_peer_paths_order_does_not_depend_on_the_input_order(here: Path, tmp_path: Path) -> None:
    forward = _meta(peers="../../a/knowledge/code_graph.db\n../../b/knowledge/code_graph.db")
    backward = _meta(peers="../../b/knowledge/code_graph.db\n../../a/knowledge/code_graph.db")
    assert requirement_peers.peer_paths(forward, here, []) == _resolved(tmp_path, "a", "b")
    assert requirement_peers.peer_paths(backward, here, []) == _resolved(tmp_path, "a", "b")


def test_peer_paths_leaves_out_absolute_and_malformed_entries(here: Path, tmp_path: Path) -> None:
    meta = _meta(peers=f"/abs/code_graph.db\nC:\\repo\\code_graph.db\n{PEER_ENTRY}")
    assert requirement_peers.peer_paths(meta, here, []) == _resolved(tmp_path, "there")
    external = [
        ExternalLink("/abs/code_graph.db#x"),
        ExternalLink("no_separator"),
        ExternalLink("code_graph.db#"),
        ExternalLink(PEER_TARGET),
    ]
    assert requirement_peers.peer_paths(_meta(), here, external) == _resolved(tmp_path, "there")


# --- peer_requirement_links --------------------------------------------------


def _requirements_for(
    graph: Path, node_id: str = "screen_total", peers: str | None = PEER_ENTRY
) -> tuple[list[PeerRequirementLink], list[str]]:
    return requirement_peers.peer_requirement_links(graph, node_id, _meta(peers=peers), [])


def _peer_with_requirements(
    tmp_path: Path, name: str, *requirements: Requirement, version: int | None = None
) -> Path:
    return _repo(
        tmp_path,
        name,
        [_node("screen_total", "total.py")],
        requirements=requirements,
        version=version,
    )


def test_rows_naming_this_node_are_found_in_a_sibling_peer(here: Path, tmp_path: Path) -> None:
    wanted = _requirement(
        "RULE-1",
        _implements(HERE_TARGET),
        _implements("code_graph.db#screen_total"),
        _implements("../../here/knowledge/code_graph.db#another_node"),
        _implements("../../here/knowledge/other.db#screen_total"),
        RequirementLink(kind="tested-by", node_id="screen_total"),
    )
    unrelated = _requirement("RULE-2", _implements("code_graph.db#screen_total"))
    peer = _peer_with_requirements(tmp_path, "there", wanted, unrelated)

    rows, warnings = _requirements_for(here)

    assert warnings == []
    assert [(r.peer, r.requirement.id, r.link) for r in rows] == [
        (peer.resolve(), "RULE-1", _implements(HERE_TARGET))
    ]
    found = rows[0].requirement
    assert replace(found, links=[]) == replace(wanted, links=[])
    assert sorted(map(repr, found.links)) == sorted(map(repr, wanted.links))
    assert requirement_peers.target_link_state(rows[0].link, found, rows[0].peer) == "unconfirmed"


def test_a_found_row_computes_its_state_against_this_graph(here: Path, tmp_path: Path) -> None:
    requirement = _requirement()
    stored = _local_fingerprint(requirement, here, "screen_total")
    linked = replace(requirement, links=[_implements(HERE_TARGET, stored)])
    _peer_with_requirements(tmp_path, "there", linked)

    rows, _ = _requirements_for(here)

    [row] = rows
    state = requirement_peers.target_link_state(row.link, row.requirement, row.peer)
    assert state == "confirmed"


def test_external_links_name_the_peers_when_meta_peers_is_absent(
    here: Path, tmp_path: Path
) -> None:
    _peer_with_requirements(tmp_path, "there", _requirement("RULE-1", _implements(HERE_TARGET)))
    rows, warnings = requirement_peers.peer_requirement_links(
        here, "screen_total", _meta(), [ExternalLink(f"{PEER_ENTRY}#screen_total")]
    )
    assert [r.requirement.id for r in rows] == ["RULE-1"]
    assert warnings == []


def test_rows_come_in_peer_then_requirement_then_kind_order(here: Path, tmp_path: Path) -> None:
    tested = RequirementLink(kind="tested-by", target=HERE_TARGET)
    implemented = _implements(HERE_TARGET)
    _peer_with_requirements(
        tmp_path,
        "b",
        _requirement("RULE-9", tested),
        _requirement("RULE-3", tested, implemented),
    )
    _peer_with_requirements(tmp_path, "a", _requirement("RULE-5", implemented))

    rows, warnings = _requirements_for(
        here,
        peers="../../b/knowledge/code_graph.db\n../../a/knowledge/code_graph.db",
    )

    assert warnings == []
    assert [(r.peer.parent.parent.name, r.requirement.id, r.link.kind) for r in rows] == [
        ("a", "RULE-5", "implemented-by"),
        ("b", "RULE-3", "implemented-by"),
        ("b", "RULE-3", "tested-by"),
        ("b", "RULE-9", "tested-by"),
    ]


def test_absent_and_unreadable_peers_warn_and_good_peers_still_report(
    here: Path, tmp_path: Path
) -> None:
    _peer_with_requirements(tmp_path, "there", _requirement("RULE-1", _implements(HERE_TARGET)))
    garbage = _graph_path(tmp_path, "garbage")
    garbage.parent.mkdir(parents=True)
    garbage.write_bytes(b"not a database, " * 100)
    _sql(_graph_path(tmp_path, "unrelated"), "CREATE TABLE unrelated (x);")
    peers = "\n".join(
        f"../../{name}/knowledge/code_graph.db"
        for name in ("there", "garbage", "gone", "unrelated")
    )

    rows, warnings = _requirements_for(here, peers=peers)

    assert [r.requirement.id for r in rows] == ["RULE-1"]
    assert len(warnings) == 3
    garbage_warning, gone_warning, unrelated_warning = warnings
    assert str(garbage.resolve()) in garbage_warning
    assert "not a graph we can read" in garbage_warning
    assert str(_graph_path(tmp_path, "gone").resolve()) in gone_warning
    assert "not in this repo" in gone_warning
    assert str(_graph_path(tmp_path, "unrelated").resolve()) in unrelated_warning
    assert "not a graph we can read" in unrelated_warning


@pytest.mark.parametrize(
    "damage",
    [
        "PRAGMA ignore_check_constraints = ON; UPDATE requirement SET status = 'someday';",
        "PRAGMA ignore_check_constraints = ON; UPDATE requirement_link SET kind = 'wishes';",
        "PRAGMA ignore_check_constraints = ON; UPDATE requirement_link SET target = x'2361';",
        "DROP TABLE requirement_link;",
        "ALTER TABLE requirement DROP COLUMN why;",
        "UPDATE requirement SET acceptance = x'00ff';",
    ],
    ids=["bad-status", "bad-kind", "blob-target", "no-link-table", "missing-column", "blob-text"],
)
def test_a_peer_with_rows_that_cannot_be_read_warns(
    here: Path, tmp_path: Path, damage: str
) -> None:
    peer = _peer_with_requirements(
        tmp_path, "there", _requirement("RULE-1", _implements(HERE_TARGET))
    )
    _sql(peer, damage)

    rows, warnings = _requirements_for(here)

    assert rows == []
    [warning] = warnings
    assert str(peer.resolve()) in warning
    assert "not a graph we can read" in warning


@pytest.mark.parametrize("version", [3, 4])
def test_an_older_peer_yields_no_rows_and_no_warning(
    here: Path, tmp_path: Path, version: int
) -> None:
    _peer_with_requirements(tmp_path, "there", version=version)
    assert _requirements_for(here) == ([], [])


def test_a_non_code_peer_yields_no_rows_and_no_warning(here: Path, tmp_path: Path) -> None:
    _sql(_graph_path(tmp_path, "there"), "CREATE TABLE screen (id TEXT PRIMARY KEY);")
    assert _requirements_for(here) == ([], [])


def test_an_absolute_meta_peers_entry_warns(here: Path, tmp_path: Path) -> None:
    peer = _peer_with_requirements(
        tmp_path, "there", _requirement("RULE-1", _implements(HERE_TARGET))
    )

    rows, warnings = _requirements_for(here, peers=f"{peer.as_posix()}\n{PEER_ENTRY}")

    assert [r.requirement.id for r in rows] == ["RULE-1"]
    [warning] = warnings
    assert peer.as_posix() in warning
    assert "absolute" in warning


def test_a_symlink_loop_peer_warns(here: Path) -> None:
    loop = here.parent / "loop.db"
    try:
        os.symlink(loop, loop)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    rows, warnings = _requirements_for(here, peers="loop.db")
    assert rows == []
    assert len(warnings) == 1
    assert _state(_requirement(), here, "loop.db#adder") == "unverifiable"


def test_the_graph_itself_is_never_its_own_peer(tmp_path: Path) -> None:
    graph = _repo(
        tmp_path,
        "here",
        [_node("screen_total", "total.py")],
        requirements=[_requirement("RULE-1", _implements("code_graph.db#screen_total"))],
    )
    assert _requirements_for(graph, peers="code_graph.db") == ([], [])


def test_peers_are_read_without_being_changed_and_are_closed(
    here: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    peer = _peer_with_requirements(
        tmp_path, "there", _requirement("RULE-1", _implements(HERE_TARGET))
    )
    before = peer.read_bytes()
    opened: list[sqlite3.Connection] = []
    real_open = requirement_peers._open_read_only

    def recording_open(path: Path) -> sqlite3.Connection:
        con = real_open(path)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            con.execute("DELETE FROM node")
        opened.append(con)
        return con

    monkeypatch.setattr(requirement_peers, "_open_read_only", recording_open)

    _requirements_for(here)
    _confirm(_requirement(), here, f"{PEER_ENTRY}#screen_total")

    assert len(opened) == 2
    for con in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            con.execute("SELECT 1")
    assert peer.read_bytes() == before


# --- imports -----------------------------------------------------------------


@pytest.mark.parametrize(
    "module", ["links", "models", "schema", "writer", "staleness", "requirement_peers"]
)
def test_each_module_imports_first_in_a_fresh_interpreter(module: str) -> None:
    source = Path(links.__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, "-c", f"import codebase_kg.{module}"],
        env={**os.environ, "PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def _imported_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.update(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            names.update((node.module or "").split("."))
            names.update(alias.name for alias in node.names)
    return names


@pytest.mark.parametrize(
    "module", ["links", "models", "schema", "coverage", "staleness", "export", "writer"]
)
def test_no_module_it_builds_on_imports_requirement_peers(module: str) -> None:
    source = Path(links.__file__).resolve().parent
    assert "requirement_peers" not in _imported_names(source / f"{module}.py")
