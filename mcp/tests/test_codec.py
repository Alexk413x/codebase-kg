"""The JSON authoring format: round-trip fidelity and useful rejection messages."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from codebase_kg import build as build_cli
from codebase_kg import codec, export
from codebase_kg.models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Requirement,
    RequirementLink,
)
from codebase_kg.store import CodeGraph
from codebase_kg.writer import build

FIX = Path(__file__).resolve().parent / "fixtures"


# --- round trip --------------------------------------------------------------
def test_round_trip_preserves_every_field() -> None:
    meta = Meta(
        codebase="android", root="src", generated="2026-07-30",
        language="kotlin", counterpart="../ios/code_graph.db",
    )
    nodes = [
        Node(
            id="a", kind="K", description="Does a thing.", section="DOMAIN",
            anchors=[Anchor("x.kt", "X"), Anchor("manifest.xml")], edges=["b"],
            parity="divergent", counterpart="../ios/code_graph.db#a",
            divergence="different shape",
        ),
        Node(id="b", kind="K", description="Other."),
    ]
    decoded = codec.decode(codec.to_dict(meta, nodes))
    meta2, nodes2 = decoded.meta, decoded.nodes
    assert meta2 == meta
    assert nodes2 == nodes


def test_whole_file_anchor_survives_the_round_trip() -> None:
    nodes = [Node(id="a", kind="K", anchors=[Anchor("AndroidManifest.xml")])]
    out = codec.decode(codec.to_dict(Meta(), nodes)).nodes
    assert out[0].anchors == [Anchor("AndroidManifest.xml", None)]


def test_export_then_build_is_byte_identical(
    built_fixtures: Path, tmp_path: Path
) -> None:
    # The refresh loop is export -> edit -> build; an unedited pass through it
    # has to be a no-op, or every refresh would churn the committed file.
    src = built_fixtures / "android" / "code_graph.db"
    g = CodeGraph(src)
    try:
        doc = codec.to_dict(g.meta, g.all_nodes(), g.sources())
    finally:
        g.close()
    decoded = codec.decode(doc)
    meta, nodes, sources = decoded.meta, decoded.nodes, decoded.sources
    rebuilt = tmp_path / "code_graph.db"
    build(rebuilt, meta, nodes, sources=sources)
    assert rebuilt.read_bytes() == src.read_bytes()


# --- tolerant decoding -------------------------------------------------------
def test_missing_optional_fields_default() -> None:
    nodes = codec.decode({"nodes": [{"id": "a", "kind": "K"}]}).nodes
    n = nodes[0]
    assert n.description == "" and n.anchors == [] and n.edges == []
    assert n.parity is None and n.section == ""


def test_a_bare_string_is_accepted_where_a_list_belongs() -> None:
    nodes = codec.decode({"nodes": [{"id": "a", "kind": "K", "edges": "b"}]}).nodes
    assert nodes[0].edges == ["b"]


def test_unknown_top_level_config_is_carried_not_dropped() -> None:
    meta = codec.decode({"team": "mobile", "nodes": []}).meta
    assert meta.extra["team"] == "mobile"


def test_whitespace_is_trimmed() -> None:
    nodes = codec.decode({"nodes": [{"id": "  a  ", "kind": " K "}]}).nodes
    assert nodes[0].id == "a" and nodes[0].kind == "K"


# --- rejection messages ------------------------------------------------------
def test_non_object_top_level_rejected() -> None:
    with pytest.raises(codec.DecodeError, match="top level"):
        codec.decode([])


def test_missing_nodes_list_rejected() -> None:
    with pytest.raises(codec.DecodeError, match="`nodes` must be a list"):
        codec.decode({"codebase": "x"})


def test_node_without_an_id_names_its_position() -> None:
    with pytest.raises(codec.DecodeError, match="node 0: `id` is required"):
        codec.decode({"nodes": [{"kind": "K"}]})


def test_bad_field_type_names_the_node() -> None:
    with pytest.raises(codec.DecodeError, match="node 'a': `anchors` must be a list"):
        codec.decode({"nodes": [{"id": "a", "kind": "K", "anchors": [1, 2]}]})


# --- build CLI ---------------------------------------------------------------
def _doc(**over: object) -> dict[str, object]:
    doc = {
        "codebase": "x", "root": "src", "generated": "2026-07-30",
        "nodes": [
            {"id": "a", "kind": "K", "description": "One.", "edges": ["b"],
             "anchors": ["x.kt#X"]},
            {"id": "b", "kind": "K", "description": "Two."},
        ],
    }
    doc.update(over)
    return doc


def test_build_cli_writes_the_store(tmp_path: Path) -> None:
    src = tmp_path / "graph.json"
    src.write_text(json.dumps(_doc()), encoding="utf-8")
    out = tmp_path / "code_graph.db"
    assert build_cli.main([str(src), "-o", str(out)]) == 0
    g = CodeGraph(out)
    try:
        assert g.counts()["nodes"] == 2
    finally:
        g.close()


def test_build_cli_reports_a_bad_description_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    doc = _doc(nodes=[{"id": "a", "kind": "K", "description": "Wires it (ACME-1)."}])
    src = tmp_path / "graph.json"
    src.write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "code_graph.db"
    assert build_cli.main([str(src), "-o", str(out)]) == 1
    err = capsys.readouterr().err
    assert "node 'a'" in err and "ticket refs" in err
    assert not out.exists()


def test_build_cli_rejects_a_dangling_edge_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    doc = _doc(nodes=[{"id": "a", "kind": "K", "edges": ["ghost"]}])
    src = tmp_path / "graph.json"
    src.write_text(json.dumps(doc), encoding="utf-8")
    assert build_cli.main([str(src), "-o", str(tmp_path / "g.db")]) == 1
    assert "dangling edge" in capsys.readouterr().err


def test_build_cli_can_drop_dangling_edges_on_request(tmp_path: Path) -> None:
    doc = _doc(nodes=[{"id": "a", "kind": "K", "edges": ["ghost"]}])
    src = tmp_path / "graph.json"
    src.write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "g.db"
    assert build_cli.main([str(src), "-o", str(out), "--allow-dangling"]) == 0
    assert out.is_file()


def test_build_cli_reports_unreadable_input(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    assert build_cli.main([str(tmp_path / "nope.json")]) == 1
    assert "cannot read" in capsys.readouterr().err


def test_build_cli_reports_malformed_json(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    src = tmp_path / "graph.json"
    src.write_text("{not json", encoding="utf-8")
    assert build_cli.main([str(src)]) == 1
    assert "cannot read" in capsys.readouterr().err


# --- export CLI --------------------------------------------------------------
def test_export_cli_writes_json(built_fixtures: Path, tmp_path: Path) -> None:
    out = tmp_path / "graph.json"
    assert export.main([str(built_fixtures / "android" / "code_graph.db"), "-o", str(out)]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["codebase"] == "android"
    assert {n["id"] for n in doc["nodes"]} == {
        "saved_article", "bookmarks_screen", "feed_ranker", "night_digest",
    }


def test_export_cli_subset(built_fixtures: Path, capsys: pytest.CaptureFixture) -> None:
    assert export.main(
        [str(built_fixtures / "android" / "code_graph.db"), "--ids", "feed_ranker"]
    ) == 0
    doc = json.loads(capsys.readouterr().out)
    assert [n["id"] for n in doc["nodes"]] == ["feed_ranker"]


def test_export_cli_warns_about_unknown_ids(
    built_fixtures: Path, capsys: pytest.CaptureFixture
) -> None:
    export.main([str(built_fixtures / "android" / "code_graph.db"), "--ids", "nope"])
    assert "no such node" in capsys.readouterr().err


def test_export_cli_reports_a_missing_graph(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    assert export.main([str(tmp_path / "nope.db")]) == 1
    assert "no code graph" in capsys.readouterr().err


# --- a document that silently produced a rootless graph ----------------------
# Nesting the meta fields is the natural guess, and it used to build cleanly:
# unknown scalars are carried into `extra` and anything structured was skipped,
# so the block was dropped whole. Anchors are stored relative to `root`, so the
# result was a graph whose every path comparison in the hooks missed.
NESTED = {
    "meta": {"codebase": "x", "root": "src", "generated": "2026-09-06"},
    "nodes": [{"id": "a", "kind": "K", "description": "A thing.", "anchors": [], "edges": []}],
}


def test_meta_nested_under_a_meta_object_is_refused() -> None:
    with pytest.raises(codec.DecodeError) as exc:
        codec.decode(NESTED)
    assert "top level" in str(exc.value)


def test_the_refusal_names_the_fields_to_move() -> None:
    """The author is an agent that just generated the file; the message has to
    be enough to fix it without a second attempt."""
    with pytest.raises(codec.DecodeError) as exc:
        codec.decode(NESTED)
    message = str(exc.value)
    for field in ("codebase", "root", "generated"):
        assert field in message


def test_the_build_cli_refuses_it_too(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """The path that actually shipped the bad graph."""
    doc = tmp_path / "doc.json"
    doc.write_text(json.dumps(NESTED), encoding="utf-8")
    out = tmp_path / "code_graph.db"
    assert build_cli.main([str(doc), "-o", str(out)]) == 1
    assert "top level" in capsys.readouterr().err
    assert not out.exists(), "a refused document must write nothing"


def test_an_unknown_structured_key_is_named_rather_than_dropped() -> None:
    with pytest.raises(codec.DecodeError) as exc:
        codec.decode({"codebase": "x", "settings": {"a": 1}, "nodes": []})
    assert "settings" in str(exc.value)


def test_unknown_scalars_are_still_carried_as_config() -> None:
    """The permissive behaviour for scalars is deliberate and stays."""
    meta = codec.decode({"codebase": "x", "team": "platform", "nodes": []}).meta
    assert meta.extra["team"] == "platform"


def test_comment_keys_are_still_ignored() -> None:
    """The authoring template uses `_`-prefixed keys as comments, including
    structured ones — they must not trip the new check."""
    meta = codec.decode({"codebase": "x", "_note": {"why": "a comment"}, "nodes": []}).meta
    assert "_note" not in meta.extra


# --- the export CLI finds the graph from a subdirectory ----------------------
# It defaulted to a RELATIVE `knowledge/code_graph.db` with no parent search,
# while the MCP server walked up. Every skill instruction that runs the exporter
# therefore carried an unwritten "from the repo root" precondition.
def _repo_with_graph(tmp_path: Path) -> Path:
    db = tmp_path / "knowledge" / "code_graph.db"
    db.parent.mkdir(parents=True)
    build(db, Meta(codebase="x", root="src", generated="2026-09-06"),
          [Node(id="a", kind="K", description="A thing.")])
    return tmp_path


def test_export_walks_up_to_find_the_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    repo = _repo_with_graph(tmp_path)
    deep = repo / "src" / "ui" / "nested"
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)
    assert export.main([]) == 0
    assert json.loads(capsys.readouterr().out)["nodes"][0]["id"] == "a"


def test_export_from_the_repo_root_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.chdir(_repo_with_graph(tmp_path))
    assert export.main([]) == 0
    assert json.loads(capsys.readouterr().out)["nodes"][0]["id"] == "a"


def test_export_outside_any_repo_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    monkeypatch.chdir(bare)
    assert export.main([]) == 1
    assert "no knowledge/code_graph.db" in capsys.readouterr().err


def test_an_explicit_path_is_never_second_guessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A named path that does not exist must report that path, not silently
    export a different graph the walk-up happened to find."""
    repo = _repo_with_graph(tmp_path)
    monkeypatch.chdir(repo)
    assert export.main([str(repo / "nope.db")]) == 1
    assert "nope.db" in capsys.readouterr().err


