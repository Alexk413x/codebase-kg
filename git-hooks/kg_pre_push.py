#!/usr/bin/env python3
"""Pre-push code-graph staleness check — vendored, stdlib-only, portable.

Reports when the commits you are about to push move the code away from what
`knowledge/code_graph.db` says about it:

  * a source file changed in this push that **no node anchors on** — code nobody
    mapped, whether it was added here or merely touched here;
  * a source file **deleted** in this push that the graph still anchors on — a
    pointer into code that is gone;
  * a **mapped** file whose contents no longer match the digest recorded when
    the graph was built (SCHEMA.md §6.3) — the anchor still resolves, so nothing
    else notices, but the description may no longer fit.

The third one is why the first two were not enough. A change set is mostly
status `M`, and a check that reads only `A` and `D` is silent through exactly
the drift that accumulates: on one repo it let a graph fall 48 commits behind,
of which two thirds were modifications it never mentioned.

The first three findings are scoped to the change set and are advisory. That
scoping is right for per-commit noise and wrong for a standing gap: a file that
drifts and is never re-derived is reported once, in the commit that touched it,
and never again. One consumer repo carried 47 stale files for months with every
one of these checks passing. So this hook also asks the repo-wide question —
every anchored file against its baseline — and **blocks on any stale mapped
file**.

The gate covers every stale file, including the ones this push touches. A push
is publication: it records the code on the remote, and a graph that lags the
code at that point stays wrong for everyone who reads it. Refresh the graph
before you push, or acknowledge the drift explicitly. In a repo that is kept
current no file is stale and this hook is silent.

When the gate blocks, the message tells the Claude session or the person
pushing to run `/codebase-kg:refresh`, commit the graph and push again. The
hook itself never runs a model.

A push also prints how many local requirement links are suspect (SCHEMA.md
§14.8), judged against the digests of the pushed tips. That line never changes
the exit code: requirements block nothing.

The escape hatches are deliberate and all explicit:

  * `KG_STALE_ACK=<n>` where `<n>` is the total stale-file count this run
    reports. It names the number on purpose — it stops matching the moment the
    count moves, so it cannot be set once in a shell profile and forgotten.
  * `SKIP_KG=1` skips the check entirely, as it does at commit time.
  * `git push --no-verify` skips every hook.

An unexpected error is never a block: `main` returns 0 on anything it did not
raise deliberately. A check that bricks pushes when it has a bug is worse than
no check.

The changeset comes from git's pre-push stdin (one `<local_ref> <local_sha>
<remote_ref> <remote_sha>` line per pushed ref), so it reflects exactly what is
being pushed — any branch, new branches (diffed from the merge-base with the
remote default, or every not-yet-remote commit), skipping ref deletions.

With no refs on stdin, the run cannot tell what is being published: a push with
nothing to publish, a manual run, and a hook that read stdin first all look the
same. It checks `HEAD` against the graph on disk, with `@{u}...HEAD` or
`origin/<default>...HEAD` as the change set, and blocks only when the checked-out
branch is main or master, or `HEAD` is detached.

This script has **no dependency** on the codebase-kg MCP package (sqlite3 is
stdlib), so it can be copied straight into any repo's hooks and runs anywhere
Python 3 + git exist.

Config (optional), from `.claude/codebase-kg.local.md` in the repo root:
`root` (only source under here counts) and `graph_path` (default
`knowledge/code_graph.db`; `kg_path` is still read for older checkouts).
"""

from __future__ import annotations

import ast
import hashlib
import io
import os
import posixpath
import re
import sqlite3
import string
import subprocess
import sys
import tempfile
import tokenize
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import NamedTuple

DEFAULT_GRAPH = "knowledge/code_graph.db"

# Fallback only. When the graph declares `covers` (schema v3+) that declaration
# wins outright, because it is the repo's own statement of what should be mapped
# rather than this file's guess. These extensions are what a graph with no
# declaration falls back to — and a graph in that state cannot report a file
# type it has never covered, which is exactly why `covers` exists.
EXCLUDE_EXT = {
    ".md", ".markdown", ".txt", ".json", ".lock", ".yaml", ".yml", ".toml",
    ".cfg", ".ini", ".gitignore", ".gitattributes", ".pro",
}
IGNORE_DIRS = {
    ".git", ".github", ".githooks", ".claude", "node_modules", "build", "dist",
    "out", ".venv", "venv", "__pycache__", ".gradle", ".idea", ".vscode",
    "target", "Pods", "DerivedData", ".next", "vendor",
}
_IGNORE_LOWER = {d.lower() for d in IGNORE_DIRS}


# Not thread-safe: a caller that sets this runs one check at a time. The hooks
# leave it None and git reads the process's working directory.
GIT_CWD: str | None = None


def _git(*args: str) -> str:
    # git prints paths as UTF-8; quotepath=off keeps non-ASCII names unescaped.
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=off", *args],
            cwd=GIT_CWD,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        ).stdout
    except OSError:
        return ""


def _is_zero(sha: str) -> bool:
    """git uses an all-zeros sha for 'no ref' (new branch / deleted ref)."""
    return bool(sha) and set(sha) == {"0"}


# --- content digest (verbatim copy of codebase_kg/writer.content_sha) --------
# Copied rather than imported: this file is vendored into repos that have no
# plugin install. tests/test_hook_parity.py asserts the two stay identical.
def content_sha(data: bytes) -> str:
    """SHA-256 of content, with CRLF folded to LF first."""
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


