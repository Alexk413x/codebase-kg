"""Build a `code_graph.db` from nodes. Stdlib only.

The build is **transactional and deterministic**:

- Transactional — everything happens inside one transaction against a temp file
  which is only moved into place on success. A failed or interrupted build
  leaves the committed artifact untouched; there is no truncated-file state.
- Deterministic — fixed page size, sorted insertion order, and a closing VACUUM,
  so rebuilding an unchanged graph produces a byte-identical file. That keeps
  git diffs empty when nothing changed, and lets a caller compare hashes to ask
  "is the committed artifact what this input would produce?".

Validation happens before the write, so failures name the offending node rather
than surfacing as a bare SQLite IntegrityError.
"""

from __future__ import annotations

import ast
import hashlib
import io
import os
import re
import sqlite3
import string
import tempfile
import time
import tokenize
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Literal

from . import clean, links
from .coverage import COVERS_KEY, EXEMPT_KEY, format_patterns
from .models import KnownIssue, Meta, Node, Requirement, RequirementLink, slashes
from .schema import (
    APPLICATION_ID,
    DDL,
    KNOWN_ISSUE_DDL,
    KNOWN_ISSUE_TABLE,
    MIN_READABLE_VERSION,
    NODE_TABLE,
    PAGE_SIZE,
    REFERENCE_DDL,
    REFERENCE_TABLE,
    REFERENCE_VERSION,
    REQUIREMENT_DDL,
    REQUIREMENT_FTS_TABLE,
    REQUIREMENT_LINK_TABLE,
    REQUIREMENT_TABLE,
    REQUIREMENT_VERSION,
    SCHEMA_VERSION,
    split_identifier,
)

DanglingPolicy = Literal["error", "drop"]

_RESERVED_META = frozenset(
    {"schema_version", "codebase", "root", "generated", "counterpart", "language", COVERS_KEY, EXEMPT_KEY}
)


@dataclass
class BuildReport:
    """What the build did — surfaced by migration and the build/refresh commands."""

    nodes: int = 0
    edges: int = 0
    anchors: int = 0
    hashed: int = 0  # anchors stamped with a source digest
    dropped_edges: list[tuple[str, str]] = field(default_factory=list)
    missing_sources: list[str] = field(default_factory=list)


class BuildError(ValueError):
    """The input cannot produce a valid graph. Nothing was written.

    `row` names the kind of row at fault: `node`, `requirement`, `known issue`, or `row`
    when the refusal is about the build as a whole.
    """

    def __init__(self, message: str, row: str = "row") -> None:
        super().__init__(message)
        self.row = row


def fts_text(node: Node) -> str:
    """The search payload for one node.

    Public because `edits.py` rewrites a single FTS row on an upsert. If the two
    sides ever computed this differently, editing a node would silently change
    what finds it — and the next full rebuild would silently change it back.
    """
    parts: list[str] = []
    parts += split_identifier(node.id)
    parts += split_identifier(node.kind)
    parts.append(node.description)
    parts.append(node.section)
    for a in node.anchors:
        parts += split_identifier(a.base)
        parts.append(a.path)
        if a.symbol:
            parts += split_identifier(a.symbol)
    parts += [ref.title for ref in node.references]
    return " ".join(p for p in parts if p)


def requirement_fts_text(req: Requirement) -> str:
    """The search payload for one requirement, shared with the write tools like `fts_text`."""
    parts: list[str] = []
    for text in (req.id, req.title, req.requirement, req.acceptance):
        parts += split_identifier(text)
    return " ".join(parts)


def content_sha(data: bytes) -> str:
    """SHA-256 of content, with CRLF folded to LF first.

    Bytes, not decoded text: the point is to notice *any* change to the source,
    and decoding with `errors="ignore"` would silently collapse edits inside
    invalid sequences.

    Line endings are the one thing normalized, because the two readers of this
    digest never see the same bytes. The builder reads the working tree; the git
    hooks read the blob, which on a repo with `text=auto eol=lf` is stored with
    LF whatever the checkout holds. On Windows those differ for every text file,
    so the comparison reported drift on all of them and meant nothing. A line
    ending is also not something a description can be wrong about.

    `git-hooks/kg_pre_push.py` carries a copy of this rule, and
    `tests/test_hook_parity.py` asserts the two agree.
    """
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


_CODING_COMMENT = re.compile(r"#.*coding[:=]")
_TYPE_COMMENT = re.compile(r"#\s*type:")