def test_the_evals_fixture_graph_json_builds_the_fixture_database(tmp_path: Path) -> None:
    """`evals/fixtures/graph.json` is the source `evals/fixtures/app`'s database was built from
    (docs/RELEASING.md); the two must not drift apart."""
    from codebase_kg import codec
    from codebase_kg.store import CodeGraph
    from codebase_kg.writer import build

    fixtures = Path(__file__).resolve().parents[2] / "evals" / "fixtures"
    decoded = codec.decode(json.loads((fixtures / "graph.json").read_text(encoding="utf-8")))
    meta, nodes = decoded.meta, decoded.nodes
    out = tmp_path / "g.db"
    build(out, meta, nodes, source_root=fixtures / "app" / "src")
    built, shipped = CodeGraph(out), CodeGraph(fixtures / "app" / "knowledge" / "code_graph.db")
    try:
        assert codec.to_dict(built.meta, built.all_nodes()) == codec.to_dict(shipped.meta, shipped.all_nodes())
    finally:
        built.close()
        shipped.close()


# --- requirement and known-issue rows ----------------------------------------
SHA_A = "a" * 64
SHA_B = "0123456789abcdef" * 4


def _requirements() -> list[Requirement]:
    return [
        Requirement(
            id="RULE-2", title="Second — rule", requirement="Line one.\r\nLine two.  ",
            origin="inferred", acceptance="  test_x.py::test_y\n", why="Café → breaks",
            status="partial", gap="Half. ", section="Recovery",
            links=[
                RequirementLink(
                    kind="tested-by", target="../../other/knowledge/code_graph.db#t",
                    fingerprint=SHA_B, cleared_reason=" ran the suite\n",
                ),
                RequirementLink(kind="implemented-by", node_id="b"),
                RequirementLink(kind="implemented-by", node_id="a", cleared_reason="moved"),
                RequirementLink(
                    kind="implemented-by", target="x.db#n", fingerprint=SHA_A,
                    cleared_reason="read the code",
                ),
                RequirementLink(
                    kind="tested-by", node_id="a", fingerprint=SHA_A, cleared_reason="r"
                ),
            ],
        ),
        Requirement(id="RULE-1", title="First", requirement="Holds.", origin="stated"),
    ]