# --- comment-free digest (verbatim copy of codebase_kg/writer.comment_free_sha)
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


def blob_digests(specs: list[str]) -> dict[str, str]:
    """SHA-256 of each `<rev>:<path>` blob, skipping any git cannot resolve.

    See `_blobs` for how the blobs are read.
    """
    return {spec: content_sha(data) for spec, data in _blobs(specs).items()}


def blob_fingerprints(specs: list[str]) -> dict[str, str]:
    """The comment-free digest of each `<rev>:<path>` blob, as `blob_digests` reads them."""
    return {
        spec: comment_free_sha(spec.split(":", 1)[1], data)
        for spec, data in _blobs(specs).items()
    }


def _blobs(specs: list[str]) -> dict[str, bytes]:
    """The content of each `<rev>:<path>` blob, skipping any git cannot resolve.

    One `git cat-file --batch` for the whole set rather than a process per file:
    this runs while someone is waiting on a commit or a push, and a change set
    of a few hundred files is ordinary.

    The digest must be computed the same way `writer.content_sha` computes it,
    or every comparison reads as permanent drift — which is exactly what
    happened before `content_sha` folded CRLF: the builder hashes the working
    tree and this hashes the blob, and on a repo with `text=auto eol=lf` those
    differ for every text file on a Windows checkout.
    """
    if not specs:
        return {}
    try:
        proc = subprocess.run(
            ["git", "cat-file", "--batch"],
            input="\n".join(specs).encode("utf-8") + b"\n",
            cwd=GIT_CWD,
            capture_output=True,
            check=False,
        )
    except OSError:
        return {}
    out, pos, result = proc.stdout, 0, {}
    for spec in specs:
        nl = out.find(b"\n", pos)
        if nl < 0:
            break
        header = out[pos:nl].decode("utf-8", "replace").split()
        pos = nl + 1
        # `<spec> missing` for anything unresolvable — a path added in this
        # change has no blob at an older rev, which is not an error. No content
        # follows such a line, so `pos` is already correct.
        if len(header) < 3 or header[1] != "blob":
            continue
        try:
            size = int(header[2])
        except ValueError:
            break  # desynced from the stream — stop rather than misalign
        result[spec] = out[pos : pos + size]
        pos += size + 1  # git writes a newline after the content
    return result


def digests_for(paths: list[str], revs: list[str]) -> dict[str, str]:
    """SHA-256 per repo-relative path, read from the first `rev` that has it.

    Read out of git, never off disk. A push of a branch that is not checked out
    would otherwise be digested against whatever happens to be in the working
    tree and report drift on files the push does not touch. `""` as a rev means
    the index — `:path` is the staged blob, which is what a commit will contain.
    """
    return _digests_by_path(paths, revs, blob_digests)


def fingerprints_for(paths: list[str], revs: list[str]) -> dict[str, str]:
    """The comment-free digest per repo-relative path, read the same way as `digests_for`."""
    return _digests_by_path(paths, revs, blob_fingerprints)


def _digests_by_path(paths: list[str], revs: list[str], digest) -> dict[str, str]:
    out: dict[str, str] = {}
    for rev in revs:
        todo = [p for p in paths if p not in out]
        if not todo:
            break
        by_spec = {f"{rev}:{p}": p for p in todo}
        for spec, sha in digest(list(by_spec)).items():
            out[by_spec[spec]] = sha
    return out


def parse_push_refs(stdin_text: str) -> list[tuple[str, str, str, str]]:
    """Parse git's pre-push stdin: one
    `<local_ref> <local_sha> <remote_ref> <remote_sha>` line per ref pushed."""
    refs: list[tuple[str, str, str, str]] = []
    for line in stdin_text.splitlines():
        parts = line.split()
        if len(parts) == 4:
            refs.append((parts[0], parts[1], parts[2], parts[3]))
    return refs


def push_range() -> str | None:
    """Fallback for a manual run (no stdin): prefer the upstream tracking
    branch, else origin's default branch. Three-dot so only our side counts."""
    if _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").strip():
        return "@{u}...HEAD"
    for base in ("origin/main", "origin/master"):
        if _git("rev-parse", "--verify", "--quiet", base).strip():
            return f"{base}...HEAD"
    return None


def parse_name_status(out: str) -> list[tuple[str, str]]:
    """`(status, path)` pairs from `git diff --name-status` output."""
    pairs: list[tuple[str, str]] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0][:1]
        # A rename reports `R100\told\tnew` — the new path is what exists now,
        # and the old one is a deletion the graph may still be pointing at.
        if status == "R" and len(parts) >= 3:
            pairs.append(("D", parts[1]))
            pairs.append(("A", parts[2]))
        else:
            pairs.append((status, parts[-1]))
    return pairs


def changed_files(rng: str) -> list[tuple[str, str]]:
    """`(status, path)` pairs for a range. Status is git's letter: A/M/D/R…"""
    return parse_name_status(_git("diff", "--name-status", rng))


def _new_ref_range(local_sha: str) -> str | None:
    """Diff base for a branch that doesn't exist on the remote yet."""
    for base in ("origin/HEAD", "origin/main", "origin/master"):
        mb = _git("merge-base", base, local_sha).strip()
        if mb:
            return f"{mb}..{local_sha}"
    return None


