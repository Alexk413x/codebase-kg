"""Fingerprints, link states and the known-issue recheck (SCHEMA.md §14.3, §15)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from codebase_kg import build as build_cli
from codebase_kg import export, staleness, upgrade, writer
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Requirement,
    RequirementLink,
)

HEX64 = re.compile(r"[0-9a-f]{64}")
PEER = "../peer/knowledge/code_graph.db#suite"


@pytest.fixture
def src(tmp_path: Path) -> Path:
    root = tmp_path / "src"
    root.mkdir()
    (root / "A.kt").write_bytes(b"class A\n")
    (root / "B.kt").write_bytes(b"class B\n")
    return root


def _node(node_id: str, *paths: str) -> Node:
    return Node(
        id=node_id,
        kind="Service",
        description=f"Does the {node_id.upper()} thing.",
        anchors=[Anchor(path) for path in paths],
    )


NODE_A = _node("a", "A.kt")
NODE_B = _node("b", "B.kt")


def _requirement(*links: RequirementLink, req_id: str = "RULE-1") -> Requirement:
    return Requirement(
        id=req_id,
        title="Recovery keeps the stored data",
        requirement="Recovery keeps the stored data on every path.",
        origin="stated",
        acceptance="The recovery test reads the data back.",
        links=list(links),
    )


def _link(node_id: str, fingerprint: str | None = None) -> RequirementLink:
    return RequirementLink(
        kind="implemented-by",
        node_id=node_id,
        fingerprint=fingerprint,
        cleared_reason="" if fingerprint is None else "Read the code of the node.",
    )


def _confirmed(requirement: Requirement, root: Path, *nodes: Node) -> Requirement:
    links = []
    for node in nodes:
        current = staleness.current_link_fingerprint(requirement, node, root)
        assert current is not None
        links.append(_link(node.id, current))
    return replace(requirement, links=links)


def _contents(
    requirements: Sequence[Requirement], nodes: Sequence[Node] = (NODE_A, NODE_B)
) -> upgrade.GraphContents:
    return upgrade.GraphContents(
        version=5,
        meta=Meta(codebase="test", root="src"),
        nodes=list(nodes),
        sources={},
        requirements=list(requirements),
        known_issues=[],
    )


def _states(contents: upgrade.GraphContents, root: Path) -> dict[str, list[tuple[str, str]]]:
    return {
        req_id: [(str(link.node_id), state) for link, state in pairs]
        for req_id, pairs in staleness.local_link_states(contents, root).items()
    }


def _known_issue(fingerprint: str | None) -> KnownIssue:
    return KnownIssue(
        id="KI-1",
        node_id="a",
        symptom="The reader returns an empty list for a locked file.",
        fingerprint=fingerprint,
        checked_reason="" if fingerprint is None else "Reproduced with a locked file.",
    )


# --- the byte layout ---------------------------------------------------------
def _framed(*fields: str) -> str:
    raw = b"".join(
        str(len(f.encode("utf-8"))).encode("ascii") + b":" + f.encode("utf-8") for f in fields
    )
    return hashlib.sha256(raw).hexdigest()


def test_the_requirement_fingerprint_has_the_recorded_byte_layout() -> None:
    got = staleness.fingerprint("Keep é.", "", {"b.kt": "2" * 64, "a.kt": "1" * 64})

    assert got == _framed(
        "requirement", "Keep é.", "", "a.kt", "1" * 64, "b.kt", "2" * 64
    )


def test_the_known_issue_fingerprint_has_the_recorded_byte_layout() -> None:
    got = staleness.known_issue_fingerprint({"b.kt": "2" * 64, "a.kt": "1" * 64})

    assert got == _framed("known_issue", "a.kt", "1" * 64, "b.kt", "2" * 64)


def test_fingerprints_are_64_lowercase_hex_and_differ_by_kind() -> None:
    digests = {"a.kt": "1" * 64}
    requirement = staleness.fingerprint("", "", digests)
    issue = staleness.known_issue_fingerprint(digests)

    assert HEX64.fullmatch(requirement)
    assert HEX64.fullmatch(issue)
    assert requirement != issue


def test_the_order_of_the_digest_mapping_does_not_matter() -> None:
    forward = {"a.kt": "1" * 64, "b.kt": "2" * 64}
    backward = dict(reversed(list(forward.items())))

    assert staleness.fingerprint("r", "a", forward) == staleness.fingerprint("r", "a", backward)
    assert staleness.known_issue_fingerprint(forward) == staleness.known_issue_fingerprint(
        backward
    )


@pytest.mark.parametrize(
    ("one", "other"),
    [
        (("ab", "c", {}), ("a", "bc", {})),
        (("r", "a", {}), ("a", "r", {})),
        (("r", "", {"a.kt": "1"}), ("r", "a.kt", {})),
        (("r", "a", {"a.kt": "1" * 64}), ("r", "a", {"b.kt": "1" * 64})),
        (("r", "a", {"a.kt": "1" * 64}), ("r", "a", {"a.kt": "2" * 64})),
        (("r\n", "a", {}), ("r\r\n", "a", {})),
    ],
)
def test_different_inputs_give_different_fingerprints(
    one: tuple[str, str, dict[str, str]], other: tuple[str, str, dict[str, str]]
) -> None:
    assert staleness.fingerprint(*one) != staleness.fingerprint(*other)


# --- file digests ------------------------------------------------------------
def test_anchored_digests_use_the_file_digest_under_the_stored_path(src: Path) -> None:
    got = staleness.anchored_digests(src, ["./A.kt", "B.kt", "B.kt"])

    assert got == {
        "./A.kt": writer.file_sha(src / "A.kt"),
        "B.kt": writer.file_sha(src / "B.kt"),
    }


@pytest.mark.parametrize("bad", ["Missing.kt", "", "A.kt/Inside.kt"])
def test_anchored_digests_are_none_when_any_file_will_not_read(src: Path, bad: str) -> None:
    assert staleness.anchored_digests(src, ["A.kt", bad]) is None


def test_anchored_digests_read_a_one_shot_iterable(src: Path) -> None:
    got = staleness.anchored_digests(src, (p for p in ["A.kt", "B.kt"]))

    assert got is not None
    assert sorted(got) == ["A.kt", "B.kt"]


def test_a_node_with_no_anchors_fingerprints_the_text_only(src: Path) -> None:
    node = _node("bare")
    requirement = _requirement()
    text_only = staleness.fingerprint(requirement.requirement, requirement.acceptance, {})

    assert staleness.anchored_digests(src, []) == {}
    assert staleness.current_link_fingerprint(requirement, node, src) == text_only
    assert staleness.current_known_issue_fingerprint(
        node, src
    ) == staleness.known_issue_fingerprint({})
    rule = _requirement(_link("bare", text_only))
    assert _states(_contents([rule], [node]), src) == {"RULE-1": [("bare", "confirmed")]}


def test_two_symbols_in_one_file_count_the_file_once(src: Path) -> None:
    node = Node(id="a", anchors=[Anchor("A.kt", "A"), Anchor("A.kt", "A.run")])

    assert staleness.current_known_issue_fingerprint(
        node, src
    ) == staleness.current_known_issue_fingerprint(NODE_A, src)


def test_current_fingerprints_are_none_when_a_file_is_out_of_reach(src: Path) -> None:
    node = _node("a", "A.kt", "Missing.kt")

    assert staleness.current_link_fingerprint(_requirement(), node, src) is None
    assert staleness.current_known_issue_fingerprint(node, src) is None


def test_line_endings_do_not_change_a_fingerprint(src: Path) -> None:
    (src / "A.kt").write_bytes(b"class A\nval x = 1\n")
    lf_link = staleness.current_link_fingerprint(_requirement(), NODE_A, src)
    lf_issue = staleness.current_known_issue_fingerprint(NODE_A, src)

    (src / "A.kt").write_bytes(b"class A\r\nval x = 1\r\n")

    assert lf_link is not None
    assert staleness.current_link_fingerprint(_requirement(), NODE_A, src) == lf_link
    assert lf_issue is not None
    assert staleness.current_known_issue_fingerprint(NODE_A, src) == lf_issue


# --- states ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("stored", "current", "state"),
    [
        (None, "1" * 64, "unconfirmed"),
        (None, None, "unconfirmed"),
        ("1" * 64, None, "unverifiable"),
        ("1" * 64, "1" * 64, "confirmed"),
        ("1" * 64, "2" * 64, "suspect"),
    ],
)
def test_link_state(stored: str | None, current: str | None, state: str) -> None:
    assert staleness.link_state(stored, current) == state


WORST_FIRST = ["broken", "suspect", "unconfirmed", "unverifiable", "confirmed"]


@pytest.mark.parametrize("worst", range(len(WORST_FIRST)))
def test_a_requirement_takes_its_worst_link_state(worst: int) -> None:
    states = WORST_FIRST[worst:]

    assert staleness.requirement_state(states) == WORST_FIRST[worst]
    assert staleness.requirement_state(reversed(states)) == WORST_FIRST[worst]


def test_a_requirement_with_no_links_is_unlinked() -> None:
    assert staleness.requirement_state([]) == "unlinked"
    assert staleness.requirement_state(s for s in ()) == "unlinked"


def test_an_unknown_link_state_is_refused() -> None:
    with pytest.raises(ValueError):
        staleness.requirement_state(["confirmed", "stale"])


# --- local links -------------------------------------------------------------
def test_each_local_link_state(src: Path) -> None:
    (src / "C.kt").write_bytes(b"class C\n")
    (src / "D.kt").write_bytes(b"class D\n")
    nodes = [NODE_A, NODE_B, _node("c", "C.kt"), _node("d", "D.kt")]
    rule = _confirmed(_requirement(), src, nodes[0], nodes[1], nodes[3])
    rule = replace(rule, links=[*rule.links, _link("c")])

    (src / "B.kt").write_bytes(b"class B { val changed = true }\n")
    (src / "D.kt").unlink()

    assert _states(_contents([rule], nodes), src) == {
        "RULE-1": [
            ("a", "confirmed"),
            ("b", "suspect"),
            ("d", "unverifiable"),
            ("c", "unconfirmed"),
        ]
    }


def test_the_returned_links_are_the_requirement_links(src: Path) -> None:
    link = _link("a")

    got = staleness.local_link_states(_contents([_requirement(link)]), src)

    assert got == {"RULE-1": [(link, "unconfirmed")]}
    assert got["RULE-1"][0][0] is link


@pytest.mark.parametrize("fingerprint", [None, "1" * 64])
def test_a_link_to_a_node_that_is_not_there_is_unverifiable(
    src: Path, fingerprint: str | None
) -> None:
    rule = _requirement(_link("gone", fingerprint))

    assert _states(_contents([rule]), src) == {"RULE-1": [("gone", "unverifiable")]}


def test_target_links_are_skipped_and_requirements_without_local_links_are_absent(
    src: Path,
) -> None:
    peer = RequirementLink(kind="tested-by", target=PEER)
    mixed = _requirement(peer, _link("a"))
    remote = _requirement(peer, req_id="RULE-2")
    bare = _requirement(req_id="RULE-3")

    assert _states(_contents([mixed, remote, bare]), src) == {
        "RULE-1": [("a", "unconfirmed")]
    }


@pytest.mark.parametrize(
    "change", [{"requirement": "Recovery keeps every row."}, {"acceptance": ""}]
)
def test_editing_the_normative_text_turns_every_link_suspect(
    src: Path, change: dict[str, str]
) -> None:
    rule = replace(_confirmed(_requirement(), src, NODE_A, NODE_B), **change)

    assert _states(_contents([rule]), src) == {
        "RULE-1": [("a", "suspect"), ("b", "suspect")]
    }


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Recovery keeps data"},
        {"why": "A reader loses work otherwise."},
        {"status": "partial", "gap": "The relaunch path has no test."},
        {"section": "Recovery"},
        {"origin": "inferred"},
    ],
)
def test_editing_other_columns_leaves_links_confirmed(
    src: Path, change: dict[str, str]
) -> None:
    rule = replace(_confirmed(_requirement(), src, NODE_A, NODE_B), **change)

    assert _states(_contents([rule]), src) == {
        "RULE-1": [("a", "confirmed"), ("b", "confirmed")]
    }


def test_editing_one_file_turns_only_its_link_suspect(src: Path) -> None:
    first = _confirmed(_requirement(), src, NODE_A, NODE_B)
    second = _confirmed(_requirement(req_id="RULE-2"), src, NODE_B)

    (src / "A.kt").write_bytes(b"class A2\n")

    assert _states(_contents([first, second]), src) == {
        "RULE-1": [("a", "suspect"), ("b", "confirmed")],
        "RULE-2": [("b", "confirmed")],
    }


def test_each_file_is_hashed_once_per_call(
    src: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = _node("shared", "A.kt", "Missing.kt")
    nodes = [NODE_A, shared]
    rules = [
        _requirement(_link("a", "1" * 64), _link("shared", "1" * 64)),
        _requirement(_link("a"), _link("shared"), req_id="RULE-2"),
    ]
    read: list[Path] = []

    def counting(path: Path) -> str | None:
        read.append(path)
        return writer.file_sha(path)

    monkeypatch.setattr(staleness, "file_sha", counting)
    staleness.local_link_states(_contents(rules, nodes), src)

    assert sorted(read) == [src / "A.kt", src / "Missing.kt"]


# --- known issues ------------------------------------------------------------
def test_known_issue_state_follows_the_anchored_files(src: Path) -> None:
    issue = _known_issue(staleness.current_known_issue_fingerprint(NODE_A, src))

    assert staleness.known_issue_state(issue, NODE_A, src) == "checked"
    (src / "A.kt").write_bytes(b"class A2\n")
    assert staleness.known_issue_state(issue, NODE_A, src) == "recheck"
    (src / "A.kt").unlink()
    assert staleness.known_issue_state(issue, NODE_A, src) == "unverifiable"


@pytest.mark.parametrize("path", ["A.kt", "Missing.kt"])
def test_a_known_issue_without_a_fingerprint_is_unchecked(src: Path, path: str) -> None:
    node = _node("a", path)

    assert staleness.known_issue_state(_known_issue(None), node, src) == "unchecked"


# --- real graphs -------------------------------------------------------------
def _build(db: Path, root: Path, **rows: object) -> None:
    writer.build(
        db,
        Meta(codebase="test", root="src", generated="2026-08-05"),
        [NODE_A, NODE_B],
        source_root=root,
        **rows,  # type: ignore[arg-type]
    )


def test_a_confirmed_link_survives_export_and_build(tmp_path: Path, src: Path) -> None:
    first = tmp_path / "knowledge" / "code_graph.db"
    rule = _confirmed(_requirement(), src, NODE_A)
    issue = _known_issue(staleness.current_known_issue_fingerprint(NODE_A, src))
    _build(first, src, requirements=[rule], known_issues=[issue])
    document = tmp_path / "graph.json"
    second = tmp_path / "knowledge" / "rebuilt.db"

    assert export.main([str(first), "-o", str(document)]) == 0
    assert build_cli.main([str(document), "-o", str(second)]) == 0
    contents = upgrade.read_graph(second)

    assert contents.version == 5
    assert contents.requirements == [rule]
    assert _states(contents, src) == {"RULE-1": [("a", "confirmed")]}
    [node] = [n for n in contents.nodes if n.id == "a"]
    [stored] = contents.known_issues
    assert staleness.known_issue_state(stored, node, src) == "checked"

    (src / "A.kt").write_bytes(b"class A2\n")
    third = tmp_path / "knowledge" / "again.db"
    assert export.main([str(second), "-o", str(document)]) == 0
    assert build_cli.main([str(document), "-o", str(third)]) == 0
    rebuilt = upgrade.read_graph(third)

    assert rebuilt.requirements == [rule]
    assert _states(rebuilt, src) == {"RULE-1": [("a", "suspect")]}


@pytest.mark.parametrize("version", [3, 4])
def test_an_older_graph_has_no_link_states(tmp_path: Path, src: Path, version: int) -> None:
    db = tmp_path / "knowledge" / "code_graph.db"
    _build(db, src, version=version)

    contents = upgrade.read_graph(db)

    assert contents.version == version
    assert contents.requirements == []
    assert contents.known_issues == []
    assert staleness.local_link_states(contents, src) == {}


def test_the_new_names_are_exported() -> None:
    assert {
        "anchored_digests",
        "current_known_issue_fingerprint",
        "current_link_fingerprint",
        "fingerprint",
        "known_issue_fingerprint",
        "known_issue_state",
        "link_state",
        "local_link_states",
        "requirement_state",
    } <= set(staleness.__all__)
