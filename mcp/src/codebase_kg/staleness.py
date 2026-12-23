"""The one comparison that decides whether a mapped file has drifted. Stdlib only.

`kg_stats`, `kg_validate`, the pre-commit hook and the pre-push hook all report
staleness, and each of them used to work it out for itself. That is not a style
complaint. The digest being compared carries a rule inside it — `content_sha`
folds CRLF to LF, because the builder reads the working tree while the hooks read
the git blob, and on a Windows checkout those differ for every text file — and
the rule was visible only to whoever opened the hashing helper. A hand-rolled
check over raw `sha256(read_bytes())` reported 113 stale files where the truth
was 47; written back as baselines, those digests would have left every file it
"fixed" reading as drifted forever.

So the comparison lives here, once. `classify` is the whole rule: what counts as
stale, what counts as never-baselined, and what counts as unreadable. A caller
supplies two digest maps and gets the split back; there is nothing left for it to
decide differently.

The other half of the fix is scope. Both hooks compare a change set, which is
right for per-commit noise and wrong for a backlog: a file that drifts and is
never re-derived is reported once, in the commit that touched it, and never
again. The drift comparison takes the graph's *whole* anchored set.

`git-hooks/kg_pre_push.py` carries a verbatim copy of `Staleness` and `classify`
for the same reason it copies `content_sha` — it is vendored into repos with no
plugin install — and `tests/test_hook_parity.py` asserts the two agree.

Requirement and known-issue fingerprints (SCHEMA.md §14.3, §15) build on the
same file digest, so they are computed here too. Nothing here writes one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .writer import file_fingerprint, file_sha

# Annotation-only: a runtime import of models or upgrade closes an import cycle
# through links.
if TYPE_CHECKING:
    from .models import KnownIssue, Node, Requirement, RequirementLink
    from .upgrade import GraphContents

#: How many paths and node ids a report lists before it just gives the count.
SAMPLE = 20

_WORST_FIRST = ("broken", "suspect", "unconfirmed", "unverifiable", "confirmed")

REFRESH_HINT = (
    "re-read these against the code with /codebase-kg:audit, then "
    "/codebase-kg:refresh — never re-baseline without reading"
)


# --- the rule, copied verbatim into git-hooks/kg_pre_push.py -----------------
class Staleness(NamedTuple):
    """Every anchored file, split three ways."""

    stale: list[str]
    unbaselined: list[str]
    unreadable: list[str]


def classify(
    anchored: Iterable[str],
    baselines: Mapping[str, str],
    current: Mapping[str, str],
    fingerprints: Mapping[str, str] | None = None,
) -> Staleness:
    """Split every anchored path into stale / unbaselined / unreadable.

    `anchored` is every path the graph anchors on, relative to the graph's root.
    `baselines` maps those paths to the digest recorded when the graph was built
    (SCHEMA.md §6.3). `current` maps them to the digest the source carries now;
    a path missing from it could not be read, which is never the same answer as
    unchanged.

    Both digests must come from `content_sha` — see this module's docstring for
    what happens when one side hashes raw bytes instead.

    `fingerprints` maps the same paths to the comment-free digest (`comment_free_sha`).
    A baseline matches when it equals either digest, so a comment-only edit does not
    read as drift. A baseline recorded before comments were ignored still matches on
    its raw digest. Without `fingerprints` only the raw digest counts.
    """
    stale: list[str] = []
    unbaselined: list[str] = []
    unreadable: list[str] = []
    fingerprints = fingerprints or {}
    for path in sorted(set(anchored)):
        now = current.get(path)
        recorded = baselines.get(path)
        if now is None:
            unreadable.append(path)
        elif not recorded:
            unbaselined.append(path)
        elif recorded != now and recorded != fingerprints.get(path):
            stale.append(path)
    return Staleness(stale, unbaselined, unreadable)


# --- end verbatim copy -------------------------------------------------------


def digest_tree(anchored: Iterable[str], base: Path) -> dict[str, str]:
    """Digest each anchored file off the working tree, skipping what will not read.

    The MCP tools' side of `classify`. The hooks read git instead — the index at
    commit time, the pushed tips at push time — because a branch that is not
    checked out has no working tree to compare against.
    """
    out: dict[str, str] = {}
    for path in anchored:
        sha = file_sha(base / path)
        if sha is not None:
            out[path] = sha
    return out


def fingerprint_tree(anchored: Iterable[str], base: Path) -> dict[str, str]:
    """The comment-free digest of each anchored file that reads, the `fingerprints` of `classify`."""
    out: dict[str, str] = {}
    for path in anchored:
        found = file_fingerprint(base / path, path)
        if found is not None:
            out[path] = found[1]
    return out


def _anchor_paths(node: Node) -> set[str]:
    return {anchor.path for anchor in node.anchors}


def every_digest(
    paths: Collection[str], digests: Mapping[str, str | None]
) -> dict[str, str] | None:
    """The digest of each of `paths`, or None when one has no digest or a None one."""
    found: dict[str, str] = {}
    for path in paths:
        sha = digests.get(path)
        if sha is None:
            return None
        found[path] = sha
    return found


def anchored_digests(repo_root: Path, paths: Iterable[str]) -> dict[str, str] | None:
    """Digest each distinct path, or None when any file is missing or unreadable.

    `repo_root` is the source base that anchor paths resolve against, the `base`
    of `digest_tree`. The keys are the paths exactly as given.
    """
    wanted = set(paths)
    return every_digest(wanted, digest_tree(wanted, repo_root))


# Stored fingerprints depend on this layout: a change turns every confirmed link
# suspect and every checked known issue into `recheck`.
def _framed_sha(tag: str, texts: tuple[str, ...], digests: Mapping[str, str]) -> str:
    pairs = [field for path in sorted(digests) for field in (path, digests[path])]
    sha = hashlib.sha256()
    for field in (tag, *texts, *pairs):
        data = field.encode("utf-8")
        sha.update(b"%d:%s" % (len(data), data))
    return sha.hexdigest()


def fingerprint(requirement: str, acceptance: str, digests: Mapping[str, str]) -> str:
    """The fingerprint of a requirement link (SCHEMA.md §14.3)."""
    return _framed_sha("requirement", (requirement, acceptance), digests)


def known_issue_fingerprint(digests: Mapping[str, str]) -> str:
    """The fingerprint of a known issue: the file digests alone (SCHEMA.md §15)."""
    return _framed_sha("known_issue", (), digests)


def _node_fingerprint(
    node: Node, repo_root: Path, make: Callable[[Mapping[str, str]], str]
) -> str | None:
    digests = anchored_digests(repo_root, _anchor_paths(node))
    return None if digests is None else make(digests)


def current_link_fingerprint(
    requirement: Requirement, node: Node, repo_root: Path
) -> str | None:
    """What a link from `requirement` to `node` fingerprints to on the working tree.

    None when a file of the node is out of reach. `repo_root` is as in
    `anchored_digests`.
    """
    return _node_fingerprint(
        node,
        repo_root,
        lambda digests: fingerprint(requirement.requirement, requirement.acceptance, digests),
    )


def current_known_issue_fingerprint(node: Node, repo_root: Path) -> str | None:
    """What a known issue on `node` fingerprints to on the working tree.

    None when a file of the node is out of reach. `repo_root` is as in
    `anchored_digests`.
    """
    return _node_fingerprint(node, repo_root, known_issue_fingerprint)


def link_state(stored: str | None, current: str | None) -> str:
    """One link's state from its stored and current fingerprints."""
    if stored is None:
        return "unconfirmed"
    if current is None:
        return "unverifiable"
    return "confirmed" if stored == current else "suspect"