def changed_files_for_ref(local_sha: str, remote_sha: str) -> list[tuple[str, str]]:
    """Files changed in the commits this ref push would publish."""
    if not _is_zero(remote_sha):
        # Three-dot: diff from the merge-base, so remote-side commits (e.g. on
        # a diverged ref being force-pushed) don't count as our changes.
        return changed_files(f"{remote_sha}...{local_sha}")
    rng = _new_ref_range(local_sha)
    if rng is not None:
        return changed_files(rng)
    # No remote base at all (e.g. first push to an empty remote): every commit
    # not already on some remote-tracking ref is being published.
    pairs: list[tuple[str, str]] = []
    for c in _git("rev-list", local_sha, "--not", "--remotes").split():
        out = _git("diff-tree", "--no-commit-id", "--name-status", "-r", "--root", c)
        pairs += parse_name_status(out)
    return pairs


def changed_files_for_push(refs: list[tuple[str, str, str, str]]) -> list[tuple[str, str]]:
    """Union of changed files across every ref being pushed. Ref deletions
    (all-zeros local sha) publish no commits and are skipped."""
    pairs: list[tuple[str, str]] = []
    for _local_ref, local_sha, _remote_ref, remote_sha in refs:
        if _is_zero(local_sha):
            continue  # deleting a remote ref — nothing pushed
        pairs += changed_files_for_ref(local_sha, remote_sha)
    return list(dict.fromkeys(pairs))


def push_tips(refs: list[tuple[str, str, str, str]]) -> list[str]:
    """The commits being published, in the order git listed their refs.

    These are the revisions whose blobs are the content of this push, so they
    are what a digest comparison has to read. Ordered rather than merged: a push
    of several refs is rare, and trying them in turn resolves each path against
    the first tip that has it instead of guessing.
    """
    return [local for _lr, local, _rr, _rs in refs if not _is_zero(local)]


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    cfg: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line and not line.lstrip().startswith("#"):
            k, _, v = line.partition(":")
            v = re.sub(r"\s+#.*$", "", v).strip().strip("'\"")
            if k.strip() and v and not v.startswith("<"):
                cfg[k.strip().lower()] = v
    return cfg


def load_config(repo: Path) -> dict[str, str]:
    local = repo / ".claude" / "codebase-kg.local.md"
    try:
        if local.is_file():
            return _parse_frontmatter(local.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    return {}


def graph_path(repo: Path, cfg: dict[str, str]) -> str:
    """The graph path relative to the repo root, as git names it.

    A configured path can be absolute, and git resolves none of those. A path
    outside the repo comes back absolute. `kg_path` is honored so a checkout
    predating the rename keeps working.
    """
    raw = cfg.get("graph_path") or cfg.get("kg_path") or DEFAULT_GRAPH
    rel = raw.replace("\\", "/").removeprefix("./")
    target = Path(os.path.realpath(repo / rel))
    for parent in target.parents:
        # `samefile` also matches a root spelled through a link or in another case.
        try:
            if os.path.samefile(parent, repo):
                return target.relative_to(parent).as_posix()
        except OSError:
            continue
    return target.as_posix()


def find_graph_rel(repo: Path, cfg: dict[str, str]) -> str | None:
    """`graph_path` when the working tree has that file, else None."""
    rel = graph_path(repo, cfg)
    return rel if (repo / rel).is_file() else None


# --- declared coverage (verbatim copy of codebase_kg/coverage.py) -------------
# Copied rather than imported: this file is vendored into repos that have no
# plugin install. tests/test_hook_parity.py asserts the two stay identical.
def glob_to_regex(pattern: str) -> str:
    """One gitignore-flavoured glob as a regex source string."""
    pattern = pattern.strip().replace("\\", "/")
    if not pattern:
        return "(?!)"
    if pattern.endswith("/"):
        pattern += "**"
    out: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        if pattern.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out)


def compile_patterns(patterns):
    """All patterns as one alternation, or None when there are none."""
    parts = [glob_to_regex(p) for p in patterns if p and p.strip()]
    if not parts:
        return None
    return re.compile("^(?:" + "|".join(parts) + ")$")


def matches_any(path: str, compiled) -> bool:
    if compiled is None:
        return False
    return compiled.match(path.replace("\\", "/")) is not None


def parse_patterns(raw):
    """A stored meta value back into a pattern list: one glob per line."""
    if not raw:
        return []
    return [line.strip() for line in raw.splitlines() if line.strip()]


# --- staleness (verbatim copy of codebase_kg/staleness.py) -------------------
# Copied rather than imported, same as everything above. Drift here would mean
# the hooks and `kg_stats` disagree about how many files are stale, which is the
# exact failure the one-helper rule exists to prevent.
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


# --- end verbatim copy --------------------------------------------------------


# --- requirement links (verbatim copy of codebase_kg/staleness.py) ------------
# Copied rather than imported, same as everything above. Stored fingerprints
# depend on this byte layout.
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


def link_state(stored: str | None, current: str | None) -> str:
    """One link's state from its stored and current fingerprints."""
    if stored is None:
        return "unconfirmed"
    if current is None:
        return "unverifiable"
    return "confirmed" if stored == current else "suspect"


# --- end verbatim copy --------------------------------------------------------