def comment_free_sha(path: str, data: bytes) -> str:
    """SHA-256 of a Python file with its comments removed, else `content_sha(data)`.

    A comment is not a behaviour, so deleting one must not mark its file stale.
    A comment-only line goes entirely; a comment after code is cut off the line.
    Everything else stays byte for byte, docstrings included, because a tool
    reads its docstring. A shebang, a coding declaration on line 1 or 2, and a
    `# type:` comment stay too: each one changes how the file runs or checks.

    Anything the rule cannot read the same way on every Python, takes the raw
    digest instead, which is the stricter answer: a file that is not `.py`, a file
    the tokenizer rejects, a file with a bare carriage return, a comment-only line
    after a backslash, an f-string or t-string that holds a `#`, reuses its own
    quote, has a backslash in a field, or is single-quoted with a line break in a
    field, and a t-string that has a backslash anywhere.

    `git-hooks/kg_pre_push.py` carries a copy of this rule, and
    `tests/test_hook_parity.py` asserts the two agree.
    """
    if not path.endswith(".py"):
        return content_sha(data)
    folded = data.replace(b"\r\n", b"\n")
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(folded).readline)
        text = folded.decode(encoding)
        if "\r" in text:
            return content_sha(data)
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
        if not _reads_the_same_everywhere(tokens):
            return content_sha(data)
        comments = [tok for tok in tokens if tok.type == tokenize.COMMENT]
        # Each entry keeps its own line ending, so dropping the last line, which has
        # none, leaves the line before it with its newline.
        entries = [line + "\n" for line in text.split("\n")[:-1]] + [text.split("\n")[-1]]
        dropped: set[int] = set()
        for tok in comments:
            row, col = tok.start
            keep = (
                (row == 1 and tok.string.startswith("#!"))
                or (row <= 2 and _CODING_COMMENT.match(tok.string) is not None)
                or _TYPE_COMMENT.match(tok.string) is not None
            )
            if keep:
                continue
            line = entries[row - 1]
            before = line[:col]
            if before.strip():
                entries[row - 1] = before.rstrip() + line[len(line.rstrip("\n")) :]
            elif row > 1 and entries[row - 2].rstrip("\n").endswith("\\"):
                # Dropping this line would join the line above to the line below.
                return content_sha(data)
            else:
                dropped.add(row - 1)
        kept = "".join(e for i, e in enumerate(entries) if i not in dropped)
        return content_sha(kept.encode(encoding))
    # SystemError: the 3.12 and 3.13 tokenizers raise it on some invalid f-strings.
    except (SyntaxError, SystemError, tokenize.TokenError, UnicodeError, LookupError, ValueError):
        return content_sha(data)


def _reads_the_same_everywhere(tokens: list[tokenize.TokenInfo]) -> bool:
    """Whether every supported Python finds the same comments in these tokens.

    Before 3.12 an f-string is one STRING token, and before 3.14 a t-string is a
    NAME and a STRING. A quote reused inside a field ends that token early, and the
    text after it reads as code and comments. Later tokenizers split the string, so
    they refuse here whatever the earlier ones cannot read.
    """
    quotes: list[str] = []  # the quotes of the f-strings and t-strings around a token
    previous = tokens[0]
    for tok in tokens:
        if tok.type == tokenize.ERRORTOKEN and tok.string.startswith(("'", '"')):
            return False
        if tok.type in _STRING_ENDS:
            quotes.pop()
        elif quotes:
            if "#" in tok.string or (tok.type == _T_STRING_MIDDLE and "\\" in tok.string):
                return False
            if tok.start[0] != previous.end[0] and (previous.type != tokenize.NL or len(quotes[-1]) == 1):
                return False
            # The literal text of a string may hold its own backslashes and escaped quotes.
            around = quotes[:-1] if tok.type in _STRING_MIDDLES else quotes
            if around and ("\\" in tok.string or any(q in tok.string for q in around)):
                return False
            if tok.type == tokenize.STRING and len(quotes[-1]) == 1 and "\n" in tok.string:
                return False
        if tok.type in _STRING_STARTS:
            quotes.append(tok.string.lstrip(string.ascii_letters))
        elif tok.type == tokenize.STRING:
            literal = _as_fstring(previous, tok)
            if literal is not None:
                if "#" in literal or (literal != tok.string and "\\" in literal):
                    return False
                # Raises SyntaxError when a reused quote cut the token short.
                ast.parse(literal, mode="eval")
        previous = tok
    return True


