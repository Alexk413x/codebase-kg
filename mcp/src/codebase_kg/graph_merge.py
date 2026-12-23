"""Merge two versions of a code graph, one node at a time. Stdlib only.

    python -m codebase_kg.graph_merge OURS THEIRS --base BASE -o merged.json

A graph is a binary database, so git cannot merge two versions of it. This
merge works on the authoring JSON that `export` writes. It compares each item
against the common ancestor, `BASE`, and takes the side that changed:

- A node, requirement, known issue, or baseline that one side changed, and the
  other left alone, takes the change.
- A change that both sides made the same way is taken once.
- An item that both sides changed differently is a conflict. The merge stops,
  writes nothing, and names the item.
- A merged document that `build` refuses stops the merge the same way.

Baselines (`sources`) merge by the same rule and are never re-hashed here. A
baseline is a claim that someone read the file, so only the person who reads it
can move it.

`BASE` may be left out when both sides added the graph. Each input is a `.db`
file or an exported `.json`. `build` the merged file to finish the merge.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import cli, codec, writer

#: Collections keyed by `id`; each item is compared whole.
KEYED = ("nodes", "requirements", "known_issues")

#: Stamped by every build, so both sides always differ. The merge keeps ours.
VOLATILE = frozenset({"generated"})

#: Machine state, set from the file the merged document is built into.
MACHINE = frozenset({"exported_from"})

_ABSENT = object()


def _pick(base: Any, ours: Any, theirs: Any) -> tuple[Any, bool]:
    """The merged value of one item, and whether both sides changed it differently."""
    if ours == theirs:
        return ours, False
    if base == ours:
        return theirs, False
    if base == theirs:
        return ours, False
    return ours, True


def _items(doc: dict[str, Any], name: str, where: str) -> dict[str, Any]:
    """The items of one keyed collection, keyed by id. A bad document raises ValueError."""
    raw = doc.get(name) or []
    if not isinstance(raw, list) or any(not isinstance(i, dict) or not isinstance(i.get("id"), str) for i in raw):
        raise ValueError(f"{where}: {name} must be a list of objects that each have an id")
    ids = [i["id"] for i in raw]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ValueError(f"{where}: duplicate {name} id(s): {', '.join(dupes)}")
    return {i["id"]: i for i in raw}


def _sources(doc: dict[str, Any], where: str) -> dict[str, str]:
    raw = doc.get("sources") or {}
    if not isinstance(raw, dict):
        raise TypeError(f"{where}: sources must be an object of path to digest")
    return dict(raw)


def merge_documents(
    base: dict[str, Any], ours: dict[str, Any], theirs: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """The merged document, and the conflicts that stopped it.

    A conflict is named by its kind and key: `node:<id>`, `requirement:<id>`,
    `known_issue:<id>`, `source:<path>`, `meta:<field>`, or `dangling:<from> -> <to>`
    when a merged item names a node the merge removed. When there is any conflict,
    the document is still returned, but the caller must not write it.
    """
    conflicts: list[str] = []
    merged: dict[str, Any] = {}

    fields = set(base) | set(ours) | set(theirs)
    for field in sorted(fields - set(KEYED) - {"sources"} - MACHINE):
        value, clash = _pick(base.get(field, _ABSENT), ours.get(field, _ABSENT), theirs.get(field, _ABSENT))
        if clash and field not in VOLATILE:
            conflicts.append(f"meta:{field}")
        if value is not _ABSENT:
            merged[field] = value

    for name, label in (("nodes", "node"), ("requirements", "requirement"), ("known_issues", "known_issue")):
        b = _items(base, name, "base")
        o = _items(ours, name, "ours")
        t = _items(theirs, name, "theirs")
        items = []
        for key in sorted(set(b) | set(o) | set(t)):
            value, clash = _pick(b.get(key, _ABSENT), o.get(key, _ABSENT), t.get(key, _ABSENT))
            if clash:
                conflicts.append(f"{label}:{key}")
            if value is not _ABSENT:
                items.append(value)
        if items or name in ours or name in theirs or name in base:
            merged[name] = items

    node_ids = {n["id"] for n in merged.get("nodes", [])}
    for node in merged.get("nodes", []):
        for target in node.get("edges") or []:
            if target not in node_ids:
                conflicts.append(f"dangling:{node['id']} -> {target}")
    for issue in merged.get("known_issues", []):
        if issue.get("node") not in node_ids:
            conflicts.append(f"dangling:known_issue {issue['id']} -> {issue.get('node')}")
    for req in merged.get("requirements", []):
        for link in req.get("links") or []:
            if link.get("node") is not None and link["node"] not in node_ids:
                conflicts.append(f"dangling:requirement {req['id']} -> {link['node']}")

    # A baseline stays while a merged node still anchors its file. Only a file
    # no merged node anchors loses its baseline with the node that did.
    anchored = {a.split("#", 1)[0] for n in merged.get("nodes", []) for a in n.get("anchors") or []}
    b_src, o_src, t_src = _sources(base, "base"), _sources(ours, "ours"), _sources(theirs, "theirs")
    sources: dict[str, str] = {}
    for path in sorted(set(b_src) | set(o_src) | set(t_src)):
        value: Any
        value, clash = _pick(b_src.get(path, _ABSENT), o_src.get(path, _ABSENT), t_src.get(path, _ABSENT))
        if clash:
            conflicts.append(f"source:{path}")
        if value is _ABSENT and path in anchored:
            value = o_src.get(path, t_src.get(path, _ABSENT))
        if value is not _ABSENT:
            sources[path] = value
    if sources or "sources" in ours or "sources" in theirs:
        merged["sources"] = sources
    return merged, conflicts


def _load(path: Path, scratch: Path, label: str) -> dict[str, Any]:
    """The document a path holds: a `.json` as written, a `.db` exported to `scratch`."""
    if path.suffix == ".db":
        from . import export

        out = scratch / f"{label}.json"
        if export.main([str(path), "-o", str(out)]) != 0:
            raise ValueError(f"cannot export {path}")
        path = out
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise TypeError(f"{path} is not a graph document")
    return doc


def _build_refusal(merged: dict[str, Any], scratch: Path) -> str | None:
    """Why `build` would refuse `merged`, or None."""
    try:
        doc = codec.decode(merged)
        writer.build(
            scratch / "merged.db",
            doc.meta,
            doc.nodes,
            sources=doc.sources,
            requirements=doc.requirements,
            known_issues=doc.known_issues,
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        return str(exc)
    return None


def main(argv: list[str] | None = None) -> int:
    cli.use_utf8()
    ap = argparse.ArgumentParser(
        prog="kg_cli.py merge",
        description="Merge two versions of a code graph by node. Stops and names each node both sides changed.",
    )
    ap.add_argument("ours", help="this side's graph (.db or .json)")
    ap.add_argument("theirs", help="the other side's graph (.db or .json)")
    ap.add_argument("--base", help="the common ancestor (.db or .json); empty when left out")
    ap.add_argument("-o", "--out", required=True, help="write the merged JSON here")
    args = ap.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="kg-merge-") as tmp:
        scratch = Path(tmp)
        try:
            base = _load(Path(args.base), scratch, "base") if args.base else {}
            ours = _load(Path(args.ours), scratch, "ours")
            theirs = _load(Path(args.theirs), scratch, "theirs")
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            sys.stderr.write(f"[codebase-kg] cannot read a graph to merge: {exc}\n")
            return 2
        try:
            merged, conflicts = merge_documents(base, ours, theirs)
        except (ValueError, TypeError) as exc:
            sys.stderr.write(f"[codebase-kg] cannot merge: {exc}\n")
            return 2
        refusal = None if conflicts else _build_refusal(merged, scratch)

    if conflicts:
        sys.stderr.write(
            f"[codebase-kg] merge stopped: {len(conflicts)} item(s) changed on both sides. Nothing was written.\n"
        )
        for item in conflicts:
            sys.stderr.write(f"[codebase-kg]   {item}\n")
        sys.stderr.write(
            "[codebase-kg] To resolve one, make the same text in both exported JSON files, then merge again.\n"
        )
        return 1
    if refusal:
        sys.stderr.write(
            f"[codebase-kg] merge stopped: the merged graph does not build: {refusal}\n"
            "[codebase-kg] Nothing was written. Fix that row in the exported JSON files, then merge again.\n"
        )
        return 1
    try:
        Path(args.out).write_text(cli.dumps(merged, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"[codebase-kg] cannot write {args.out}: {exc}\n")
        return 2
    print(f"[codebase-kg] wrote {args.out}. Build it with: kg_cli.py build {args.out} -o <graph.db>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
