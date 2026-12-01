"""`upsert_known_issue`, `delete_known_issue` and `confirm_known_issue`. Stdlib only."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import asdict, fields, replace
from pathlib import Path
from typing import Any

from . import codec, edit_nodes, staleness, writer
from .edit_core import Change, EditError, apply
from .models import KnownIssue, Node, RequirementFormatError
from .schema import KNOWN_ISSUE_TABLE, has_known_issue_table
from .store import CodeGraph, StoreError

UPSERT_KEYS = ("id", "node", "symptom", "workaround", "url")
_CONFIRM_ONLY_KEYS = ("fingerprint", "checked_reason")


def _required_id(raw: object) -> str:
    issue_id = str(raw or "").strip()
    if not issue_id:
        raise EditError("a known issue needs an `id`. Nothing was written.")
    return issue_id


def _find(conn: sqlite3.Connection, issue_id: str) -> KnownIssue | None:
    if not has_known_issue_table(conn):
        return None
    row = conn.execute(
        f"SELECT * FROM {KNOWN_ISSUE_TABLE} WHERE id = ?", (issue_id,)
    ).fetchone()
    try:
        return None if row is None else KnownIssue.from_row(row)
    except RequirementFormatError as exc:
        raise EditError(f"{exc}. Nothing was written.") from exc


def _existing(conn: sqlite3.Connection, issue_id: str) -> KnownIssue:
    issue = _find(conn, issue_id)
    if issue is None:
        raise EditError(f"no such known issue: {issue_id}. Nothing was written.")
    return issue


def _node_of(conn: sqlite3.Connection, issue: KnownIssue) -> Node:
    node = edit_nodes.read_node(conn, issue.node_id)
    if node is None:
        raise EditError(
            f"known issue '{issue.id}': node '{issue.node_id}' is not in the graph. "
            "Nothing was written."
        )
    return node


def _merged(
    current: KnownIssue | None, issue_id: str, patch: Mapping[str, Any]
) -> KnownIssue:
    row: dict[str, Any] = {}
    if current is not None:
        row = asdict(current)
        row["node"] = row.pop("node_id")
    row.update(patch)
    row["id"] = issue_id
    if current is not None and row["node"] != current.node_id:
        row["fingerprint"] = None
        row["checked_reason"] = ""
    try:
        [issue] = codec.decode({"nodes": [], "known_issues": [row]}).known_issues
    except codec.DecodeError as exc:
        reason = str(exc).removeprefix("known_issues[0]: ")
        raise EditError(f"known issue '{issue_id}': {reason}. Nothing was written.") from exc
    return issue


def _delete_row(conn: sqlite3.Connection, issue_id: str) -> None:
    conn.execute(f"DELETE FROM {KNOWN_ISSUE_TABLE} WHERE id = ?", (issue_id,))


def _store(
    conn: sqlite3.Connection, before: KnownIssue | None, after: KnownIssue
) -> list[Change]:
    if before == after:
        return []
    _delete_row(conn, after.id)
    writer.insert_known_issues(conn, [after])
    return [_change(before, after)]


def _change(before: KnownIssue | None, after: KnownIssue | None) -> Change:
    old = {} if before is None else asdict(before)
    new = {} if after is None else asdict(after)
    action = "created" if before is None else "deleted" if after is None else "updated"
    moved = {
        f.name: (old.get(f.name), new.get(f.name))
        for f in fields(KnownIssue)
        if old.get(f.name) != new.get(f.name) and f.name != "id"
    }
    return Change(KNOWN_ISSUE_TABLE, (old or new)["id"], action, moved)


def _refuse_repeated(ids: list[str]) -> None:
    repeated = sorted(i for i, count in Counter(ids).items() if count > 1)
    if repeated:
        raise EditError(
            f"the same known issue appears twice in one call: {', '.join(repeated)}. "
            "Nothing was written."
        )


def _checked_id(patch: object) -> str:
    if not isinstance(patch, Mapping):
        raise EditError(f"a known issue must be an object, not {patch!r}. Nothing was written.")
    issue_id = _required_id(patch.get("id"))
    where = f"known issue '{issue_id}'"
    claimed = [f"`{key}`" for key in _CONFIRM_ONLY_KEYS if key in patch]
    if claimed:
        raise EditError(
            f"{where}: only kg_confirm_known_issue writes {' and '.join(claimed)} "
            "(SCHEMA.md §14.4). Nothing was written."
        )
    edit_nodes.reject_unknown(patch, UPSERT_KEYS, where)
    return issue_id


def upsert_known_issue(
    path: str | Path, known_issues: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    """Create or update known issues. Only the keys supplied change."""
    patches = list(known_issues)
    if not patches:
        raise EditError("no known issues given")
    ids = [_checked_id(patch) for patch in patches]
    _refuse_repeated(ids)

    def mutate(conn: sqlite3.Connection) -> list[Change]:
        changes = edit_nodes.ensure_requirement_tables(conn)
        for issue_id, patch in zip(ids, patches):
            current = _find(conn, issue_id)
            issue = _merged(current, issue_id, patch)
            _node_of(conn, issue)
            changes += _store(conn, current, issue)
        return changes

    return apply(path, mutate)


def _all_existing(conn: sqlite3.Connection, ids: list[str]) -> list[KnownIssue]:
    found = {issue_id: _find(conn, issue_id) for issue_id in ids}
    missing = [issue_id for issue_id, issue in found.items() if issue is None]
    if missing:
        raise EditError(f"no such known issue: {', '.join(missing)}. Nothing was deleted.")
    return [issue for issue in found.values() if issue is not None]


def _preview(path: Path, ids: list[str]) -> dict[str, Any]:
    try:
        CodeGraph(path).close()  # refuses a file that is not a graph this server speaks
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            issues = _all_existing(conn, ids)
    except (StoreError, sqlite3.Error) as exc:
        raise EditError(f"cannot preview the delete: {exc}") from exc
    return {
        "ok": True,
        "written": False,
        "dry_run": True,
        "path": path.as_posix(),
        "would_delete": [asdict(issue) for issue in issues],
        "notes": [],
        "next": "call again with dry_run=false to apply",
    }


def delete_known_issue(
    path: str | Path, ids: Iterable[str], *, dry_run: bool = True
) -> dict[str, Any]:
    """Delete known issues. `dry_run` returns their rows and writes nothing."""
    if isinstance(ids, str):
        raise EditError(f"`ids` must be a list of known issue ids, not the string {ids!r}")
    wanted = [_required_id(i) for i in ids]
    if not wanted:
        raise EditError("no known issue ids given")
    _refuse_repeated(wanted)
    wanted.sort()
    if dry_run:
        return _preview(Path(path), wanted)

    def mutate(conn: sqlite3.Connection) -> list[Change]:
        changes = edit_nodes.ensure_requirement_tables(conn)
        for issue in _all_existing(conn, wanted):
            _delete_row(conn, issue.id)
            changes.append(_change(issue, None))
        return changes

    out = apply(path, mutate)
    out["dry_run"] = False
    return out


def _unfingerprintable(issue_id: str, node: Node, why: str) -> EditError:
    return EditError(
        f"known issue '{issue_id}': cannot fingerprint node '{node.id}' because {why}. "
        "Nothing was written."
    )


def confirm_known_issue(
    path: str | Path,
    id: str,
    reason: str,
) -> dict[str, Any]:
    """Record that the defect still exists, against the files its node anchors now."""
    issue_id = _required_id(id)
    evidence = edit_nodes.require_reason(reason, f"known issue '{issue_id}'")
    graph_dir = Path(path).resolve().parent
    states: dict[str, str] = {}

    def mutate(conn: sqlite3.Connection) -> list[Change]:
        changes = edit_nodes.ensure_requirement_tables(conn)
        current = _existing(conn, issue_id)
        node = _node_of(conn, current)
        base = edit_nodes.source_base(conn, graph_dir)
        if base is None:
            raise _unfingerprintable(issue_id, node, "no source tree was found for the graph")
        fingerprint = staleness.current_known_issue_fingerprint(node, base)
        if fingerprint is None:
            raise _unfingerprintable(issue_id, node, "a file it anchors cannot be read")
        checked = replace(current, fingerprint=fingerprint, checked_reason=evidence)
        states["state_before"] = staleness.known_issue_state(current, node, base)
        states["state_after"] = staleness.known_issue_state(checked, node, base)
        return changes + _store(conn, current, checked)

    return {**apply(path, mutate), **states}
