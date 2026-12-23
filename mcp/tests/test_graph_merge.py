"""Merging two versions of a graph by node, and stopping on a node both sides changed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from codebase_kg import graph_merge

BASE: dict[str, Any] = {
    "codebase": "demo",
    "root": "",
    "generated": "2026-12-01",
    "nodes": [
        {"id": "adder", "kind": "Python module", "description": "Adds.", "anchors": ["a.py#add"]},
        {"id": "ranker", "kind": "Python module", "description": "Ranks.", "anchors": ["r.py#rank"]},
        {"id": "report", "kind": "Python module", "description": "Reports.", "anchors": ["p.py#report"]},
    ],
    "sources": {"a.py": "aaa", "r.py": "rrr", "p.py": "ppp"},
}


def _doc(**changes: Any) -> dict[str, Any]:
    doc = json.loads(json.dumps(BASE))
    for key, value in changes.items():
        doc[key] = value
    return doc


def _node(doc: dict[str, Any], node_id: str, **fields: Any) -> dict[str, Any]:
    for node in doc["nodes"]:
        if node["id"] == node_id:
            node.update(fields)
    return doc


def test_changes_to_two_different_nodes_merge() -> None:
    ours = _node(_doc(), "adder", description="Adds two numbers.")
    theirs = _node(_doc(), "ranker", description="Ranks by score.")

    merged, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert conflicts == []
    by_id = {n["id"]: n for n in merged["nodes"]}
    assert by_id["adder"]["description"] == "Adds two numbers."
    assert by_id["ranker"]["description"] == "Ranks by score."
    assert by_id["report"]["description"] == "Reports."


def test_a_change_to_one_node_on_both_sides_stops_and_names_it() -> None:
    ours = _node(_doc(), "adder", description="Adds two numbers.")
    theirs = _node(_doc(), "adder", description="Sums a list.")

    _, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert conflicts == ["node:adder"]


def test_the_same_change_on_both_sides_merges_once() -> None:
    ours = _node(_doc(), "adder", description="Adds two numbers.")
    theirs = _node(_doc(), "adder", description="Adds two numbers.")

    merged, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert conflicts == []
    assert next(n for n in merged["nodes"] if n["id"] == "adder")["description"] == "Adds two numbers."


def test_an_edit_against_a_deletion_stops_and_names_the_node() -> None:
    ours = _node(_doc(), "report", description="Reports the total.")
    theirs = _doc()
    theirs["nodes"] = [n for n in theirs["nodes"] if n["id"] != "report"]

    _, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert conflicts == ["node:report"]


def test_a_node_added_on_one_side_is_kept() -> None:
    ours = _doc()
    ours["nodes"].append({"id": "new", "kind": "Python module", "description": "New.", "anchors": ["n.py#new"]})

    merged, conflicts = graph_merge.merge_documents(BASE, ours, _doc())

    assert conflicts == []
    assert "new" in {n["id"] for n in merged["nodes"]}


def test_baselines_merge_by_the_same_rule_and_are_never_restamped() -> None:
    ours = _doc(sources={"a.py": "AAA", "r.py": "rrr", "p.py": "ppp"})
    theirs = _doc(sources={"a.py": "aaa", "r.py": "RRR", "p.py": "ppp"})

    merged, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert conflicts == []
    assert merged["sources"] == {"a.py": "AAA", "r.py": "RRR", "p.py": "ppp"}


def test_a_baseline_both_sides_changed_differently_stops_and_names_the_path() -> None:
    ours = _doc(sources={"a.py": "AAA", "r.py": "rrr", "p.py": "ppp"})
    theirs = _doc(sources={"a.py": "BBB", "r.py": "rrr", "p.py": "ppp"})

    _, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert conflicts == ["source:a.py"]


def test_the_generated_stamp_never_conflicts() -> None:
    ours = _doc(generated="2026-12-20")
    theirs = _doc(generated="2026-12-21")

    _, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert conflicts == []


def test_requirements_merge_like_nodes() -> None:
    base = _doc(requirements=[{"id": "R1", "requirement": "x"}, {"id": "R2", "requirement": "y"}])
    ours = _doc(requirements=[{"id": "R1", "requirement": "x2"}, {"id": "R2", "requirement": "y"}])
    theirs = _doc(requirements=[{"id": "R1", "requirement": "x"}, {"id": "R2", "requirement": "y2"}])

    merged, conflicts = graph_merge.merge_documents(base, ours, theirs)

    assert conflicts == []
    assert {r["id"]: r["requirement"] for r in merged["requirements"]} == {"R1": "x2", "R2": "y2"}


def test_two_added_graphs_with_no_base_merge_or_name_the_clash() -> None:
    ours = {"codebase": "demo", "nodes": [{"id": "a", "description": "A."}]}
    theirs = {"codebase": "demo", "nodes": [{"id": "a", "description": "B."}, {"id": "b", "description": "B."}]}

    merged, conflicts = graph_merge.merge_documents({}, ours, theirs)

    assert conflicts == ["node:a"]
    assert [n["id"] for n in merged["nodes"]] == ["a", "b"]


def test_the_cli_writes_nothing_when_a_node_conflicts(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    files = {}
    for name, doc in (
        ("base", BASE),
        ("ours", _node(_doc(), "adder", description="Adds two numbers.")),
        ("theirs", _node(_doc(), "adder", description="Sums a list.")),
    ):
        files[name] = tmp_path / f"{name}.json"
        files[name].write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "merged.json"

    code = graph_merge.main(
        [str(files["ours"]), str(files["theirs"]), "--base", str(files["base"]), "-o", str(out)]
    )

    assert code == 1
    assert not out.exists()
    assert "node:adder" in capsys.readouterr().err


def test_the_cli_writes_the_merged_document_when_nodes_do_not_overlap(tmp_path: Path) -> None:
    files = {}
    for name, doc in (
        ("base", BASE),
        ("ours", _node(_doc(), "adder", description="Adds two numbers.")),
        ("theirs", _node(_doc(), "ranker", description="Ranks by score.")),
    ):
        files[name] = tmp_path / f"{name}.json"
        files[name].write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "merged.json"

    code = graph_merge.main(
        [str(files["ours"]), str(files["theirs"]), "--base", str(files["base"]), "-o", str(out)]
    )

    assert code == 0
    merged = json.loads(out.read_text(encoding="utf-8"))
    by_id = {n["id"]: n["description"] for n in merged["nodes"]}
    assert by_id == {"adder": "Adds two numbers.", "ranker": "Ranks by score.", "report": "Reports."}


def test_two_graph_databases_merge_and_build(tmp_path: Path) -> None:
    from codebase_kg import build

    def build_db(name: str, doc: dict[str, Any]) -> Path:
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        db = tmp_path / f"{name}.db"
        assert build.main([str(path), "-o", str(db), "--no-hash"]) == 0
        return db

    base_db = build_db("base", BASE)
    ours_db = build_db("ours", _node(_doc(), "adder", description="Adds two numbers."))
    theirs_db = build_db("theirs", _node(_doc(), "ranker", description="Ranks by score."))
    out = tmp_path / "merged.json"

    code = graph_merge.main(
        [str(ours_db), str(theirs_db), "--base", str(base_db), "-o", str(out)]
    )

    assert code == 0
    merged_db = tmp_path / "merged.db"
    assert build.main([str(out), "-o", str(merged_db), "--no-hash"]) == 0


def test_a_baseline_stays_while_a_merged_node_still_anchors_its_file() -> None:
    base = _doc(sources={"a.py": "aaa", "r.py": "rrr", "p.py": "ppp"})
    base["nodes"][0]["anchors"] = ["a.py#add", "r.py#shared"]
    ours = _doc(sources={"a.py": "aaa", "r.py": "rrr", "p.py": "ppp"})
    ours["nodes"] = [n for n in ours["nodes"] if n["id"] != "adder"]
    ours["nodes"][0]["anchors"] = ["p.py#report"]
    theirs = json.loads(json.dumps(base))
    theirs["nodes"].append({"id": "shared", "kind": "Python module", "description": "Shares r.py.", "anchors": ["r.py#shared"]})

    merged, conflicts = graph_merge.merge_documents(base, ours, theirs)

    assert conflicts == []
    assert merged["sources"]["r.py"] == "rrr"


def test_a_deleted_node_that_an_added_edge_still_names_stops_and_names_it() -> None:
    ours = _doc()
    ours["nodes"] = [n for n in ours["nodes"] if n["id"] != "report"]
    theirs = _node(_doc(), "adder", edges=["report"])

    _, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert "dangling:adder -> report" in conflicts


def test_a_known_issue_on_a_deleted_node_stops_and_names_it() -> None:
    ours = _doc()
    ours["nodes"] = [n for n in ours["nodes"] if n["id"] != "report"]
    theirs = _doc(known_issues=[{"id": "KI-2", "node_id": "report", "symptom": "x"}])

    _, conflicts = graph_merge.merge_documents(BASE, ours, theirs)

    assert "dangling:known_issue KI-2 -> report" in conflicts


def test_a_duplicate_node_id_is_refused_not_dropped() -> None:
    dupes = _doc()
    dupes["nodes"].append(dict(dupes["nodes"][0]))

    with pytest.raises(ValueError, match="duplicate nodes id"):
        graph_merge.merge_documents(BASE, dupes, _doc())


def test_a_null_requirements_list_is_read_as_empty() -> None:
    ours = _doc(requirements=None)

    merged, conflicts = graph_merge.merge_documents(BASE, ours, _doc(requirements=None))

    assert conflicts == []
    assert merged["requirements"] == []


def test_the_cli_refuses_a_missing_output_directory(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    files = {}
    for name, doc in (("base", BASE), ("ours", _doc()), ("theirs", _doc())):
        files[name] = tmp_path / f"{name}.json"
        files[name].write_text(json.dumps(doc), encoding="utf-8")

    code = graph_merge.main(
        [str(files["ours"]), str(files["theirs"]), "--base", str(files["base"]), "-o", str(tmp_path / "nope" / "m.json")]
    )

    assert code == 2
    assert "cannot write" in capsys.readouterr().err