def _known_issues() -> list[KnownIssue]:
    return [
        KnownIssue(
            id="KI-2", node_id="b", symptom="Crashes.\r\n", workaround=" retry ",
            url="https://example.com/issues/2", fingerprint=SHA_A,
            checked_reason=" reproduced\t",
        ),
        KnownIssue(id="KI-1", node_id="a", symptom="Slow."),
    ]


def _meta_and_nodes() -> tuple[Meta, list[Node]]:
    return Meta(codebase="x"), [Node(id="a", kind="K"), Node(id="b", kind="K")]


def test_rows_survive_the_round_trip_byte_for_byte() -> None:
    meta, nodes = _meta_and_nodes()
    sources = {"x.kt": SHA_A}
    doc = codec.to_dict(meta, nodes, sources, _requirements(), _known_issues())
    text = json.dumps(doc, ensure_ascii=False)
    got = codec.decode(json.loads(text))

    assert got.meta == meta
    assert got.nodes == nodes
    assert got.sources == sources
    assert got.requirements == sorted(_requirements(), key=lambda r: r.id)
    assert got.known_issues == sorted(_known_issues(), key=lambda k: k.id)
    again = codec.to_dict(
        got.meta, got.nodes, got.sources, got.requirements, got.known_issues
    )
    assert json.dumps(again, ensure_ascii=False) == text