def anchor_key(path: str) -> str:
    """An anchor path as the package keys it (`models.posix_path`), so digests line up."""
    out = path.replace("\\", "/")
    return posixpath.normpath(out) if out else out


class RequirementLink(NamedTuple):
    """One `node_id` row of `requirement_link`, with what its fingerprint covers.

    `anchors` holds the node's root-relative paths, or None when the graph has no
    such node.
    """

    requirement_id: str
    title: str
    requirement: str
    acceptance: str
    node_id: str
    fingerprint: str | None
    anchors: tuple[str, ...] | None


def read_requirement_links(db: Path) -> list[RequirementLink]:
    """The graph's local requirement links, ordered by requirement, node and kind.

    `target` links are left out: a hook opens no peer graph. A graph without the
    requirement tables, or one sqlite cannot read, has no links.
    """
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    try:
        rows = conn.execute(
            "SELECT r.id, r.title, r.requirement, r.acceptance, l.node_id, l.fingerprint, n.id"
            " FROM requirement_link AS l"
            " JOIN requirement AS r ON r.id = l.req_id"
            " LEFT JOIN node AS n ON n.id = l.node_id"
            " WHERE l.node_id IS NOT NULL"
            " ORDER BY r.id, l.node_id, l.kind"
        ).fetchall()
        anchors: dict[str, set[str]] = {}
        for node_id, path in conn.execute(
            "SELECT node_id, path FROM anchor"
            " WHERE node_id IN (SELECT node_id FROM requirement_link)"
        ):
            anchors.setdefault(node_id, set()).add(anchor_key(path))
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [
        RequirementLink(*row, None if found is None else tuple(sorted(anchors.get(found, ()))))
        for *row, found in rows
    ]


def link_states(
    links: Iterable[RequirementLink], digests: Mapping[str, str]
) -> list[tuple[RequirementLink, str]]:
    """Each link with its state, in input order. `digests` is keyed by anchor path."""
    out: list[tuple[RequirementLink, str]] = []
    for link in links:
        state = "unverifiable"
        if link.anchors is not None:
            current = None
            if all(path in digests for path in link.anchors):
                covered = {path: digests[path] for path in link.anchors}
                current = fingerprint(link.requirement, link.acceptance, covered)
            state = link_state(link.fingerprint, current)
        out.append((link, state))
    return out


def suspect_count(links: Iterable[RequirementLink], digests: Mapping[str, str]) -> int:
    return sum(state == "suspect" for _, state in link_states(links, digests))


def suspect_text(n: int) -> str:
    """The line the pre-push and SessionStart hooks share (SCHEMA.md §14.8)."""
    return f"{n} requirement links are suspect; kg_requirement shows them"


def link_paths(links: Iterable[RequirementLink]) -> list[str]:
    """The anchor paths to digest before judging `links`.

    A link without a stored fingerprint is never suspect, so its anchors need no digest.
    """
    return sorted(
        {path for link in links if link.fingerprint is not None for path in link.anchors or ()}
    )


def requirements_by_path(
    links: Iterable[RequirementLink], paths: Iterable[str]
) -> dict[str, list[tuple[str, str]]]:
    """`(id, title)` of the requirements each path serves; a path serving none is left out."""
    served: dict[str, set[tuple[str, str]]] = {}
    for link in links:
        for path in link.anchors or ():
            served.setdefault(path, set()).add((link.requirement_id, link.title))
    return {path: sorted(served[path]) for path in paths if path in served}


TITLE_CAP = 120


def _printable(text: str, cap: int | None = None) -> str:
    """`text` with every non-printable character replaced by `?`, cut to `cap` characters."""
    clean = "".join(ch if ch.isprintable() else "?" for ch in text)
    return clean if cap is None else clean[:cap]


