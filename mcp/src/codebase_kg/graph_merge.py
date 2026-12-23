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

Baselines (`sources`) merge by the same rule and are never re-hashed here. A
baseline is a claim that someone read the file, so only the person who reads it
can move it.

`BASE` may be left out when both sides added the graph. Each input is a `.db`
file or an exported `.json`. `build` the merged file to finish the merge.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import cli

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


def _keyed(doc: dict[str, Any], name: str) -> dict[str, Any]:
    return {item["id"]: item for item in doc.get(name, [])}


def merge_documents(
    base: dict[str, Any], ours: dict[str, Any], theirs: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """The merged document, and the conflicts that stopped it.

    A conflict is named by its kind and key: `node:<id>`, `requirement:<id>`,
    `known_issue:<id>`, `source:<path>`, or `meta:<field>`. When there is any
    conflict, the document is still returned, but the caller must not write it.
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
        b, o, t = _keyed(base, name), _keyed(ours, name), _keyed(theirs, name)
        items = []
        for key in sorted(set(b) | set(o) | set(t)):
            value, clash = _pick(b.get(key, _ABSENT), o.get(key, _ABSENT), t.get(key, _ABSENT))
            if clash:
                conflicts.append(f"{label}:{key}")
            if value is not _ABSENT:
                items.append(value)
        if items or name in ours or name in theirs or name in base:
            merged[name] = items

    sources: dict[str, str] = {}
    b, o, t = (dict(base.get("sources", {})), dict(ours.get("sources", {})), dict(theirs.get("sources", {})))
    for path in sorted(set(b) | set(o) | set(t)):
        value, clash = _pick(b.get(path, _ABSENT), o.get(path, _ABSENT), t.get(path, _ABSENT))
        if clash:
            conflicts.append(f"source:{path}")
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
    return json.loads(path.read_text(encoding="utf-8"))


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
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            sys.stderr.write(f"[codebase-kg] cannot read a graph to merge: {exc}\n")
            return 2

    merged, conflicts = merge_documents(base, ours, theirs)
    if conflicts:
        sys.stderr.write(
            f"[codebase-kg] merge stopped: {len(conflicts)} item(s) changed on both sides. Nothing was written.\n"
        )
        for item in conflicts:
            sys.stderr.write(f"[codebase-kg]   {item}\n")
        sys.stderr.write(
            "[codebase-kg] Resolve each one in the JSON of one side, then merge again.\n"
        )
        return 1
    Path(args.out).write_text(cli.dumps(merged, indent=2) + "\n", encoding="utf-8")
    print(f"[codebase-kg] wrote {args.out}. Build it with: kg_cli.py build {args.out} -o <graph.db>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