def test_rows_are_emitted_in_the_authoring_shape() -> None:
    meta, nodes = _meta_and_nodes()
    doc = codec.to_dict(meta, nodes, None, _requirements(), _known_issues())

    assert [r["id"] for r in doc["requirements"]] == ["RULE-1", "RULE-2"]
    assert [k["id"] for k in doc["known_issues"]] == ["KI-1", "KI-2"]
    assert doc["requirements"][0] == {
        "id": "RULE-1", "title": "First", "requirement": "Holds.", "origin": "stated",
        "acceptance": "", "why": "", "status": "planned", "gap": "", "section": "",
        "links": [],
    }
    links = doc["requirements"][1]["links"]
    assert [link["kind"] for link in links] == [
        "tested-by", "implemented-by", "implemented-by", "implemented-by", "tested-by",
    ]
    assert links[0] == {
        "kind": "tested-by", "target": "../../other/knowledge/code_graph.db#t",
        "fingerprint": SHA_B, "cleared_reason": " ran the suite\n",
    }
    assert links[1] == {
        "kind": "implemented-by", "node": "b", "fingerprint": None, "cleared_reason": "",
    }
    assert doc["known_issues"][0] == {
        "id": "KI-1", "node": "a", "symptom": "Slow.", "workaround": "", "url": "",
        "fingerprint": None, "checked_reason": "",
    }


def test_rows_come_before_sources_in_the_document() -> None:
    meta, nodes = _meta_and_nodes()
    doc = codec.to_dict(meta, nodes, {"x.kt": SHA_A}, _requirements(), _known_issues())
    assert list(doc)[-4:] == ["nodes", "requirements", "known_issues", "sources"]


@pytest.mark.parametrize("empty", [None, []])
def test_no_arrays_are_emitted_without_rows(empty: Any) -> None:
    meta, nodes = _meta_and_nodes()
    doc = codec.to_dict(meta, nodes, None, empty, empty)
    assert doc == codec.to_dict(meta, nodes)
    assert "requirements" not in doc and "known_issues" not in doc