def requirements_on_changed(
    db: Path, root: str, changed: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """The changed files that serve requirements, as (repo-relative path, "ID (title), ..."), sorted."""
    # `_rel_to_root` returns a path outside `root` unchanged, where it can equal an anchor.
    keyed = {
        _rel_to_root(rel, root): rel
        for _, rel in changed
        if not root or rel.startswith(root + "/")
    }
    found = requirements_by_path(read_requirement_links(db), keyed)
    return [
        (
            keyed[key],
            ", ".join(
                f"{_printable(req_id)} ({_printable(title, TITLE_CAP)})" for req_id, title in found[key]
            ),
        )
        for key in sorted(found)
    ]


def is_source(rel: str, root: str, graph_rel: str | None, covers=None, exempt=None) -> bool:
    """Does a changed file count as source the graph should have mapped?

    With a `covers` declaration the answer comes from the repo's own statement
    of scope; without one it falls back to the extension deny-list, which cannot
    see a file type nobody has ever covered.
    """
    rel = rel.replace("\\", "/")
    if graph_rel and rel == graph_rel:
        return False
    if root and not (rel == root or rel.startswith(root.rstrip("/") + "/")):
        return False
    parts = rel.split("/")
    # The declaration is consulted *before* IGNORE_DIRS, not after. Those
    # directory names are a guess at what is never source; `covers` is the
    # repo's own statement of what is. A repo that declares `.githooks/*` was
    # being told its files did not count, by a deny-list that outranked the
    # declaration this function documents as winning outright.
    if covers is not None:
        key = _rel_to_root(rel, root)
        return matches_any(key, covers) and not matches_any(key, exempt)
    if {p.lower() for p in parts[:-1]} & _IGNORE_LOWER:
        return False
    suffix = ("." + rel.rsplit(".", 1)[1].lower()) if "." in parts[-1] else ""
    return suffix not in EXCLUDE_EXT


class Graph(NamedTuple):
    """What the check needs out of the store, read once."""

    root: str
    anchored: set[str]
    covers: list[str]
    exempt: list[str]
    baselines: dict[str, str]  # root-relative path → sha256 at build time (§6.3)
    nodes_by_path: dict[str, list[str]]  # which nodes a stale file puts in doubt


def read_graph(db: Path) -> Graph | None:
    """The graph's root, anchors, coverage declaration and source baselines, or
    None if it can't be read.

    Unreadable is not an error worth shouting about in a push hook — the check
    simply doesn't run. A graph predating the `source` table reads as no
    baselines, which means no drift reported: absent evidence, never "unchanged".
    """
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        meta = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('root', 'covers', 'exempt')"
            )
        }
        # node_id alongside path in the same scan: a stale file is only worth
        # reporting because of the descriptions written against it, and a second
        # query for those would read the same table twice.
        nodes_by_path: dict[str, list[str]] = {}
        for node_id, raw in conn.execute("SELECT node_id, path FROM anchor"):
            nodes_by_path.setdefault(anchor_key(raw), []).append(node_id)
        paths = set(nodes_by_path)
        try:
            baselines = {
                anchor_key(r[0]): r[1] for r in conn.execute("SELECT path, sha FROM source")
            }
        except sqlite3.DatabaseError:
            # Schema predates the table. The other two checks still work, so
            # losing the baselines must not lose the whole run.
            baselines = {}
    except sqlite3.DatabaseError:
        return None
    finally:
        conn.close()
    return Graph(
        meta.get("root", ""),
        paths,
        parse_patterns(meta.get("covers")),
        parse_patterns(meta.get("exempt")),
        baselines,
        {p: sorted(set(ids)) for p, ids in nodes_by_path.items()},
    )


def norm_root(root: str) -> str:
    """`root` as a comparable prefix: posix separators, no slashes, `.` folded to ``.

    `.` and `` both mean the whole repo, but a literal `.` is truthy while being
    a prefix of no repo-relative path -- so every `startswith` against it fails
    and the graph matches nothing. It hides because the package JOINS paths
    (`repo / "."` is `repo`) while this file COMPARES them.
    """
    out = str(root).strip().replace("\\", "/").strip("/")
    return "" if out == "." else out


def _rel_to_root(rel: str, root: str) -> str:
    """A repo-relative path, re-expressed relative to the graph's `root`.

    Anchors are stored relative to `root` (SCHEMA.md §3) while git reports paths
    relative to the repo, so one of the two has to be translated before they can
    be compared.
    """
    rel = rel.replace("\\", "/")
    root = norm_root(root)
    if root and rel.startswith(root + "/"):
        return rel[len(root) + 1 :]
    return rel


def _root_to_rel(path: str, root: str) -> str:
    """An anchor path (relative to the graph's `root`) back to a repo-relative one.

    The inverse of `_rel_to_root`, needed because git only answers about
    repo-relative paths and anchors are never stored that way (SCHEMA.md §3).
    """
    root = norm_root(root)
    return f"{root}/{path}" if root else path


def repo_digests(graph: Graph, root: str, revs: list[str]) -> dict[str, str]:
    """The digest of every anchored file in `revs`, keyed by anchor path.

    Read from `revs` rather than the working tree for the same reason the change
    set is: a push of a branch that is not checked out would otherwise be
    compared against whatever happens to be on disk.
    """
    by_rel = {_root_to_rel(p, root): p for p in sorted(graph.anchored)}
    return {by_rel[rel]: sha for rel, sha in digests_for(list(by_rel), revs).items()}


def repo_fingerprints(graph: Graph, root: str, revs: list[str]) -> dict[str, str]:
    """`repo_digests` for the comment-free digests, keyed by anchor path."""
    by_rel = {_root_to_rel(p, root): p for p in sorted(graph.anchored)}
    return {by_rel[rel]: sha for rel, sha in fingerprints_for(list(by_rel), revs).items()}


def repo_staleness(graph: Graph, root: str, revs: list[str]) -> Staleness:
    """Every anchored file in the repo against its baseline, read out of git.

    The question neither hook was asking. `analyze` compares a change set, so a
    file that drifts and is never re-derived is named once and then never again;
    this compares the whole map, so stale files cannot go quiet by being old.
    """
    return classify(
        sorted(graph.anchored),
        graph.baselines,
        repo_digests(graph, root, revs),
        repo_fingerprints(graph, root, revs),
    )


def stale_nodes(graph: Graph, paths: list[str]) -> list[str]:
    """The nodes anchored on any of `paths` — what actually has to be re-read."""
    out: set[str] = set()
    for path in paths:
        out.update(graph.nodes_by_path.get(path, ()))
    return sorted(out)


