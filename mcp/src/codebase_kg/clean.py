"""The description contract, and the scrubber that enforces it. Stdlib only.

A node `description` says **what the component is and what it does** — present
tense, source-derived, one or two clauses. That is genuinely useful and cannot
be recovered by grepping.

What it must *not* carry is the content that made the old `summary` field a
maintenance liability: ticket ids, dates, and change narrative. All three
duplicate git and the issue tracker, and all three go stale the moment anyone
touches the code — which is exactly what happened (the live Android graph
carried 171 ticket refs and sentences like "ACME-433 removed the feed's
lifecycle ON_PAUSE pause entirely").

`problems()` is the gate — the writer refuses a description it reports on.
`scrub()` is the best-effort repair used by migration, which strips what it can
prove is history and reports whatever it cannot fix so an agent rewrites it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .links import LinkError, dedupe, split_target
from .schema import MAX_DESCRIPTION

if TYPE_CHECKING:
    from collections.abc import Collection

    from .models import KnownIssue, Requirement, RequirementLink

_REQUIREMENT_TEXT_COLUMNS = ("title", "requirement", "acceptance", "why", "gap")
_REQUIREMENT_STATUSES = ("planned", "partial", "done")
_REQUIREMENT_ORIGINS = ("stated", "inferred")
_REQUIREMENT_LINK_KINDS = ("implemented-by", "tested-by")

_ROW_ID = re.compile(r"[A-Za-z0-9_.-]+")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")

# A tracker id: ACME-431, PROJ-1, ABC-1234. Two-plus uppercase alnum, a dash, digits.
# The trailing `(?:/\d+)*` catches the range shorthand real graphs use —
# `ACME-305/306/308` is three tickets, and matching only the first left `(/306/308)`
# behind as debris.
# The lookahead skips standard names that share the shape (`SHA-256`, `UTF-8`).
_TICKET = re.compile(
    r"\b(?!(?:SHA\d*|MD\d|UTF|ISO|AES|RSA|CRC\d*|TLS|SSL|UTC|GMT|WGS|IPV|ECMA)-)"
    r"[A-Z][A-Z0-9]{1,9}-\d+(?:/\d+)*\b"
)

# Dates in the shapes that show up in hand-written prose.
_DATE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}/\d{1,2}/\d{2,4}"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})\b"
)

# Change narrative — a description is a statement about the present, so anything
# that positions the code against its own past belongs in the commit, not here.
_HISTORY = re.compile(
    r"(?i)\b("
    r"live-verified|verified live|now\s+(?:sends?|sent|uses?|lives?|returns?|handles?)"
    r"|previously|used to|no longer|formerly|as of\b"
    r"|was\s+(?:renamed|moved|replaced|removed|added)"
    r"|(?:re)?named\s+from|migrated\s+from"
    r"|(?:newly|recently)\s+added|added\s+in\b|removed\s+in\b|introduced\s+in\b"
    r"|fixes?\s+the\b|fixed\s+(?:a|the)\b|regression"
    r")"
)

# Sentence split that keeps abbreviations and decimals intact well enough for
# prose repair. Splits on . ! ? followed by whitespace + a capital or backtick.
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[`A-Z*])")

_WS = re.compile(r"\s+")
# Punctuation left dangling after a mid-sentence excision, e.g. "(, ACME-1)".
# The `(?<!\w)` guard on the empty-parens case matters: `enableEdgeToEdge()` is
# a symbol name, not debris, and must survive intact.
_ORPHAN_PUNCT = re.compile(
    r"(?<!\w)\(\s*[,;]?\s*\)|\[\s*\]|\s+([,;.:!?])|(?<=\()\s*[,;]\s*|,\s*(?=[,;)])"
)


def problems(text: str, *, known_ids: Collection[str] = ()) -> list[str]:
    """Every contract violation in `text`, as human-readable reasons.

    Empty list == the description is acceptable. Reported verbatim by migration
    and `kg_validate`. A ticket-shaped match inside a whole token equal to one of
    `known_ids`, leading and trailing `.` and `-` ignored, is a cross-reference
    (SCHEMA.md §14.2) and is not reported.
    """
    return _length_problems(text) + _content_problems(text, known_ids)


def _length_problems(text: str) -> list[str]:
    if len(text) > MAX_DESCRIPTION:
        return [f"too long: {len(text)} chars (max {MAX_DESCRIPTION})"]
    return []


def _content_problems(text: str, known_ids: Collection[str]) -> list[str]:
    issues: list[str] = []
    for hits, label in (
        (_ticket_refs(text, known_ids), "ticket refs (belongs in git/tracker)"),
        (set(_DATE.findall(text)), "dates (belongs in git)"),
        ({m.lower() for m in _HISTORY.findall(text)}, "change narrative (belongs in git)"),
    ):
        if hits:
            issues.append(f"{label}: " + ", ".join(sorted(hits)))
    return issues


def _ticket_refs(text: str, known_ids: Collection[str]) -> set[str]:
    known = set(known_ids)
    # Only a whole token exempts a match: the `REQ-1` inside `APP-REQ-1` or
    # `REQ-1.2` belongs to a different id. The strip drops the periods and dashes that
    # punctuation leaves on either end of a token.
    cross_refs = [
        token.span()
        for token in _ROW_ID.finditer(text)
        if token.group() in known or token.group().strip(".-") in known
    ]
    return {
        ticket.group()
        for ticket in _TICKET.finditer(text)
        if not any(start <= ticket.start() and ticket.end() <= end for start, end in cross_refs)
    }


def _column_problems(column: str, text: str, known_ids: Collection[str]) -> list[str]:
    return [f"{column}: {reason}" for reason in _content_problems(text, known_ids)]


def requirement_problems(req: Requirement, known_ids: Collection[str] = ()) -> list[str]:
    """Every reason `req` could not be stored (SCHEMA.md §14.1, §14.2).

    `known_ids` are the requirement ids of the same graph.
    """
    issues: list[str] = []
    if not req.id.strip():
        issues.append("empty id")
    elif not _ROW_ID.fullmatch(req.id):
        issues.append(f"id {req.id!r} may hold only ASCII letters, digits, `_`, `.` and `-`")
    if not req.title.strip():
        issues.append("empty title")
    issues += [f"title: {reason}" for reason in _length_problems(req.title)]
    if not req.requirement.strip():
        issues.append("empty requirement")
    for column in _REQUIREMENT_TEXT_COLUMNS:
        issues += _column_problems(column, getattr(req, column), known_ids)

    if req.status not in _REQUIREMENT_STATUSES:
        expected = ", ".join(_REQUIREMENT_STATUSES)
        issues.append(f"unrecognized status {req.status!r} (expected {expected})")
    if req.gap and req.status == "done":
        issues.append("gap must be empty when status is done")
    if req.origin not in _REQUIREMENT_ORIGINS:
        expected = ", ".join(_REQUIREMENT_ORIGINS)
        issues.append(f"unrecognized origin {req.origin!r} (expected {expected})")
    for link in req.links:
        issues += _requirement_link_problems(link)
    return issues


def _requirement_link_problems(link: RequirementLink) -> list[str]:
    issues: list[str] = []
    if link.kind not in _REQUIREMENT_LINK_KINDS:
        issues.append(f"unrecognized kind (expected {', '.join(_REQUIREMENT_LINK_KINDS)})")
    if (link.node_id is None) == (link.target is None):
        issues.append("needs exactly one of node_id or target")
    if link.node_id is not None and not link.node_id.strip():
        issues.append("empty node_id")
    if link.target is not None:
        try:
            split_target(link.target)
        except LinkError as exc:
            issues.append(str(exc))
    if link.fingerprint is not None:
        if not _FINGERPRINT.fullmatch(link.fingerprint):
            issues.append("fingerprint must be 64 lowercase hex characters")
        if not link.cleared_reason.strip():
            issues.append("fingerprint without cleared_reason")
    name = f"link kind={link.kind!r} node_id={link.node_id!r} target={link.target!r}"
    return [f"{name}: {reason}" for reason in issues]


def known_issue_problems(issue: KnownIssue, known_ids: Collection[str] = ()) -> list[str]:
    """Every reason `issue` breaks the text contract or lacks a required value (§15).

    `known_ids` are the requirement ids of the same graph.
    """
    issues: list[str] = []
    if not issue.symptom.strip():
        issues.append("empty symptom")
    issues += _column_problems("symptom", issue.symptom, known_ids)
    if issue.fingerprint is not None and not issue.checked_reason.strip():
        issues.append("fingerprint without checked_reason")
    return issues


def node_problems(node: object) -> list[str]:
    """Every reason `node` could not be stored, as human-readable strings.

    The single Python expression of the node contract. Three callers need the
    same rules for different purposes and must not drift:

    - `writer._validate` raises, naming the node — so an authoring agent gets
      "node 'a': parity=matched requires a counterpart" instead of a bare
      `sqlite3.IntegrityError` from a CHECK constraint it cannot see.
    - `migrate` normalizes and reports.
    - `kg_validate` reports.

    The DDL keeps the same rules as constraints. That is deliberate: the schema
    is the backstop that makes bad data unwritable even by hand, and this is the
    layer that explains *why* before the write is attempted.
    """
    issues: list[str] = []
    node_id = getattr(node, "id", "")
    if not str(node_id).strip():
        issues.append("empty id")
    if not str(getattr(node, "kind", "")).strip():
        issues.append("no kind")
    issues += problems(str(getattr(node, "description", "")))

    for anchor in getattr(node, "anchors", []):
        if not anchor.path:
            issues.append("an anchor has no path")
        elif is_line_number(anchor.symbol):
            issues.append(
                f"anchor '{anchor}' looks like a line number — SCHEMA.md §6.1 requires a symbol"
            )

    node_links = list(getattr(node, "links", []))
    for link in node_links:
        # The table's CHECK catches a target with no `#`, but SQLite cannot also
        # express "and something follows it" — so `code_graph.db#` is writable
        # and would resolve to a lookup for the empty id, a link that can never
        # match and never says why. Caught here, against the node.
        try:
            split_target(link.target)
        except LinkError as exc:
            issues.append(str(exc))
    try:
        # `(node_id, target)` is the primary key, so one target cannot carry two
        # kinds. Asked here so the answer arrives as a BuildError naming the
        # node, rather than as a LinkError raised from inside the insert loop
        # after validation had already reported the input clean.
        dedupe(node_links)
    except LinkError as exc:
        issues.append(str(exc))

    # A narrowing that names no anchor is refused here rather than left for
    # `kg_validate`: removing an anchor a reference still narrows to is the
    # moment that reference starts to rot, and this names the node.
    anchors = list(getattr(node, "anchors", []))
    seen: set[object] = set()
    for ref in getattr(node, "references", []):
        problem = ref.problem(anchors)
        if problem:
            issues.append(problem)
        if ref in seen:
            issues.append(f"reference {ref.url} is listed twice with the same narrowing")
        seen.add(ref)

    issues += parity_problems(
        getattr(node, "parity", None),
        getattr(node, "counterpart", None),
        getattr(node, "divergence", None),
    )
    return issues


def is_line_number(symbol: str | None) -> bool:
    return symbol is not None and symbol[:1].isdigit()


def is_only_parity(parity: str) -> bool:
    return parity.endswith("-only")


def is_known_parity(parity: str) -> bool:
    return parity in {"matched", "divergent"} or is_only_parity(parity)


def parity_problems(
    parity: str | None, counterpart: str | None, divergence: str | None
) -> list[str]:
    """The three legal parity shapes (SCHEMA.md §9), as reasons.

    Mirrors the CHECK constraints in `schema.py` exactly — see `node_problems`
    for why both exist.
    """
    issues: list[str] = []
    if parity is None:
        if counterpart:
            issues.append("counterpart set with no parity flag")
        if divergence:
            issues.append("divergence set with no parity flag")
        return issues

    if not is_known_parity(parity):
        return [f"unrecognized parity '{parity}' (expected matched, divergent, or <codebase>-only)"]

    if is_only_parity(parity):
        if counterpart:
            issues.append(f"parity={parity} must not have a counterpart")
        if divergence:
            issues.append(f"parity={parity} must not have a divergence line")
    elif parity == "matched":
        if not counterpart:
            issues.append("parity=matched requires a counterpart")
        if divergence:
            issues.append("parity=matched must not have a divergence line")
    else:  # divergent
        if not counterpart:
            issues.append("parity=divergent requires a counterpart")
        if not divergence:
            issues.append("parity=divergent requires a divergence line")
    return issues


def _tidy(text: str) -> str:
    # Excisions leave debris that itself creates new debris — removing a ticket
    # ref from "wiring (ACME-432)." leaves "wiring ().", and dropping the empty
    # parens then leaves a floating space before the period. One pass cannot see
    # the second problem, so run to a fixed point.
    for _ in range(4):
        cleaned = _ORPHAN_PUNCT.sub(lambda m: m.group(1) or "", text)
        cleaned = _WS.sub(" ", cleaned).strip()
        if cleaned == text:
            break
        text = cleaned
    text = re.sub(r"^[,;:.\-–—]\s*", "", text)
    return text.strip(" ,;:")


def scrub(text: str, *, max_len: int = MAX_DESCRIPTION) -> tuple[str, list[str]]:
    """Best-effort repair. Returns `(cleaned, unresolved_problems)`.

    Removes what can be proven to be history — ticket refs, dates, and whole
    sentences whose subject is a change rather than the code — then trims to the
    leading sentences that fit `max_len`. It never invents text: if what remains
    still violates the contract, the reasons come back in the second element and
    the caller is expected to have an agent rewrite the description from source.
    """
    if not text.strip():
        return "", []

    # Sentences that exist to narrate a change go entirely; a sentence that
    # merely mentions a ticket keeps its content minus the ref.
    kept = [s for s in _SENTENCE.split(text) if not _HISTORY.search(s)]
    cleaned = " ".join(kept) if kept else text

    cleaned = _TICKET.sub("", cleaned)
    cleaned = _DATE.sub("", cleaned)
    cleaned = _tidy(cleaned)

    if len(cleaned) > max_len:
        cleaned = _truncate_to_sentence(cleaned, max_len)

    return cleaned, problems(cleaned)


def _word_cut(text: str, budget: int) -> str:
    """`text` cut to `budget` chars on a word boundary, ellipsized."""
    if budget < 8:
        return ""
    cut = text[: budget - 1].rsplit(" ", 1)[0].rstrip(" ,;:—–-")
    return (cut + "…") if cut else ""


def _truncate_to_sentence(text: str, max_len: int) -> str:
    """Fit `text` into `max_len`, preferring whole sentences.

    Keeps complete leading sentences while they fit, then spends whatever budget
    is left on a word-boundary cut of the next one. Stopping at the last whole
    sentence alone is not good enough: these summaries often open with a short
    label and carry the actual content in a long second sentence, so a
    sentence-only rule can discard nearly everything.
    """
    sentences = _SENTENCE.split(text)
    out = ""
    idx = 0
    for i, sentence in enumerate(sentences):
        candidate = f"{out} {sentence}".strip()
        if len(candidate) > max_len:
            break
        out, idx = candidate, i + 1

    remainder = " ".join(sentences[idx:]).strip()
    if not remainder:
        return out
    # -1 leaves room for the space joining the kept prefix to the fragment.
    budget = max_len - len(out) - (1 if out else 0)
    fragment = _word_cut(remainder, budget)
    if not fragment:
        return out or _word_cut(text, max_len)
    return f"{out} {fragment}".strip()