def test_each_array_is_independent() -> None:
    meta, nodes = _meta_and_nodes()
    only_issues = codec.to_dict(meta, nodes, known_issues=_known_issues())
    assert "requirements" not in only_issues and "known_issues" in only_issues
    only_rules = codec.to_dict(meta, nodes, requirements=_requirements())
    assert "known_issues" not in only_rules and "requirements" in only_rules


def test_decode_accepts_rows_without_putting_them_in_meta() -> None:
    meta, nodes = _meta_and_nodes()
    doc = codec.to_dict(meta, nodes, {"x.kt": SHA_A}, _requirements(), _known_issues())
    result = codec.decode(doc)
    assert (result.meta, result.nodes, result.sources) == (meta, nodes, {"x.kt": SHA_A})
    assert "requirements" not in result.meta.extra and "known_issues" not in result.meta.extra


@pytest.mark.parametrize("value", [None, []])
def test_absent_or_empty_arrays_decode_to_empty_lists(value: list[object] | None) -> None:
    got = codec.decode({"nodes": [], "requirements": value, "known_issues": value})
    assert got.requirements == [] and got.known_issues == []
    bare = codec.decode({"nodes": []})
    assert bare.requirements == [] and bare.known_issues == []


def test_omitted_and_null_optional_fields_default() -> None:
    got = codec.decode({
        "nodes": [],
        "requirements": [{
            "id": "R", "title": "T", "requirement": "Q", "origin": "stated",
            "why": None, "status": None, "links": [
                {"kind": "tested-by", "node": "a", "target": None},
            ],
        }, {
            "id": "S", "title": "T", "requirement": "Q", "origin": "stated", "links": None,
        }],
        "known_issues": [{"id": "K", "node": "a", "symptom": "S", "url": None}],
    })
    assert got.requirements[0] == Requirement(
        id="R", title="T", requirement="Q", origin="stated",
        links=[RequirementLink(kind="tested-by", node_id="a")],
    )
    assert got.requirements[1].links == []
    assert got.known_issues == [KnownIssue(id="K", node_id="a", symptom="S")]


def test_decoded_is_frozen() -> None:
    got = codec.decode({"nodes": []})
    with pytest.raises(dataclasses.FrozenInstanceError):
        got.nodes = []  # type: ignore[misc]


# --- rejecting bad rows ------------------------------------------------------
def _req(**over: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": "RULE-1", "title": "T", "requirement": "Q", "origin": "stated",
    }
    row.update(over)
    return row


def _link(**over: object) -> dict[str, object]:
    link: dict[str, object] = {"kind": "implemented-by", "node": "a"}
    link.update(over)
    return link


def _issue(**over: object) -> dict[str, object]:
    row: dict[str, object] = {"id": "KI-1", "node": "a", "symptom": "S"}
    row.update(over)
    return row


def _refusal(**top: object) -> str:
    with pytest.raises(codec.DecodeError) as exc:
        codec.decode({"nodes": [], **top})
    return str(exc.value)


@pytest.mark.parametrize(
    ("top", "where", "key", "hint"),
    [
        ({"requirements": [_req(titel="x")]}, "requirements[0]", "titel", "title"),
        (
            {"requirements": [_req(links=[_link(fingerprnt=None)])]},
            "requirements[0].links[0]", "fingerprnt", "fingerprint",
        ),
        (
            {"requirements": [_req(links=[{"kind": "tested-by", "node_id": "a"}])]},
            "requirements[0].links[0]", "node_id", "node",
        ),
        ({"known_issues": [_issue(symptoms="x")]}, "known_issues[0]", "symptoms", "symptom"),
        ({"known_issues": [_issue(node_id="a")]}, "known_issues[0]", "node_id", "node"),
    ],
)
def test_an_unknown_key_is_named_with_a_hint(
    top: dict[str, object], where: str, key: str, hint: str
) -> None:
    message = _refusal(**top)
    assert message.startswith(f"{where}: unknown key '{key}', did you mean '{hint}'? ")
    assert "Accepted keys: " in message
    assert "Nothing was written" not in message


def test_every_unknown_key_in_a_row_is_named() -> None:
    message = _refusal(known_issues=[_issue(zzz=1, symptoms="x")])
    assert "unknown key 'zzz'. " in message
    assert "unknown key 'symptoms', did you mean 'symptom'? " in message