def standing_line(stale: list[str], nodes: list[str], graph_rel: str) -> str:
    """The repo-wide total as one line, shared by both hooks.

    One line on purpose. The change-set report is already scoped and worth
    reading; the repo-wide total only needs to stop being invisible, and a
    second block at every commit would make people stop reading the first.
    """
    return (
        f"[codebase-kg] Repo-wide: {len(stale)} mapped file(s) and {len(nodes)} node(s) "
        f"no longer match what {graph_rel} was built against. Run /codebase-kg:audit."
    )


# --- the push rule: one function for the git hook and the agent gate ---------
def graph_blob(rev: str, rel: str) -> bytes | None:
    """The graph file as committed at `rev`, or None when that commit has no such file."""
    try:
        proc = subprocess.run(
            ["git", "show", f"{rev}:{rel}"], cwd=GIT_CWD, capture_output=True, check=False
        )
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


class TipGraph(NamedTuple):
    """The graph that one pushed commit is checked against."""

    rev: str
    rel: str
    db: Path
    graph: Graph


def disk_graph(repo: Path, rev: str, cfg: dict[str, str]) -> TipGraph | None:
    """The graph in the working tree, for a check of `rev`, or None when there is no readable one."""
    rel = find_graph_rel(repo, cfg)
    graph = read_graph(repo / rel) if rel is not None else None
    return TipGraph(rev, rel, repo / rel, graph) if rel is not None and graph is not None else None


@contextmanager
def tip_graph(repo: Path, rev: str, cfg: dict[str, str]) -> Iterator[TipGraph | None]:
    """The graph committed at `rev`, as a temporary file for the length of the block.

    A push is checked against the graph in the commit it publishes, so a graph
    refreshed in the working tree and not committed does not count. When that
    commit holds no readable database (an untracked graph, a Git LFS pointer, a
    submodule, a path in another case), this yields the graph on disk, or None.
    """
    rel = graph_path(repo, cfg)
    data = graph_blob(rev, rel)
    fd, name = tempfile.mkstemp(suffix=".db")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data or b"")
        graph = read_graph(Path(name)) if data is not None else None
        yield TipGraph(rev, rel, Path(name), graph) if graph is not None else disk_graph(repo, rev, cfg)
    finally:
        os.unlink(name)


class Verdict(NamedTuple):
    """The mapped files a push publishes that no longer match their baselines."""

    stale: list[str]  # repo-relative
    nodes: list[str]  # the nodes anchored on those files
    graph_rel: str


