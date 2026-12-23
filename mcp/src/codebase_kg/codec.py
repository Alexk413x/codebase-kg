"""The JSON interchange shape. Stdlib only.

An agent cannot write SQLite with an editor, so JSON is how a graph is authored:
`/codebase-kg:build` and `/codebase-kg:refresh` produce this document and hand it
to `python -m codebase_kg.build`, which validates it and writes the store.

`export.py` emits the same shape, so a refresh is export → edit → build, and the
round trip is lossless.

The JSON is a *transport*, not a second source of truth. It is not committed;
`code_graph.db` is.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from typing import Any, TypeVar

from .links import ExternalLink, LinkError, dedupe
from .models import (
    Anchor,
    KnownIssue,
    Meta,
    Node,
    Reference,
    ReferenceFormatError,
    Requirement,
    RequirementFormatError,
    RequirementLink,
    slashes,
)

_SHA256 = re.compile(r"[0-9a-f]{64}")

# Keys of the top-level document that are graph config rather than node data.
_META_KEYS = ("codebase", "root", "counterpart", "language", "generated", "covers", "exempt")
_DATA_KEYS = ("nodes", "requirements", "known_issues", "extra", "sources", "exported_from")

_Row = TypeVar("_Row", Requirement, RequirementLink, KnownIssue)


class DecodeError(ValueError):
    """The JSON document is not a graph this can build."""


@dataclass(frozen=True)
class Decoded:
    meta: Meta
    nodes: list[Node]
    sources: dict[str, str]
    requirements: list[Requirement]
    known_issues: list[KnownIssue]
    exported_from: str | None = None  # the graph file's digest when the export was read


def to_dict(
    meta: Meta,
    nodes: list[Node],
    sources: dict[str, str] | None = None,
    requirements: list[Requirement] | None = None,
    known_issues: list[KnownIssue] | None = None,
    exported_from: str | None = None,
) -> dict[str, Any]:
    # Both shapes are defined once, on the model. Restating the field list here
    # is how an added field silently stops round-tripping: a test that feeds
    # `to_dict` straight into `decode` cannot notice a field that `to_dict`
    # never emitted in the first place.
    doc: dict[str, Any] = dict(meta.to_dict())
    if meta.extra:
        doc["extra"] = dict(meta.extra)
    doc["nodes"] = [_node_to_dict(n) for n in nodes]
    if requirements:
        doc["requirements"] = [
            _requirement_to_dict(r) for r in sorted(requirements, key=lambda r: r.id)
        ]
    if known_issues:
        doc["known_issues"] = [
            _row_to_dict(asdict(k)) for k in sorted(known_issues, key=lambda k: k.id)
        ]
    # Carried through the round trip so a refresh keeps the baselines it did not
    # re-verify. Emitted last and keyed by path — it is machine-maintained data
    # an author reads past, not something anyone edits by hand.
    if sources:
        doc["sources"] = dict(sorted(sources.items()))
    if exported_from:
        doc["exported_from"] = exported_from
    return doc


def _node_to_dict(n: Node) -> dict[str, Any]:
    d = dict(n.to_dict())
    if not n.section:
        d.pop("section", None)
    return d


def _requirement_to_dict(r: Requirement) -> dict[str, Any]:
    d = asdict(r)
    d["links"] = [_link_to_dict(link) for link in d["links"]]
    return d


def _link_to_dict(link: dict[str, Any]) -> dict[str, Any]:
    unused = "target" if link["target"] is None else "node_id"
    return _row_to_dict({k: v for k, v in link.items() if k != unused})


def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {_json_key(k): v for k, v in row.items()}


def _json_key(field_name: str) -> str:
    return "node" if field_name == "node_id" else field_name


def decode(doc: Any) -> Decoded:
    """Parse an interchange document. Raises `DecodeError` with a usable message.

    The messages matter more than usual here: the author is an agent that just
    generated the file, and a precise complaint ("node 3: `anchors` must be a
    list of strings") is what lets it fix the document rather than start over.
    """
    if not isinstance(doc, dict):
        raise DecodeError("top level must be an object")
    raw_nodes = doc.get("nodes")
    if not isinstance(raw_nodes, list):
        raise DecodeError("`nodes` must be a list")

    meta = Meta(
        codebase=_str(doc, "codebase"),
        root=_str(doc, "root"),
        counterpart=_str(doc, "counterpart") or None,
        language=_str(doc, "language") or None,
        generated=_str(doc, "generated"),
        covers=_str_list(doc, "covers", "meta"),
        exempt=_str_list(doc, "exempt", "meta"),
    )
    # Nested meta used to build cleanly into a graph with no root, which makes
    # every anchor comparison in the hooks miss silently.
    if isinstance(doc.get("meta"), dict):
        raise DecodeError(
            "`meta` fields belong at the top level, not nested under a `meta` object — "
            "move codebase / root / generated / language / counterpart / covers / exempt "
            "up one level, beside `nodes`"
        )

    extra = doc.get("extra")
    if isinstance(extra, dict):
        meta.extra = {str(k): str(v) for k, v in extra.items()}
    # Anything else at the top level is config the author invented; carry it
    # rather than dropping it silently. `_`-prefixed keys are the exception —
    # they are comments (the authoring template uses them) and are ignored.
    for key, value in doc.items():
        if key in _META_KEYS or key in _DATA_KEYS or str(key).startswith("_"):
            continue
        if isinstance(value, (str, int, float)):
            meta.extra.setdefault(str(key), str(value))
        else:
            # A structured value cannot become an `extra` string; dropping it
            # silently is how the nested-meta case hid.
            raise DecodeError(
                f"`{key}` is not a known top-level key and its value is not a scalar, "
                "so it cannot be carried as config — remove it, or move its contents "
                "to the keys they belong to"
            )

    raw_sources = doc.get("sources")
    sources: dict[str, str] = {}
    if isinstance(raw_sources, dict):
        # A malformed digest is dropped rather than rejected: a bad baseline is
        # recoverable (the next build re-hashes that file) whereas failing the
        # whole build over machine-written data the author never touched is not
        # a useful place to be strict.
        sources = {
            slashes(str(k)): v
            for k, v in raw_sources.items()
            if isinstance(v, str) and _SHA256.fullmatch(v)
        }

    return Decoded(
        meta=meta,
        nodes=[_node_from_dict(raw, i) for i, raw in enumerate(raw_nodes)],
        sources=sources,
        requirements=[
            requirement_from_dict(raw, f"requirements[{i}]")
            for i, raw in enumerate(_rows(doc, "requirements"))
        ],
        known_issues=[
            known_issue_from_dict(raw, f"known_issues[{i}]")
            for i, raw in enumerate(_rows(doc, "known_issues"))
        ],
        exported_from=doc.get("exported_from") if isinstance(doc.get("exported_from"), str) else None,
    )


def _rows(raw: dict[str, Any], key: str, where: str = "") -> list[Any]:
    value = raw.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        prefix = f"{where}: " if where else ""
        raise DecodeError(f"{prefix}`{key}` must be a list")
    return value


def requirement_from_dict(raw: Any, where: str) -> Requirement:
    values = _row_values(raw, Requirement, where, ("id", "title", "requirement", "origin"))
    values["links"] = [
        _link_from_dict(link, f"{where}.links[{i}]")
        for i, link in enumerate(_rows(raw, "links", where))
    ]
    return _row(Requirement, values, where)


def _link_from_dict(raw: Any, where: str) -> RequirementLink:
    values = _row_values(raw, RequirementLink, where, ("kind",))
    if ("node_id" in values) == ("target" in values):
        raise DecodeError(f"{where}: a link needs exactly one of `node` and `target`")
    return _row(RequirementLink, values, where)


def known_issue_from_dict(raw: Any, where: str) -> KnownIssue:
    values = _row_values(raw, KnownIssue, where, ("id", "node", "symptom"))
    return _row(KnownIssue, values, where)


def _row_values(
    raw: Any, model: type[_Row], where: str, required: tuple[str, ...]
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise DecodeError(f"{where}: must be an object")
    reject_unknown_keys(raw, tuple(_json_key(f.name) for f in fields(model)), where)
    for key in required:
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise DecodeError(f"{where}: `{key}` is required and must be a non-empty string")

    # Not stripped, unlike node text: requirement text is an input to the link fingerprint.
    values: dict[str, Any] = {}
    for f in fields(model):
        key = _json_key(f.name)
        value = raw.get(key)
        if f.name == "links" or value is None:
            continue
        if not isinstance(value, str):
            raise DecodeError(f"{where}: `{key}` must be a string")
        values[f.name] = value
    return values


def reject_unknown_keys(raw: Mapping[str, Any], accepted: tuple[str, ...], where: str) -> None:
    found = []
    for key in (str(k) for k in raw if k not in accepted):
        close = difflib.get_close_matches(key, accepted, n=1)
        hint = f", did you mean {close[0]!r}?" if close else "."
        found.append(f"unknown key {key!r}{hint}")
    if found:
        raise DecodeError(f"{where}: {' '.join(found)} Accepted keys: {', '.join(accepted)}.")


def _row(model: type[_Row], values: dict[str, Any], where: str) -> _Row:
    try:
        return model(**values)
    except RequirementFormatError as exc:
        raise DecodeError(f"{where}: {exc}") from exc


def _str(doc: dict[str, Any], key: str) -> str:
    value = doc.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise DecodeError(f"`{key}` must be a string")
    return value.strip()


def _node_from_dict(raw: Any, index: int) -> Node:
    where = f"node {index}"
    if not isinstance(raw, dict):
        raise DecodeError(f"{where}: must be an object")
    node_id = raw.get("id")
    if not isinstance(node_id, str) or not node_id.strip():
        raise DecodeError(f"{where}: `id` is required and must be a non-empty string")
    where = f"node '{node_id}'"

    kind = raw.get("kind", "")
    if not isinstance(kind, str):
        raise DecodeError(f"{where}: `kind` must be a string")
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise DecodeError(f"{where}: `description` must be a string")

    return Node(
        id=node_id.strip(),
        kind=kind.strip(),
        description=description.strip(),
        anchors=[Anchor.parse(a) for a in _str_list(raw, "anchors", where)],
        edges=_str_list(raw, "edges", where),
        section=_opt_str(raw, "section", where) or "",
        parity=_opt_str(raw, "parity", where),
        counterpart=_opt_str(raw, "counterpart", where),
        divergence=_opt_str(raw, "divergence", where),
        links=_links(raw, where),
        references=_references(raw, where),
    )


def _links(raw: dict[str, Any], where: str) -> list[ExternalLink]:
    """`external_links`, accepting either `"db#id"` or `{"target", "kind"}`.

    A bare string is what a hand-authored document reaches for and it means
    kind-unspecified, which is exactly what a link written without a kind is.
    `dedupe` runs here rather than at insert time so a conflict is named against
    the node the author can find, instead of arriving as an IntegrityError that
    identifies neither kind.
    """
    value = raw.get("external_links") or []
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, list):
        raise DecodeError(f"{where}: `external_links` must be a list")
    try:
        return dedupe(ExternalLink.parse(item) for item in value)
    except LinkError as exc:
        raise DecodeError(f"{where}: {exc}") from exc


def _references(raw: dict[str, Any], where: str) -> list[Reference]:
    """`references`, each a bare URL or `{"url", "kind", "title", "path", "symbol"}`."""
    value = raw.get("references") or []
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, list):
        raise DecodeError(f"{where}: `references` must be a list")
    try:
        return [Reference.parse(item) for item in value]
    except ReferenceFormatError as exc:
        raise DecodeError(f"{where}: {exc}") from exc


def _str_list(raw: dict[str, Any], key: str, where: str) -> list[str]:
    value = raw.get(key, [])
    if value in (None, ""):
        return []
    if isinstance(value, str):
        # A single string where a list belongs is a common slip; accept it
        # rather than failing a whole build over punctuation.
        return [value.strip()] if value.strip() else []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise DecodeError(f"{where}: `{key}` must be a list of strings")
    return [v.strip() for v in value if v.strip()]


def _opt_str(raw: dict[str, Any], key: str, where: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise DecodeError(f"{where}: `{key}` must be a string")
    return value.strip() or None