def test_importing_the_codec_does_not_load_the_edit_or_store_layers() -> None:
    script = (
        "import sys, codebase_kg.codec\n"
        "layers = ('edit_core', 'edit_nodes', 'tools', 'upgrade', 'store', 'writer')\n"
        "print([m for m in layers if 'codebase_kg.' + m in sys.modules])"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "[]"


def test_a_misspelled_required_key_gets_the_hint_not_a_missing_field_message() -> None:
    row = _req()
    row["titel"] = row.pop("title")
    assert "did you mean 'title'?" in _refusal(requirements=[row])


def test_an_unknown_key_without_a_close_match_lists_the_accepted_keys() -> None:
    message = _refusal(known_issues=[_issue(zzz=1)])
    assert "unknown key 'zzz'" in message
    assert "did you mean" not in message
    assert "checked_reason" in message


@pytest.mark.parametrize(
    "link",
    [
        {"kind": "tested-by", "node": "a", "target": "x.db#n"},
        {"kind": "tested-by"},
        {"kind": "tested-by", "node": None, "target": None},
    ],
)
def test_a_link_needs_exactly_one_of_node_and_target(link: dict[str, object]) -> None:
    message = _refusal(requirements=[_req(links=[link])])
    assert message.startswith("requirements[0].links[0]: ")
    assert "`node`" in message and "`target`" in message


@pytest.mark.parametrize("field", ["id", "title", "requirement", "origin"])
@pytest.mark.parametrize("bad", ["absent", None, "", 7])
def test_a_requirement_missing_a_required_field_is_refused(field: str, bad: object) -> None:
    row = _req()
    if bad == "absent":
        del row[field]
    else:
        row[field] = bad
    message = _refusal(requirements=[row])
    assert message.startswith(f"requirements[0]: `{field}` is required")


@pytest.mark.parametrize("bad", ["absent", None, "", 7])
def test_a_link_without_a_kind_is_refused(bad: object) -> None:
    link = _link(kind=bad)
    if bad == "absent":
        del link["kind"]
    message = _refusal(requirements=[_req(links=[link])])
    assert message.startswith("requirements[0].links[0]: `kind` is required")


@pytest.mark.parametrize("field", ["id", "node", "symptom"])
@pytest.mark.parametrize("bad", ["absent", None, "", 7])
def test_a_known_issue_missing_a_required_field_is_refused(field: str, bad: object) -> None:
    row = _issue()
    if bad == "absent":
        del row[field]
    else:
        row[field] = bad
    message = _refusal(known_issues=[row])
    assert message.startswith(f"known_issues[0]: `{field}` is required")


@pytest.mark.parametrize(
    ("top", "expected"),
    [
        ({"requirements": "RULE-1"}, "`requirements` must be a list"),
        ({"requirements": {"id": "R"}}, "`requirements` must be a list"),
        ({"known_issues": 3}, "`known_issues` must be a list"),
        ({"requirements": ["RULE-1"]}, "requirements[0]: must be an object"),
        ({"known_issues": [None]}, "known_issues[0]: must be an object"),
        ({"requirements": [_req(links={})]}, "requirements[0]: `links` must be a list"),
        ({"requirements": [_req(links="a")]}, "requirements[0]: `links` must be a list"),
        ({"requirements": [_req(links=["a"])]}, "requirements[0].links[0]: must be an object"),
        ({"requirements": [_req(why=3)]}, "`why` must be a string"),
        ({"requirements": [_req(status=["done"])]}, "`status` must be a string"),
        ({"requirements": [_req(links=[_link(node=3)])]}, "`node` must be a string"),
        ({"requirements": [_req(links=[_link(fingerprint=3)])]}, "`fingerprint` must be a string"),
        ({"requirements": [_req(links=[_link(cleared_reason=[])])]},
         "`cleared_reason` must be a string"),
        ({"known_issues": [_issue(workaround={})]}, "`workaround` must be a string"),
        ({"known_issues": [_issue(checked_reason=False)]}, "`checked_reason` must be a string"),
    ],
)
def test_a_wrong_type_is_a_decode_error(top: dict[str, object], expected: str) -> None:
    assert expected in _refusal(**top)


@pytest.mark.parametrize(
    ("top", "where", "expected"),
    [
        (
            {"requirements": [_req(), _req(), _req(status="finished")]},
            "requirements[2]", "status 'finished'",
        ),
        ({"requirements": [_req(origin="guessed")]}, "requirements[0]", "origin 'guessed'"),
        ({"requirements": [_req(title="x" * 241)]}, "requirements[0]", "240 characters"),
        (
            {"requirements": [_req(status="done", gap="g")]},
            "requirements[0]", "cannot have a gap",
        ),
        (
            {"requirements": [_req(), _req(links=[_link(), _link(kind="uses")])]},
            "requirements[1].links[1]", "link kind 'uses'",
        ),
        (
            {"requirements": [_req(links=[{"kind": "tested-by", "target": "x.db"}])]},
            "requirements[0].links[0]", "<db-file>#<node-id>",
        ),
        (
            {"requirements": [_req(links=[_link(fingerprint="abc", cleared_reason="r")])]},
            "requirements[0].links[0]", "64 lowercase hex",
        ),
        (
            {"known_issues": [_issue(), _issue(fingerprint=SHA_A)]},
            "known_issues[1]", "`checked_reason`",
        ),
        ({"known_issues": [_issue(id="bad id")]}, "known_issues[0]", "id 'bad id'"),
    ],
)
def test_a_value_the_model_refuses_is_a_decode_error_naming_its_position(
    top: dict[str, object], where: str, expected: str
) -> None:
    message = _refusal(**top)
    assert message.startswith(f"{where}: ")
    assert expected in message


def test_decode_refuses_a_bad_row_too() -> None:
    with pytest.raises(codec.DecodeError, match="did you mean 'title'"):
        codec.decode({"nodes": [], "requirements": [_req(titel="x")]})


def test_text_content_and_node_existence_are_not_checked() -> None:
    got = codec.decode({
        "nodes": [],
        "requirements": [_req(requirement="Fixed on 2026-01-01 (ACME-1).", links=[_link()])],
        "known_issues": [_issue(node="ghost")],
    })
    assert got.requirements[0].requirement == "Fixed on 2026-01-01 (ACME-1)."
    assert got.known_issues[0].node_id == "ghost"


# --- reject_unknown_keys -----------------------------------------------------
_ACCEPTED = ("title", "status", "why")


def _unknown_key_message(raw: Mapping[str, Any]) -> str:
    with pytest.raises(codec.DecodeError) as exc:
        codec.reject_unknown_keys(raw, _ACCEPTED, "row 3")
    return str(exc.value)


def test_a_close_unknown_key_gets_a_hint_and_the_accepted_keys() -> None:
    assert _unknown_key_message({"titel": "x"}) == (
        "row 3: unknown key 'titel', did you mean 'title'? "
        "Accepted keys: title, status, why."
    )


def test_an_unknown_key_with_no_close_match_gets_no_hint() -> None:
    assert _unknown_key_message({"zzz": "x"}) == (
        "row 3: unknown key 'zzz'. Accepted keys: title, status, why."
    )


def test_several_unknown_keys_are_all_named_in_order() -> None:
    raw = {"titel": 1, "status": 2, "zzz": 3, "statsu": 4}
    assert _unknown_key_message(raw) == (
        "row 3: unknown key 'titel', did you mean 'title'? "
        "unknown key 'zzz'. "
        "unknown key 'statsu', did you mean 'status'? "
        "Accepted keys: title, status, why."
    )


@pytest.mark.parametrize("raw", [{}, {"title": 1}, {"why": None, "status": "s", "title": "t"}])
def test_accepted_keys_pass_silently(raw: Mapping[str, Any]) -> None:
    assert codec.reject_unknown_keys(raw, _ACCEPTED, "row 3") is None


def test_a_mapping_that_is_not_a_dict_is_checked_the_same_way() -> None:
    assert codec.reject_unknown_keys(MappingProxyType({"why": 1}), _ACCEPTED, "row 3") is None
    assert "did you mean 'why'?" in _unknown_key_message(MappingProxyType({"whyy": 1}))


def test_a_key_that_is_not_a_string_is_refused_not_crashed_on() -> None:
    assert "unknown key '7'. " in _unknown_key_message({7: "x"})  # type: ignore[dict-item]


def test_no_private_alias_of_the_unknown_key_check_remains() -> None:
    assert not hasattr(codec, "_reject_unknown_keys")