def _as_fstring(previous: tokenize.TokenInfo, tok: tokenize.TokenInfo) -> str | None:
    """The source of an f-string that `tok` holds whole, a t-string spelled as one."""
    if _F_PREFIX.match(tok.string):
        return tok.string
    prefix = previous.string.lower()
    if previous.end == tok.start and prefix in ("t", "rt", "tr"):
        return prefix.replace("t", "f") + tok.string
    return None


_F_PREFIX = re.compile(r"[rRbBuU]*[fF]")
_STRING_STARTS = {getattr(tokenize, name, -1) for name in ("FSTRING_START", "TSTRING_START")}
_STRING_MIDDLES = {getattr(tokenize, name, -1) for name in ("FSTRING_MIDDLE", "TSTRING_MIDDLE")}
_STRING_ENDS = {getattr(tokenize, name, -2) for name in ("FSTRING_END", "TSTRING_END")}
_T_STRING_MIDDLE = getattr(tokenize, "TSTRING_MIDDLE", -1)


def file_fingerprint(path: Path, rel: str) -> tuple[str, str] | None:
    """The raw digest and the comment-free digest of a file, or None if it cannot be read."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return content_sha(data), comment_free_sha(rel, data)


def file_sha(path: Path) -> str | None:
    """SHA-256 of a file's content, or None if it cannot be read."""
    try:
        # Read whole rather than in chunks: folding CRLF across a chunk boundary
        # would need a carry, and a source file is small beside the graph that
        # is already in memory.
        return content_sha(path.read_bytes())
    except OSError:
        return None


def stamp_hashes(
    nodes: list[Node], base: Path, report: BuildReport, existing: dict[str, str] | None = None
) -> dict[str, str]:
    """Digest every anchored file, keeping any baseline already recorded.

    `existing` wins wherever it has an entry. That is what makes the refresh
    loop honest: export → edit → build carries the old baselines through, so a
    node the author never re-read keeps flagging `changed_since_built` instead of
    being silently re-blessed. Only anchors with no baseline get one, and
    `--rebaseline` is the explicit way to say "I have checked all of these".

    Keeping the old value also preserves the byte-identical round trip: an
    unedited export→build reproduces the same file, so a no-op refresh leaves
    the git diff empty.

    A file that cannot be read simply gets no entry — the graph is still valid,
    that path just has no baseline to compare against.
    """
    digests: dict[str, str] = dict(existing or {})
    anchored = {a.path for n in nodes for a in n.anchors}
    for path in sorted(anchored):
        found = file_fingerprint(base / path, path)
        if found is None:
            if path not in digests:
                report.missing_sources.append(path)
            continue
        raw, fingerprint = found
        recorded = digests.get(path)
        # A recorded raw digest that the file still matches is upgraded to the
        # comment-free one, so a later comment-only edit does not read as drift.
        # A recorded digest the file does not match is kept: that file is stale.
        if recorded is None or recorded == raw:
            digests[path] = fingerprint
    report.missing_sources = sorted(dict.fromkeys(report.missing_sources))
    # Only paths this graph actually anchors — a stale entry for a file no node
    # points at any more would otherwise ride along forever.
    kept = {p: s for p, s in digests.items() if p in anchored}
    report.hashed = len(kept)
    return kept


def _validate(
    nodes: list[Node], dangling: DanglingPolicy, report: BuildReport
) -> list[Node]:
    """Check the input and return the nodes that will be written.

    Errors that mean the caller built a broken graph (duplicate ids, empty kind,
    a description that violates the contract) always raise. Dangling edges are
    the one case with a policy, because migration legitimately needs to drop
    edges the old markdown graph accumulated.
    """
    if any(not n.id for n in nodes):
        raise BuildError("node with an empty id", "node")
    _refuse_duplicate_ids([n.id for n in nodes], "node")
    seen = {n.id: n for n in nodes}

    ids = set(seen)
    for n in seen.values():
        # The whole node contract in one call, so a violation is reported
        # against the node rather than surfacing later as a CHECK failure with
        # no indication of which row caused it.
        n.tidy_parity_fields()
        issues = clean.node_problems(n)
        if issues:
            raise BuildError(f"node '{n.id}': {'; '.join(issues)}", "node")

        kept: list[str] = []
        for dst in n.edges:
            if dst in ids:
                kept.append(dst)
                continue
            if dangling == "error":
                raise BuildError(f"node '{n.id}' has a dangling edge to '{dst}'", "node")
            report.dropped_edges.append((n.id, dst))
        n.edges = sorted(dict.fromkeys(kept))
    return sorted(seen.values(), key=lambda n: n.id)