def requirement_state(states: Iterable[str]) -> str:
    """The worst of the link states, or `unlinked` when there are none.

    Raises ValueError on a string that is not a link state.
    """
    return min(states, key=_WORST_FIRST.index, default="unlinked")


def local_link_states(
    contents: GraphContents, repo_root: Path
) -> dict[str, list[tuple[RequirementLink, str]]]:
    """Each `node_id` link with its state, keyed by requirement id.

    `target` links are left out, and so is a requirement with no `node_id` link.
    A link to a node that `contents` does not hold is `unverifiable`.
    `repo_root` is as in `anchored_digests`.
    """
    nodes = {node.id: node for node in contents.nodes}
    local = [
        (requirement, link)
        for requirement in contents.requirements
        for link in requirement.links
        if link.node_id is not None
    ]
    paths = {
        node_id: _anchor_paths(nodes[node_id])
        for node_id in {link.node_id for _, link in local}
        if node_id in nodes
    }
    readable = digest_tree(set().union(*paths.values()), repo_root)

    out: dict[str, list[tuple[RequirementLink, str]]] = {}
    for requirement, link in local:
        state = "unverifiable"
        if link.node_id in paths:
            digests = every_digest(paths[link.node_id], readable)
            current = (
                None
                if digests is None
                else fingerprint(requirement.requirement, requirement.acceptance, digests)
            )
            state = link_state(link.fingerprint, current)
        out.setdefault(requirement.id, []).append((link, state))
    return out


def issue_state(stored: str | None, current: str | None) -> str:
    """One known issue's state from its stored and current fingerprints."""
    if stored is None:
        return "unchecked"
    if current is None:
        return "unverifiable"
    return "checked" if current == stored else "recheck"


def known_issue_state(issue: KnownIssue, node: Node, repo_root: Path) -> str:
    """`unchecked`, `unverifiable`, `checked` or `recheck` (SCHEMA.md §15).

    `node` is the node the issue sits on. `repo_root` is as in `anchored_digests`.
    """
    if issue.fingerprint is None:
        return "unchecked"
    return issue_state(issue.fingerprint, current_known_issue_fingerprint(node, repo_root))


def report(split: Staleness, nodes: list[str]) -> dict[str, Any]:
    """The `staleness` payload `kg_stats` and `kg_validate` both return.

    One shape from both tools, so an agent that orients with `kg_stats` and one
    that validates read the same numbers and can be compared.
    """
    return {
        "checked": True,
        "stale_files": len(split.stale),
        "stale_nodes": len(nodes),
        "files": split.stale[:SAMPLE],
        "nodes": nodes[:SAMPLE],
        "unbaselined_files": len(split.unbaselined),
        "unreadable_files": len(split.unreadable),
        "hint": REFRESH_HINT if split.stale else "",
    }


def unchecked(reason: str) -> dict[str, Any]:
    """The same payload when the source tree could not be located.

    Zeros with `checked: false`, never zeros alone: "nothing drifted" and "I
    could not look" are different answers and a count on its own conflates them.
    """
    return {
        "checked": False,
        "reason": reason,
        "stale_files": 0,
        "stale_nodes": 0,
        "files": [],
        "nodes": [],
        "unbaselined_files": 0,
        "unreadable_files": 0,
        "hint": "",
    }


__all__ = [
    "REFRESH_HINT",
    "SAMPLE",
    "Staleness",
    "anchored_digests",
    "classify",
    "current_known_issue_fingerprint",
    "current_link_fingerprint",
    "digest_tree",
    "every_digest",
    "fingerprint",
    "issue_state",
    "known_issue_fingerprint",
    "known_issue_state",
    "link_state",
    "local_link_states",
    "report",
    "requirement_state",
    "unchecked",
]