def tip_stale(
    tip: TipGraph,
    root: str,
    digests: Mapping[str, str],
    fingerprints: Mapping[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """The mapped files at one pushed commit that no longer match their baselines, repo-relative,
    and the nodes anchored on them. `digests` are the anchored files' digests at that commit, and
    `fingerprints` their comment-free digests (see `classify`)."""
    split = classify(sorted(tip.graph.anchored), tip.graph.baselines, digests, fingerprints)
    return [_root_to_rel(p, root) for p in split.stale], stale_nodes(tip.graph, split.stale)


def stale_for_tips(repo: Path, revs: list[str]) -> Verdict | None:
    """The stale mapped files for the commits a push publishes, or None when none has a graph.

    Both gates use the rule in `tip_stale`, so they cannot disagree. Each commit is
    checked against the graph `tip_graph` gives for it, and the result is the union
    over the commits.
    """
    cfg = load_config(repo)
    stale: set[str] = set()
    nodes: set[str] = set()
    graph_rel: str | None = None
    for rev in dict.fromkeys(revs):
        with tip_graph(repo, rev, cfg) as tip:
            if tip is None:
                continue
            graph_rel = tip.rel
            root = norm_root(cfg.get("root") or tip.graph.root)
            files, on = tip_stale(
                tip, root, repo_digests(tip.graph, root, [rev]), repo_fingerprints(tip.graph, root, [rev])
            )
            stale.update(files)
            nodes.update(on)
    if graph_rel is None:
        return None
    return Verdict(sorted(stale), sorted(nodes), graph_rel)


class Findings(NamedTuple):
    """The three ways a change set can move the code away from the graph."""

    unmapped: list[str]  # source in this change that no node anchors on
    deleted: list[str]  # source removed that the graph still anchors on
    drifted: list[str]  # mapped source whose bytes no longer match the baseline


def drift_candidates(
    changed: list[tuple[str, str]],
    root: str,
    graph_rel: str | None,
    anchored: set[str],
    covers: list[str] | None = None,
    exempt: list[str] | None = None,
) -> list[str]:
    """The paths worth digesting: in-scope source that a node actually anchors.

    Split out of `analyze` so the caller hashes only files that could possibly
    drift. Digesting the whole change set would read blobs for deletions and for
    files nobody mapped, which no comparison would ever use.
    """
    covers_re = compile_patterns(covers or [])
    exempt_re = compile_patterns(exempt or [])
    out: list[str] = []
    for status, rel in changed:
        if status == "D" or not is_source(rel, root, graph_rel, covers_re, exempt_re):
            continue
        if _rel_to_root(rel, root) in anchored:
            out.append(rel)
    return list(dict.fromkeys(out))


def analyze(
    changed: list[tuple[str, str]],
    root: str,
    graph_rel: str | None,
    anchored: set[str],
    covers: list[str] | None = None,
    exempt: list[str] | None = None,
    baselines: dict[str, str] | None = None,
    current: dict[str, str] | None = None,
    fingerprints: dict[str, str] | None = None,
) -> Findings:
    """Split the changeset into unmapped / deleted / drifted.

    `baselines` maps a root-relative path to the digest recorded when the graph
    was built; `current` maps a repo-relative path to its digest in the change
    set being checked, and `fingerprints` to its comment-free digest (see
    `classify`). With neither, the drift bucket is empty — a missing
    baseline reads as "no baseline", never as "unchanged" (SCHEMA.md §6.3).
    """
    covers_re = compile_patterns(covers or [])
    exempt_re = compile_patterns(exempt or [])
    baselines = baselines or {}
    current = current or {}
    fingerprints = fingerprints or {}
    unmapped: list[str] = []
    deleted: list[str] = []
    drifted: list[str] = []
    for status, rel in changed:
        if not is_source(rel, root, graph_rel, covers_re, exempt_re):
            continue
        key = _rel_to_root(rel, root)
        if status == "D":
            if key in anchored:
                deleted.append(rel)
        elif key not in anchored:
            # Not keyed on `A`. A file nobody mapped is a gap whether it was
            # added in this change or merely touched by it — keying on `A` alone
            # meant a file that predates the graph stayed invisible forever.
            unmapped.append(rel)
        else:
            base, now = baselines.get(key), current.get(rel)
            if base and now and base != now and base != fingerprints.get(rel):
                drifted.append(rel)
    # A push spanning several commits reports one path under more than one
    # status, so the same file reaches a bucket twice and the count doubles.
    return Findings(*(list(dict.fromkeys(b)) for b in (unmapped, deleted, drifted)))


def _block(msg: list[str], files: list[str], heading: str, marker: str) -> None:
    """One findings section, capped so a large change set stays readable."""
    msg.append(f"[codebase-kg]   {heading}")
    for f in files[:15]:
        msg.append(f"[codebase-kg]     {marker} {f}")
    if len(files) > 15:
        msg.append(f"[codebase-kg]     … and {len(files) - 15} more")
    msg.append("[codebase-kg]")


def _emit(
    findings: Findings, graph_rel: str, action: str = "push", blocked: bool = False
) -> None:
    """Report the findings on stderr.

    `action` names the change set being reported on. It is a parameter because
    this function is shared with the commit hook: hardcoding "push" made that
    hook announce a push that was not happening, and the fix at the time was a
    correcting line printed underneath — so every commit-time report contradicted
    its own header two lines later.

    `blocked` suppresses the two advisory lines for the same reason. These
    findings are still advisory when a push is blocked — the block comes from the
    stale files, reported separately below them — but a header promising the push is
    going through, three lines above one saying it is not, is the same defect.
    """
    unmapped, deleted, drifted = findings
    scope = "staged changes" if action == "commit" else "commits being pushed"
    header = f"[codebase-kg] Code-graph staleness check on the {scope}"
    msg = [
        header + "." if blocked else header + f" (advisory - your {action} is going through).",
        "[codebase-kg]",
    ]
    if deleted:
        _block(msg, deleted, f"{len(deleted)} deleted file(s) still anchored in {graph_rel}:", "-")
    if unmapped:
        _block(msg, unmapped, f"{len(unmapped)} source file(s) that no node covers:", "+")
    if drifted:
        _block(
            msg,
            drifted,
            f"{len(drifted)} mapped file(s) changed since {graph_rel} was built - "
            "the anchors still resolve, the descriptions may not:",
            "~",
        )
    msg.append("[codebase-kg]   Run  /codebase-kg:refresh  to bring the graph back in line.")
    if not blocked:
        msg.append("[codebase-kg]   Nothing is blocked; this is a heads-up.")
    sys.stderr.write("\n".join(msg) + "\n")


def _emit_stale(
    stale: list[str],
    nodes: list[str],
    graph_rel: str,
    root: str,
    blocked: bool,
) -> None:
    """Report the repo-wide total, list every stale file, and give the verdict.

    Paths are converted back to repo-relative for display. They arrive relative
    to the graph's `root`, which is what the comparison needs and is not what
    the findings above them print — one report naming `ui/Known.kt` and
    `src/domain/Ranker.kt` for the same kind of thing reads as two different
    files.
    """
    msg = ["[codebase-kg]", standing_line(stale, nodes, graph_rel)]
    msg.append("[codebase-kg]")
    _block(
        msg,
        [_root_to_rel(p, root) for p in stale],
        f"{len(stale)} mapped file(s) no longer match the graph:",
        "~",
    )
    if not blocked:
        # `_block` closes with a separator for whatever follows it. Nothing does.
        while msg and msg[-1] == "[codebase-kg]":
            msg.pop()
        sys.stderr.write("\n".join(msg) + "\n")
        return
    msg += [
        "[codebase-kg] PUSH BLOCKED. A commit is provisional; a push is publication,",
        "[codebase-kg] and the graph no longer matches the code you are publishing.",
        "[codebase-kg]",
        "[codebase-kg]   Fix it:         run /codebase-kg:refresh, commit the graph, push again",
        f"[codebase-kg]   Accept it once: KG_STALE_ACK={len(stale)} git push ...",
        "[codebase-kg]   Skip the check: SKIP_KG=1 git push ...  (or git push --no-verify)",
        "[codebase-kg]",
        "[codebase-kg] The ack names the count on purpose: it stops matching as soon as",
        "[codebase-kg] the count moves, so it cannot be set once and forgotten.",
    ]
    sys.stderr.write("\n".join(msg) + "\n")


def acknowledged(stale: list[str]) -> bool:
    """Is this exact set of stale files already acknowledged for this push?

    `KG_STALE_ACK` must name the count. An ack that meant "yes, whatever the
    number" is the `--no-verify`-and-forget failure in a different spelling: set
    it once and the gate is off for good, including for every file that rots
    afterwards. Naming the number makes the acknowledgement expire on its own.
    """
    ack = os.environ.get("KG_STALE_ACK", "").strip()
    return ack.isascii() and ack.isdigit() and int(ack) == len(stale)


def head_blocks() -> bool:
    """Without refs, stale files block on main, master or a detached HEAD, and only warn elsewhere."""
    head = _git("symbolic-ref", "--quiet", "HEAD").strip()
    return head in ("", "refs/heads/main", "refs/heads/master")


def _suspect_line(db: Path, digests: Mapping[str, str]) -> tuple[int, str | None]:
    """The suspect count for one pushed commit and the line that reports it, or None for no line."""
    # Catches everything here: an error that reached `main` would return 0 and
    # release a push the staleness gate blocked.
    try:
        count = suspect_count(read_requirement_links(db), digests)
        return count, (f"[codebase-kg] {suspect_text(count)}" if count else None)
    except Exception as exc:  # noqa: BLE001
        return 0, f"[codebase-kg] requirement check did not run: {exc}"


def main() -> int:
    """Run the check. Returns 1 only for unacknowledged stale mapped files.

    Every other outcome — no graph, an unreadable one, findings in the change
    set, or a bug in here — returns 0. A staleness check that can fail a push by
    crashing is worse than no staleness check.
    """
    try:
        return _run()
    except Exception as exc:  # noqa: BLE001 - never fail a push over this
        sys.stderr.write(f"[codebase-kg] staleness check did not run: {exc}\n")
        return 0


def _run() -> int:
    """Run the check. Returns 1 only for unacknowledged stale mapped files."""
    if os.environ.get("SKIP_KG", "").strip():
        return 0
    repo = Path(_git("rev-parse", "--show-toplevel").strip() or ".").resolve()
    cfg = load_config(repo)

    # git feeds the pushed refs on stdin — that is the authoritative changeset.
    # Only when stdin gives none, fall back to guessing a range.
    stdin_text = "" if sys.stdin.isatty() else sys.stdin.read()
    refs = parse_push_refs(stdin_text)
    if refs and not push_tips(refs):
        return 0  # only ref deletions: no commits are published
    if refs:
        pairs = [
            (local, changed_files_for_ref(local, remote))
            for _lr, local, _rr, remote in refs
            if not _is_zero(local)
        ]
    else:
        rng = push_range()
        if rng is None:
            return 0  # nothing to compare against — advisory checks stay quiet
        pairs = [("HEAD", changed_files(rng))]

    unmapped: dict[str, None] = {}
    deleted: dict[str, None] = {}
    drifted: dict[str, None] = {}
    stale: dict[str, None] = {}
    nodes: dict[str, None] = {}
    graph_rel: str | None = None
    suspect_lines: list[tuple[int, str]] = []
    for rev, changed in pairs:
        with tip_graph(repo, rev, cfg) if refs else nullcontext(disk_graph(repo, rev, cfg)) as tip:
            if tip is None:
                continue
            root = norm_root(cfg.get("root") or tip.graph.root)
            candidates = drift_candidates(
                changed, root, tip.rel, tip.graph.anchored, tip.graph.covers, tip.graph.exempt
            )
            current = digests_for(candidates, [rev]) if candidates else {}
            fingerprints = fingerprints_for(candidates, [rev]) if candidates else {}
            found = analyze(
                changed, root, tip.rel, tip.graph.anchored, tip.graph.covers, tip.graph.exempt,
                tip.graph.baselines, current, fingerprints,
            )
            unmapped.update(dict.fromkeys(found.unmapped))
            deleted.update(dict.fromkeys(found.deleted))
            drifted.update(dict.fromkeys(found.drifted))
            digests = repo_digests(tip.graph, root, [rev])
            files, on = tip_stale(tip, root, digests, repo_fingerprints(tip.graph, root, [rev]))
            stale.update(dict.fromkeys(files))
            nodes.update(dict.fromkeys(on))
            graph_rel = tip.rel
            count, line = _suspect_line(tip.db, digests)
            if line is not None:
                suspect_lines.append((count, line))

    stale_list = list(stale)
    unacknowledged = bool(stale_list) and not acknowledged(stale_list)
    blocked = unacknowledged and (bool(refs) or head_blocks())
    if unacknowledged and not blocked:
        sys.stderr.write("[codebase-kg] Warning only: this push does not target main. Refresh the graph before the work merges.\n")
    findings = Findings(list(unmapped), list(deleted), list(drifted))
    if graph_rel is None:
        graph_rel = graph_path(repo, cfg)
    if any(findings):
        _emit(findings, graph_rel, blocked=blocked)
    if stale_list:
        _emit_stale(stale_list, list(nodes), graph_rel, "", blocked)
    if suspect_lines:
        sys.stderr.write(max(suspect_lines, key=lambda item: item[0])[1] + "\n")
    return 1 if blocked else 0

if __name__ == "__main__":
    sys.exit(main())