def _target_version(version: int | None) -> int:
    if version is None:
        return SCHEMA_VERSION
    if version not in range(MIN_READABLE_VERSION, SCHEMA_VERSION + 1):
        raise BuildError(
            f"unknown schema version {version}; expected "
            f"{MIN_READABLE_VERSION} to {SCHEMA_VERSION}"
        )
    return version


def _check_shape(
    version: int,
    nodes: list[Node],
    requirements: list[Requirement],
    known_issues: list[KnownIssue],
) -> None:
    """Refuse rows that `version` has no table for, so a build never drops them silently."""
    if version < REFERENCE_VERSION and any(n.references for n in nodes):
        raise BuildError("a v3 graph has no reference table, so its nodes cannot carry references")
    if version >= REQUIREMENT_VERSION:
        return
    for rows, table in ((requirements, REQUIREMENT_TABLE), (known_issues, KNOWN_ISSUE_TABLE)):
        if rows:
            raise BuildError(
                f"a v{version} graph has no {table} table, so it cannot carry these rows"
            )


def _refuse_duplicate_ids(ids: list[str], row: str) -> None:
    dupes = sorted(i for i, count in Counter(ids).items() if count > 1)
    if dupes:
        raise BuildError(f"duplicate {row} ids: {', '.join(dupes)}", row)


def _stored_target(link: RequirementLink) -> str | None:
    return None if link.target is None else links.normalize_target(link.target)


def link_end(link: RequirementLink) -> str:
    """The node id, or the normalized target, that `link` points at."""
    return link.node_id if link.node_id is not None else links.normalize_target(link.target or "")


def requirement_refusal(
    req: Requirement, known_ids: Collection[str], has_node: Callable[[str], bool]
) -> str | None:
    """Why `req` cannot be stored, or None. `has_node` says whether a node id is in the graph."""
    where = f"requirement '{req.id}'"
    issues = clean.requirement_problems(req, known_ids)
    if issues:
        return f"{where}: {'; '.join(issues)}"
    seen: set[tuple[str, str]] = set()
    for link in req.links:
        if link.node_id is not None and not has_node(link.node_id):
            return f"{where} links to node '{link.node_id}', which is not in the graph"
        end = link_end(link)
        if (link.kind, end) in seen:
            return f"{where} lists the {link.kind} link to '{end}' twice"
        seen.add((link.kind, end))
    return None


def _validate_requirements(requirements: list[Requirement], node_ids: set[str]) -> None:
    _refuse_duplicate_ids([r.id for r in requirements], "requirement")
    known_ids = {r.id for r in requirements}
    for req in requirements:
        refusal = requirement_refusal(req, known_ids, node_ids.__contains__)
        if refusal:
            raise BuildError(refusal, "requirement")


def _validate_known_issues(
    known_issues: list[KnownIssue], requirements: list[Requirement], node_ids: set[str]
) -> None:
    _refuse_duplicate_ids([k.id for k in known_issues], "known issue")
    known_ids = {r.id for r in requirements}
    for issue in known_issues:
        issues = clean.known_issue_problems(issue, known_ids)
        if issues:
            raise BuildError(f"known issue '{issue.id}': {'; '.join(issues)}", "known issue")
        if issue.node_id not in node_ids:
            raise BuildError(
                f"known issue '{issue.id}' names node '{issue.node_id}', which is not in the graph",
                "known issue",
            )


