"""`upsert_requirement`, `delete_requirement` and `confirm_requirement`. Stdlib only."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import closing
from dataclasses import asdict, fields, replace
from pathlib import Path
from typing import Any

from . import (
    clean,
    codec,
    edit_nodes,
    export,
    overlap,
    requirement_peers,
    staleness,
    writer,
)
from .edit_core import Change, EditError, apply
from .links import normalize_target
from .models import Requirement, RequirementLink
from .schema import REQUIREMENT_FTS_TABLE, REQUIREMENT_TABLE
from .store import CodeGraph, StoreError

PATCH_KEYS = tuple(f.name for f in fields(Requirement))
LINK_PATCH_KEYS = ("kind", "node", "target")
CONFIRM_ONLY_KEYS = ("fingerprint", "cleared_reason")
SIMILAR_LIMIT = 5

LinkKey = tuple[str, str]


def _by_id(conn: sqlite3.Connection) -> dict[str, Requirement]:
    return {r.id: r for r in export.read_requirements(conn)}


def _existing(conn: sqlite3.Connection, ids: list[str]) -> list[Requirement]:
    stored = _by_id(conn)
    missing = [i for i in ids if i not in stored]
    if missing:
        named = ", ".join(f"'{i}'" for i in missing)
        raise EditError(f"no requirement {named} in the graph. Nothing was written.")
    return [stored[i] for i in ids]


def _required_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EditError(f"a requirement id must be a non-empty string, not {value!r}")
    return value.strip()


def _refuse_repeats(ids: list[str]) -> None:
    repeated = sorted(i for i, count in Counter(ids).items() if count > 1)
    if repeated:
        raise EditError(
            f"the same requirement appears twice in one call: {', '.join(repeated)}. "
            "Nothing was written."
        )


def _end(link: RequirementLink) -> str:
    """The node id or the normalized target that `link` points at."""
    return link.node_id if link.node_id is not None else normalize_target(link.target or "")


def _key(link: RequirementLink) -> LinkKey:
    return link.kind, _end(link)


def _columns(requirement: Requirement) -> dict[str, Any]:
    row = asdict(requirement)
    del row["links"]
    return row


def _row_change(
    table: str, key: str, before: Mapping[str, Any] | None, after: Mapping[str, Any] | None
) -> list[Change]:
    old, new = before or {}, after or {}
    moved = {
        name: (old.get(name), new.get(name))
        for name in (before or after or {})
        if before is None or after is None or old[name] != new[name]
    }
    if not moved:
        return []
    action = "created" if before is None else "deleted" if after is None else "updated"
    return [Change(table, key, action, moved)]


def _changes(before: Requirement | None, after: Requirement | None) -> list[Change]:
    present = after or before
    assert present is not None
    req_id = present.id
    changes = _row_change(
        REQUIREMENT_TABLE,
        req_id,
        None if before is None else _columns(before),
        None if after is None else _columns(after),
    )
    old = {_key(x): asdict(x) for x in (before.links if before else [])}
    new = {_key(x): asdict(x) for x in (after.links if after else [])}
    for kind, end in sorted(old.keys() | new.keys()):
        changes += _row_change(
            "requirement_link",
            f"{req_id} {kind} {end}",
            old.get((kind, end)),
            new.get((kind, end)),
        )
    return changes


def _store(
    conn: sqlite3.Connection, before: Requirement | None, after: Requirement | None
) -> list[Change]:
    """Replace the rows of `before` with those of `after`, when the two differ."""
    changes = _changes(before, after)
    if not changes:
        return []
    if before is not None:
        conn.execute(f"DELETE FROM {REQUIREMENT_FTS_TABLE} WHERE req_id = ?", (before.id,))
        # `requirement_link` rows cascade.
        conn.execute(f"DELETE FROM {REQUIREMENT_TABLE} WHERE id = ?", (before.id,))
    if after is not None:
        writer.insert_requirements(conn, [after])
    return changes


def _check_keys(raw: Mapping[str, Any], accepted: tuple[str, ...], where: str) -> None:
    for key in CONFIRM_ONLY_KEYS:
        if key in raw:
            raise EditError(
                f"{where}: `{key}` is written only by kg_confirm_requirement, "
                "so leave it out. Nothing was written."
            )
    edit_nodes.reject_unknown(raw, accepted, where)


def _items(raw: object, name: str) -> list[Any]:
    if isinstance(raw, (str, Mapping)) or not isinstance(raw, Iterable):
        raise EditError(f"`{name}` must be a list")
    items = list(raw)
    if not items:
        raise EditError(f"`{name}` is empty, so there is nothing to do")
    return items


def _patch_id(patch: object) -> str:
    if not isinstance(patch, Mapping):
        raise EditError(f"a requirement must be an object, not {patch!r}")
    return _required_id(patch.get("id"))


def _patches(raw: object) -> dict[str, Mapping[str, Any]]:
    """The patches keyed by requirement id, in call order."""
    patches = _items(raw, "requirements")
    ids = [_patch_id(patch) for patch in patches]
    _refuse_repeats(ids)
    for req_id, patch in zip(ids, patches):
        _check_keys(patch, PATCH_KEYS, f"requirement '{req_id}'")
    return dict(zip(ids, patches))


def _link_values(raw: object, where: str) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise EditError(f"{where}: `links` must be a list")
    values: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise EditError(f"{where}: link {item!r} must be an object")
        _check_keys(item, LINK_PATCH_KEYS, f"{where}, link {dict(item)!r}")
        link = dict(item)
        if isinstance(link.get("target"), str):
            link["target"] = normalize_target(link["target"])
        values.append(link)
    return values


def _decode(values: Mapping[str, Any], where: str) -> Requirement:
    try:
        [requirement] = codec.decode({"nodes": [], "requirements": [values]}).requirements
    except codec.DecodeError as exc:
        raise EditError(f"{where}: {exc}") from exc
    return requirement


def _keep_confirmations(
    wanted: list[RequirementLink], stored: list[RequirementLink], where: str
) -> list[RequirementLink]:
    known = {_key(x): x for x in stored}
    kept: dict[LinkKey, RequirementLink] = {}
    for link in wanted:
        key = _key(link)
        if key in kept:
            raise EditError(f"{where}: the {key[0]} link to '{key[1]}' is listed twice")
        kept[key] = known.get(key, link)
    return list(kept.values())


def _merge(current: Requirement | None, patch: Mapping[str, Any], req_id: str) -> Requirement:
    """The requirement as it will be: `current` with the supplied keys applied."""
    where = f"requirement '{req_id}'"
    values: dict[str, Any] = {} if current is None else _columns(current)
    values.update({key: value for key, value in patch.items() if key != "links"})
    values["id"] = req_id
    if "links" in patch:
        values["links"] = _link_values(patch["links"], where)
    decoded = _decode(values, where)
    stored = [] if current is None else current.links
    if "links" not in patch:
        return replace(decoded, links=stored)
    return replace(decoded, links=_keep_confirmations(decoded.links, stored, where))


def _check_writable(
    conn: sqlite3.Connection, requirement: Requirement, known_ids: set[str]
) -> None:
    where = f"requirement '{requirement.id}'"
    problems = clean.requirement_problems(requirement, known_ids)
    if problems:
        raise EditError(f"{where}: {'; '.join(problems)}")
    for link in requirement.links:
        if link.node_id is None:
            continue
        if conn.execute("SELECT 1 FROM node WHERE id = ?", (link.node_id,)).fetchone() is None:
            raise EditError(
                f"{where} links to node '{link.node_id}', which is not in the graph"
            )


def upsert_requirement(
    path: str | Path, requirements: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    """Create or update requirements. Only the keys supplied are touched.

    `links`, when supplied, replaces the list, and a link kept unchanged keeps
    its fingerprint. One rejected requirement writes none of them. Returns
    `apply`'s result plus `similar`, keyed by requirement id.
    """
    patches = _patches(requirements)
    similar: dict[str, list[dict[str, object]]] = {}

    def mutate(conn: sqlite3.Connection) -> list[Change]:
        changes = edit_nodes.ensure_requirement_tables(conn)
        stored = _by_id(conn)
        written: list[Requirement] = []
        for req_id, patch in patches.items():
            current = stored.get(req_id)
            merged = _merge(current, patch, req_id)
            _check_writable(conn, merged, stored.keys() | patches.keys())
            changes += _store(conn, current, merged)
            written.append(merged)
        # After every write, so that each result covers the whole batch.
        for r in written:
            similar[r.id] = overlap.nearest(
                conn, r.title, r.requirement, limit=SIMILAR_LIMIT, exclude_id=r.id
            )
        return changes

    out = apply(path, mutate)
    out["similar"] = similar
    return out


def _delete_ids(raw: object) -> list[str]:
    ids = [_required_id(item) for item in _items(raw, "ids")]
    _refuse_repeats(ids)
    return sorted(ids)


def _citations(conn: sqlite3.Connection, ids: list[str]) -> list[dict[str, Any]]:
    """The requirements and known issues outside `ids` whose text cites one of `ids`.

    A text cites an id when it passes the text contract only while that id exists
    (SCHEMA.md §14.2), so deleting the id leaves a ticket ref behind.
    """
    gone = set(ids)
    requirements = export.read_requirements(conn)
    known = {r.id for r in requirements}
    texts: list[tuple[str, str, Callable[[Collection[str]], list[str]]]] = [
        ("requirement", r.id, lambda k, r=r: clean.requirement_problems(r, k))
        for r in requirements
        if r.id not in gone
    ]
    texts += [
        ("known_issue", i.id, lambda k, i=i: clean.known_issue_problems(i, k))
        for i in export.read_known_issues(conn)
    ]
    found = []
    for kind, row_id, problems in texts:
        now = problems(known)
        cited = [i for i in ids if problems(known - {i}) != now]
        if cited:
            found.append({"kind": kind, "id": row_id, "cites": cited})
    return found


def _citation_refusal(citations: list[dict[str, Any]]) -> str:
    named = "; ".join(
        f"{c['kind'].replace('_', ' ')} '{c['id']}' cites {', '.join(c['cites'])}"
        for c in citations
    )
    return (
        f"deleting these ids would leave their citations as ticket refs: {named}. "
        "Change the citing text first, then delete. Nothing was written."
    )


def _read_committed(
    path: Path, ids: list[str]
) -> tuple[list[Requirement], list[dict[str, Any]]]:
    try:
        CodeGraph(path).close()  # refuses a file that is not a graph this server speaks
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return _existing(conn, ids), _citations(conn, ids)
    except (StoreError, sqlite3.Error) as exc:
        raise EditError(f"cannot preview the delete: {exc}") from exc


def delete_requirement(
    path: str | Path, ids: Iterable[str], *, dry_run: bool = True
) -> dict[str, Any]:
    """Delete requirements and their links, after showing them unless `dry_run` is false.

    Refused while a remaining requirement or known issue cites a deleted id in its
    text, because the citation would turn into a ticket ref.
    """
    wanted = _delete_ids(ids)
    if dry_run:
        doomed, citations = _read_committed(Path(path), wanted)
        return {
            "ok": True,
            "written": False,
            "dry_run": True,
            "path": Path(path).as_posix(),
            "would_delete": [
                {"requirement": _columns(r), "links": [asdict(link) for link in r.links]}
                for r in doomed
            ],
            "cited_by": citations,
            "next": (
                "call again with dry_run=false to apply"
                if not citations
                else "change the citing text first; the delete is refused while it cites these ids"
            ),
        }

    def mutate(conn: sqlite3.Connection) -> list[Change]:
        changes = edit_nodes.ensure_requirement_tables(conn)
        doomed = _existing(conn, wanted)
        citations = _citations(conn, wanted)
        if citations:
            raise EditError(_citation_refusal(citations))
        for requirement in doomed:
            changes += _store(conn, requirement, None)
        return changes

    out = apply(path, mutate)
    out["dry_run"] = False
    return out


def _link_names(links: object) -> list[str] | None:
    if links is None:
        return None
    if not isinstance(links, (list, tuple)) or not all(isinstance(x, str) for x in links):
        raise EditError("`links` must be a list of node ids or targets")
    if not links:
        raise EditError("`links` is empty; omit it to confirm every link")
    return list(links)


def _selected(requirement: Requirement, names: list[str] | None) -> list[RequirementLink]:
    where = f"requirement '{requirement.id}'"
    if not requirement.links:
        raise EditError(f"{where} has no links to confirm")
    if names is None:
        return requirement.links
    chosen: set[LinkKey] = set()
    for name in names:
        found = {
            _key(link)
            for link in requirement.links
            if _end(link) == (name.strip() if link.target is None else normalize_target(name))
        }
        if not found:
            ends = ", ".join(sorted({_end(link) for link in requirement.links}))
            raise EditError(f"{where}: '{name}' is not a link of it. Its links: {ends}")
        chosen |= found
    return [link for link in requirement.links if _key(link) in chosen]


def _current_fingerprint(
    conn: sqlite3.Connection,
    requirement: Requirement,
    link: RequirementLink,
    graph: Path,
    base: Path | None,
) -> str | None:
    if link.target is not None:
        return requirement_peers.target_fingerprint(requirement, link.target, graph)[1]
    node = edit_nodes.read_node(conn, link.node_id or "")
    if base is None or node is None:
        return None
    return staleness.current_link_fingerprint(requirement, node, base)


def _state(
    requirement: Requirement, link: RequirementLink, current: str | None, graph: Path
) -> str:
    if link.target is not None:
        return requirement_peers.target_link_state(link, requirement, graph)
    return staleness.link_state(link.fingerprint, current)


def _confirm_links(
    conn: sqlite3.Connection,
    requirement: Requirement,
    names: list[str] | None,
    reason: str,
    graph: Path,
) -> tuple[Requirement, list[dict[str, str]]]:
    """`requirement` with the named links confirmed, and each one's state before and after.

    A link with no current fingerprint stays as stored.
    """
    base = edit_nodes.source_base(conn, graph.resolve().parent)
    confirmed: dict[LinkKey, RequirementLink] = {}
    reports: list[dict[str, str]] = []
    for link in _selected(requirement, names):
        fingerprint = _current_fingerprint(conn, requirement, link, graph, base)
        after = link
        if fingerprint is not None:
            after = replace(link, fingerprint=fingerprint, cleared_reason=reason)
            confirmed[_key(link)] = after
        reports.append(
            {
                "kind": link.kind,
                "node" if link.target is None else "target": _end(link),
                "state_before": _state(requirement, link, fingerprint, graph),
                "state_after": _state(requirement, after, fingerprint, graph),
            }
        )
    if not confirmed:
        stuck = ", ".join(
            f"{r.get('node') or r.get('target')} ({r['state_before']})" for r in reports
        )
        raise EditError(
            f"requirement '{requirement.id}': no selected link can be fingerprinted "
            f"from here: {stuck}. Nothing was written."
        )
    links = [confirmed.get(_key(x), x) for x in requirement.links]
    return replace(requirement, links=links), reports


def confirm_requirement(
    path: str | Path, id: str, reason: str, links: list[str] | None = None
) -> dict[str, Any]:
    """Store the current fingerprint and `reason` on the named links, or on all of them.

    A link that cannot be fingerprinted from here keeps its stored columns and is
    reported with its state. The call is refused when that is true of every
    selected link. Returns `apply`'s result plus `links`.
    """
    graph = Path(path)
    req_id = _required_id(id)
    evidence = edit_nodes.require_reason(reason, f"requirement '{req_id}'")
    names = _link_names(links)
    reports: list[dict[str, str]] = []

    def mutate(conn: sqlite3.Connection) -> list[Change]:
        changes = edit_nodes.ensure_requirement_tables(conn)
        [current] = _existing(conn, [req_id])
        updated, states = _confirm_links(conn, current, names, evidence, graph)
        reports.extend(states)
        return changes + _store(conn, current, updated)

    out = apply(graph, mutate)
    out["links"] = reports
    return out