def _write(
    conn: sqlite3.Connection,
    meta: Meta,
    nodes: list[Node],
    sources: dict[str, str],
    report: BuildReport,
    *,
    version: int,
    requirements: list[Requirement],
    known_issues: list[KnownIssue],
) -> None:
    ddl = DDL
    if version < REFERENCE_VERSION:
        ddl = ddl.replace(REFERENCE_DDL, "")
    if version < REQUIREMENT_VERSION:
        ddl = ddl.replace(REQUIREMENT_DDL, "").replace(KNOWN_ISSUE_DDL, "")
    conn.executescript(ddl)

    rows_meta = {
        "schema_version": str(version),
        "codebase": meta.codebase,
        "root": meta.root,
        "generated": meta.generated,
    }
    if meta.counterpart:
        rows_meta["counterpart"] = slashes(meta.counterpart)
    if meta.language:
        rows_meta["language"] = meta.language
    # Stored newline-separated rather than as JSON: the vendored pre-push hook
    # reads these straight out of SQL and deliberately carries no JSON parser.
    if meta.covers:
        rows_meta[COVERS_KEY] = format_patterns(meta.covers)
    if meta.exempt:
        rows_meta[EXEMPT_KEY] = format_patterns(meta.exempt)
    rows_meta.update({k: v for k, v in meta.extra.items() if k not in _RESERVED_META})
    # After `extra`, so it wins: this is a fact about the schema just written,
    # and a value carried in from an older graph would name the wrong table to
    # every peer that resolves a link into this file.
    rows_meta[links.NODE_TABLE_KEY] = NODE_TABLE
    conn.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)",
        sorted((k, v) for k, v in rows_meta.items() if v),
    )

    conn.executemany(
        "INSERT INTO node (id, kind, description, section, parity, counterpart, divergence)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (n.id, n.kind, n.description, n.section, n.parity, n.counterpart, n.divergence)
            for n in nodes
        ],
    )
    conn.executemany(
        "INSERT INTO anchor (node_id, ord, path, base, symbol) VALUES (?, ?, ?, ?, ?)",
        [
            (n.id, i, a.path, a.base, a.symbol)
            for n in nodes
            for i, a in enumerate(n.anchors)
        ],
    )
    conn.executemany(
        "INSERT INTO source (path, sha) VALUES (?, ?)", sorted(sources.items())
    )
    conn.executemany(
        "INSERT INTO edge (src, dst) VALUES (?, ?)",
        [(n.id, dst) for n in nodes for dst in n.edges],
    )
    # Sorted like everything else here, so an unchanged rebuild is byte-identical.
    conn.executemany(
        f"INSERT INTO {links.TABLE} (node_id, target, kind) VALUES (?, ?, ?)",
        [
            (n.id, link.target, link.kind)
            for n in nodes
            for link in links.dedupe(n.links)
        ],
    )
    if version >= REFERENCE_VERSION:
        insert_references(conn, nodes)
    conn.executemany(
        "INSERT INTO node_fts (node_id, text) VALUES (?, ?)",
        [(n.id, fts_text(n)) for n in nodes],
    )
    if version >= REQUIREMENT_VERSION:
        insert_requirements(conn, requirements)
        insert_known_issues(conn, known_issues)

    report.nodes = len(nodes)
    report.anchors = sum(len(n.anchors) for n in nodes)
    report.edges = sum(len(n.edges) for n in nodes)


def insert_references(conn: sqlite3.Connection, nodes: Iterable[Node]) -> None:
    """Shared with `edits.py`, so a build and an upsert write the same rows."""
    conn.executemany(
        f"INSERT INTO {REFERENCE_TABLE} (node_id, ord, kind, title, url, path, symbol)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (n.id, i, r.kind, r.title, r.url, r.path, r.symbol)
            for n in nodes
            for i, r in enumerate(n.references)
        ],
    )


def insert_requirements(conn: sqlite3.Connection, requirements: Iterable[Requirement]) -> None:
    """Write `requirement`, `requirement_link` and `requirement_fts` rows.

    Rows go in sorted, so the order of the input does not change the file.
    """
    ordered = sorted(requirements, key=lambda r: r.id)
    conn.executemany(
        f"INSERT INTO {REQUIREMENT_TABLE}"
        " (id, title, requirement, acceptance, why, status, gap, origin, section)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (r.id, r.title, r.requirement, r.acceptance, r.why, r.status, r.gap, r.origin,
             r.section)
            for r in ordered
        ],
    )
    link_rows: list[tuple[str, str, str | None, str | None, str | None, str]] = [
        (r.id, x.kind, x.node_id, _stored_target(x), x.fingerprint, x.cleared_reason)
        for r in ordered
        for x in r.links
    ]
    link_rows.sort(key=lambda row: (row[0], row[1], row[2] or "", row[3] or ""))
    conn.executemany(
        f"INSERT INTO {REQUIREMENT_LINK_TABLE}"
        " (req_id, kind, node_id, target, fingerprint, cleared_reason)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        link_rows,
    )
    conn.executemany(
        f"INSERT INTO {REQUIREMENT_FTS_TABLE} (req_id, text) VALUES (?, ?)",
        [(r.id, requirement_fts_text(r)) for r in ordered],
    )


def insert_known_issues(conn: sqlite3.Connection, known_issues: Iterable[KnownIssue]) -> None:
    conn.executemany(
        f"INSERT INTO {KNOWN_ISSUE_TABLE}"
        " (id, node_id, symptom, workaround, url, fingerprint, checked_reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (k.id, k.node_id, k.symptom, k.workaround, k.url, k.fingerprint, k.checked_reason)
            for k in sorted(known_issues, key=lambda k: k.id)
        ],
    )


def build(
    path: str | Path,
    meta: Meta,
    nodes: Iterable[Node],
    *,
    dangling: DanglingPolicy = "error",
    source_root: str | Path | None = None,
    sources: dict[str, str] | None = None,
    rebaseline: bool = False,
    requirements: Iterable[Requirement] = (),
    known_issues: Iterable[KnownIssue] = (),
    version: int | None = None,
) -> BuildReport:
    """Write `nodes` to a fresh `code_graph.db` at `path`, atomically.

    `sources` are the baselines already on record (from a previous build, via
    export). `source_root` is where anchor paths resolve from; given one, any
    path without a baseline gets hashed. `rebaseline=True` discards the recorded
    baselines and re-hashes everything — say that only when the descriptions
    have actually been re-checked against the code.

    `version` is the schema shape to write and stamp, `SCHEMA_VERSION` when None.
    An older shape lets an edit to an older graph leave it at its version: 3 has
    no `reference`, requirement or known-issue tables, and 4 has no requirement
    or known-issue tables.

    Stored fingerprints and their reasons are written as given. A build never
    computes one (SCHEMA.md §14.4).

    Returns a `BuildReport`. Raises `BuildError` (having written nothing) when
    the input cannot produce a valid graph.
    """
    target = Path(path)
    report = BuildReport()
    shape = _target_version(version)
    ordered = _validate(list(nodes), dangling, report)
    rules = list(requirements)
    defects = list(known_issues)
    _check_shape(shape, ordered, rules, defects)
    node_ids = {n.id for n in ordered}
    _validate_requirements(rules, node_ids)
    _validate_known_issues(defects, rules, node_ids)
    resolved = _resolve_sources(ordered, source_root, sources, rebaseline, report)

    _write_atomically(
        target,
        partial(
            _write, meta=meta, nodes=ordered, sources=resolved, report=report,
            version=shape, requirements=rules, known_issues=defects,
        ),
    )
    return report


def _resolve_sources(
    nodes: list[Node],
    source_root: str | Path | None,
    sources: dict[str, str] | None,
    rebaseline: bool,
    report: BuildReport,
) -> dict[str, str]:
    """The `source` rows to write: recorded baselines, plus a hash for each path without one."""
    if source_root is not None:
        carried = {} if rebaseline else dict(sources or {})
        return stamp_hashes(nodes, Path(source_root), report, carried)
    anchored = {a.path for n in nodes for a in n.anchors}
    resolved = {p: s for p, s in (sources or {}).items() if p in anchored}
    report.hashed = len(resolved)
    return resolved


def _write_atomically(target: Path, fill: Callable[[sqlite3.Connection], None]) -> None:
    """Fill a temporary database and move it over `target` only when that succeeds."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp"
    )
    os.close(fd)
    tmp = Path(tmp_name)
    # mkstemp created the file; SQLite wants to initialize it itself.
    tmp.unlink()

    try:
        conn = sqlite3.connect(str(tmp))
        try:
            # Set before any table exists — page_size is fixed at first write and
            # is part of what makes an unchanged rebuild byte-identical.
            conn.execute(f"PRAGMA page_size = {PAGE_SIZE}")
            conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                fill(conn)
            # Packs the file and drops free pages, so the byte layout depends on
            # the data alone rather than on the order pages happened to be filled.
            conn.execute("VACUUM")
        finally:
            conn.close()
        replace_file(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def replace_file(tmp: Path, target: Path) -> None:
    """`os.replace` with a short retry.

    On Windows a rename over an open file fails outright. The MCP server avoids
    holding the graph open for exactly this reason, but an editor, a file
    indexer or a second session can still have it momentarily; a brief retry
    turns that transient into a non-event instead of a failed rebuild.

    Shared with `edits.py`: a targeted write lands the same way a build does,
    so there is one answer to "how does a new graph replace the committed one".
    """
    last: OSError | None = None
    for attempt in range(5):
        try:
            os.replace(tmp, target)
            return
        except PermissionError as exc:  # pragma: no cover - Windows-only timing
            last = exc
            time.sleep(0.05 * (attempt + 1))
    assert last is not None
    raise BuildError(
        f"could not replace {target}: {last}. Something else has the file open "
        f"(an editor, a file indexer, or another codebase-kg process)."
    ) from last
