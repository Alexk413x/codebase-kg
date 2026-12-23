"""The two vendored hook files must agree, and nothing else was checking that.

`git-hooks/kg_pre_push.py` and `hooks/_config.py` are deliberately stdlib-only
and deliberately do **not** import `codebase_kg` — they get copied into repos
that have no plugin install. That constraint forces the same helpers to exist
twice; it does not license them to disagree.

They had already drifted: `hooks/_config.py` was missing five entries from
`IGNORE_DIRS` and one from the extension list, so the hooks treated files in
`Pods/` and `node_modules/` as source that both other surfaces correctly
ignored. Nothing failed — the only thing holding them together was a comment
saying "match the pre-push gate's logic".

These tests are that comment, made executable.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "git-hooks"))
sys.path.insert(0, str(ROOT / "hooks"))

import _config
import kg_pre_push
from codebase_kg import requirement_tools, schema, staleness, upgrade, writer
from codebase_kg.models import Anchor, Meta, Node, Requirement, RequirementLink
from codebase_kg.store import CodeGraph

# DEFAULTS is dict[str, object]; the extension list is the one entry
# tests need as a real list.
EXCLUDE_EXT = cast("list[str]", _config.DEFAULTS["exclude_ext"])


# --- the shared constants ----------------------------------------------------
def test_ignore_dirs_are_identical() -> None:
    assert _config.IGNORE_DIRS == kg_pre_push.IGNORE_DIRS


def test_ignore_dirs_match_the_package_copy_too() -> None:
    """There are *three* copies, and only two were being compared.

    `tools.py` carries its own `IGNORE_DIRS` for the coverage walk, with a
    comment claiming it "mirrors the pre-push gate's list" — the same comment
    that was the only thing holding the other two together, right up until they
    drifted. The third copy was outside the net entirely.
    """
    from codebase_kg import tools

    assert tools.IGNORE_DIRS == kg_pre_push.IGNORE_DIRS
    assert tools._IGNORE_LOWER == {d.lower() for d in tools.IGNORE_DIRS}


def test_excluded_extensions_are_identical() -> None:
    assert set(EXCLUDE_EXT) == kg_pre_push.EXCLUDE_EXT


def test_ignore_dirs_case_folding_is_precomputed_in_both() -> None:
    # The set is NOT all-lowercase (`Pods`, `DerivedData`), so both files must
    # fold case when comparing — comparing raw would silently stop ignoring
    # exactly the vendored directories that motivated adding them.
    assert _config._IGNORE_LOWER == kg_pre_push._IGNORE_LOWER
    assert _config._IGNORE_LOWER == {d.lower() for d in _config.IGNORE_DIRS}


def test_default_graph_path_matches() -> None:
    assert _config.DEFAULTS["graph_path"] == kg_pre_push.DEFAULT_GRAPH


# --- the shared frontmatter rules --------------------------------------------
LOCAL_MD = """---
codebase: android
root: app/src/main   # java only
graph_path: knowledge/code_graph.db
counterpart: <peer path>
language: kotlin
---

Prose below the frontmatter is ignored.
"""


@pytest.mark.parametrize("key, expected", [
    ("codebase", "android"),
    ("root", "app/src/main"),      # the inline comment must be stripped
    ("graph_path", "knowledge/code_graph.db"),
    ("language", "kotlin"),
])
def test_both_parsers_agree_on_values(key: str, expected: str) -> None:
    assert _config._parse_frontmatter(LOCAL_MD)[key] == expected
    assert kg_pre_push._parse_frontmatter(LOCAL_MD)[key] == expected


def test_both_parsers_reject_a_placeholder() -> None:
    # `counterpart: <peer path>` is the template's "not set" spelling.
    assert "counterpart" not in _config._parse_frontmatter(LOCAL_MD)
    assert "counterpart" not in kg_pre_push._parse_frontmatter(LOCAL_MD)


def test_a_comment_tail_does_not_silently_disable_the_hook() -> None:
    # The concrete regression: an un-stripped comment made `root` match no file,
    # so the hooks classified every file as unmapped and went quiet.
    root = _config._parse_frontmatter(LOCAL_MD)["root"]
    assert "#" not in str(root)


# --- the copied glob matcher -------------------------------------------------
# `kg_pre_push` carries a verbatim copy of coverage.py's pattern helpers, for
# the same reason as everything above: it runs in repos with no plugin install.
# Drift here would mean the push hook and `kg_validate` disagree about which
# files are in scope — silently, and in the direction of saying nothing.
GLOB_CASES = [
    ("app/src/**/*.kt", "app/src/Main.kt", True),
    ("app/src/**/*.kt", "app/src/a/b/Main.kt", True),
    ("app/src/**/*.kt", "app/other/Main.kt", False),
    ("app/*.kt", "app/a/b/Main.kt", False),          # * must not cross a '/'
    ("**/*.gradle.kts", "build.gradle.kts", True),
    ("**/*.gradle.kts", "app/build.gradle.kts", True),
    ("res/", "res/values/strings.xml", True),        # trailing / means "beneath"
    ("res/", "resources/x.xml", False),
    ("?.kt", "A.kt", True),
    ("?.kt", "AB.kt", False),
    ("a+b/*.kt", "a+b/X.kt", True),                  # regex metachars stay literal
]


@pytest.mark.parametrize("pattern, path, expected", GLOB_CASES)
def test_both_glob_matchers_agree(pattern: str, path: str, expected: bool) -> None:
    from codebase_kg import coverage

    pkg = coverage.matches_any(path, coverage.compile_patterns([pattern]))
    hook = kg_pre_push.matches_any(path, kg_pre_push.compile_patterns([pattern]))
    assert pkg == hook == expected


def test_copied_helpers_are_textually_identical() -> None:
    """Behavioural cases cover what someone thought to test; this covers the rest.

    Comparing the source text catches drift in a branch no case exercises, which
    is precisely how `IGNORE_DIRS` drifted before anyone noticed.
    """
    import inspect

    from codebase_kg import coverage

    for name in ("glob_to_regex", "compile_patterns", "matches_any", "parse_patterns"):
        pkg_src = inspect.getsource(getattr(coverage, name))
        hook_src = inspect.getsource(getattr(kg_pre_push, name))
        assert _body(pkg_src) == _body(hook_src), f"{name} has drifted"


def _body(src: str) -> str:
    """The function's executable logic, normalized.

    Parsed and re-emitted rather than diffed as text: the two copies legitimately
    differ in docstring wording, comments, and type annotations (the package
    version is annotated, the vendored one cannot rely on
    `from __future__ import annotations` in an arbitrary repo's Python). None of
    that is drift. Round-tripping through the AST — minus the docstring and the
    signature — leaves exactly the statements, which is the thing that must match.
    """
    import ast
    import textwrap

    fn = ast.parse(textwrap.dedent(src)).body[0]
    assert isinstance(fn, ast.FunctionDef)
    body = fn.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]  # drop the docstring
    return "\n".join(ast.unparse(stmt) for stmt in body)


def test_both_parsers_ignore_a_file_without_frontmatter() -> None:
    body = "graph_path: custom.db\n"
    assert _config._parse_frontmatter(body) == {}
    assert kg_pre_push._parse_frontmatter(body) == {}


# --- the shipped template must survive both parsers --------------------------
def test_the_shipped_template_parses_the_same_way_in_both() -> None:
    text = (ROOT / "templates" / "codebase-kg.local.md.example").read_text(encoding="utf-8")
    mine = _config._parse_frontmatter(text)
    theirs = kg_pre_push._parse_frontmatter(text)
    for key in ("codebase", "root", "graph_path", "counterpart", "language"):
        assert str(mine.get(key, "")) == str(theirs.get(key, "")), key


# --- source classification ---------------------------------------------------
@pytest.mark.parametrize("rel", [
    "app/src/main/Foo.kt",
    "app/src/main/ui/Bar.kt",
])
def test_the_pre_push_gate_counts_a_source_file(rel: str) -> None:
    assert kg_pre_push.is_source(rel, "app/src/main", None) is True


@pytest.mark.parametrize("rel", [
    "app/src/main/README.md",
    "app/src/main/build/Generated.kt",
    "app/src/main/Pods/Vendor.swift",
    "app/src/main/node_modules/pkg/index.ts",
])
def test_the_pre_push_gate_does_not_count_a_non_source_file(rel: str) -> None:
    assert kg_pre_push.is_source(rel, "app/src/main", None) is False


# --- `root: "."` -------------------------------------------------------------
# A graph authored with `.` rather than `` disabled BOTH hooks in a real repo,
# and neither reported anything: `.` is truthy, so the guards ran, and it
# prefixes no repo-relative path, so every file was discarded. `kg_validate`
# still called that graph healthy, because the package joins paths where these
# two compare them.
@pytest.mark.parametrize("raw", [".", "./", "/./", "  .  "])
def test_both_hooks_fold_a_dot_root_to_empty(raw: str) -> None:
    assert kg_pre_push.norm_root(raw) == ""
    assert _config.norm_root(raw) == ""


@pytest.mark.parametrize("raw", ["app/src/main", "app/src/main/", "\\app\\src\\main"])
def test_both_hooks_normalize_a_real_root_the_same_way(raw: str) -> None:
    assert kg_pre_push.norm_root(raw) == "app/src/main"
    assert _config.norm_root(raw) == "app/src/main"


def test_norm_root_has_not_drifted_between_the_copies() -> None:
    import inspect

    assert _body(inspect.getsource(kg_pre_push.norm_root)) == _body(
        inspect.getsource(_config.norm_root)
    )


@pytest.mark.parametrize("root", ["", "."])
def test_a_dot_root_classifies_source_exactly_like_an_empty_one(root: str) -> None:
    rel = "app/Foo.kt"
    assert kg_pre_push.is_source(rel, kg_pre_push.norm_root(root), None) is True
    assert kg_pre_push._rel_to_root(rel, root) == rel


def test_the_meta_model_refuses_to_carry_a_dot_root() -> None:
    """Normalized on construction, so no newly built graph can reintroduce it."""
    from codebase_kg.models import Meta

    assert Meta(codebase="x", root=".").root == ""
    assert Meta(codebase="x", root="app/src").root == "app/src"


# --- the content digest ------------------------------------------------------
# The builder hashes the working tree and the hooks hash the git blob. Those are
# the same bytes only when the checkout already uses LF. On Windows with
# `text=auto eol=lf` every text file differed, so `changed_since_built` fired on
# all of them and the signal meant nothing. Both sides fold CRLF now, and these
# tests hold the two copies together the way the coverage block is held.
def test_content_sha_is_identical_in_both_copies() -> None:
    payload = b"class Known {\r\n    fun rank() = 1\r\n}\r\n"
    assert kg_pre_push.content_sha(payload) == writer.content_sha(payload)


@pytest.mark.parametrize(
    "data",
    [
        b"a\r\nb\r\n",
        b"a\nb\n",
        b"",
        b"no newline at all",
        b"mixed\r\nendings\nhere\r\n",
        b"\x00\x01binary\r\nbytes",
    ],
)
def test_both_copies_agree_on_every_shape(data: bytes) -> None:
    assert kg_pre_push.content_sha(data) == writer.content_sha(data)


def test_crlf_and_lf_hash_the_same() -> None:
    """The whole point: a checkout's line endings are not a change to the code,
    and the two readers of this digest never see the same ones."""
    assert writer.content_sha(b"a\r\nb\r\n") == writer.content_sha(b"a\nb\n")


def test_a_real_content_change_still_differs() -> None:
    """Normalizing line endings must not normalize away the signal."""
    assert writer.content_sha(b"a\r\nb\r\n") != writer.content_sha(b"a\r\nc\r\n")


def test_file_sha_folds_crlf_too(tmp_path) -> None:
    crlf = tmp_path / "crlf.txt"
    lf = tmp_path / "lf.txt"
    crlf.write_bytes(b"one\r\ntwo\r\n")
    lf.write_bytes(b"one\ntwo\n")
    assert writer.file_sha(crlf) == writer.file_sha(lf)


def test_file_sha_of_an_unreadable_path_is_none(tmp_path) -> None:
    assert writer.file_sha(tmp_path / "nope.txt") is None


# --- the staleness comparison ------------------------------------------------
# `kg_stats`, `kg_validate` and both hooks all report drift. The package copy is
# `codebase_kg/staleness.py`; the hook carries the same rule because it is
# vendored into repos with no plugin install. If these disagree, the number an
# agent reads and the number a push blocks on are different numbers — which is
# precisely the confusion the one-helper rule was introduced to end.
def test_comment_free_sha_has_not_drifted_between_the_copies() -> None:
    import inspect

    from codebase_kg import writer

    assert _body(inspect.getsource(writer.comment_free_sha)) == _body(
        inspect.getsource(kg_pre_push.comment_free_sha)
    )
    assert writer._CODING_COMMENT.pattern == kg_pre_push._CODING_COMMENT.pattern
    assert writer._TYPE_COMMENT.pattern == kg_pre_push._TYPE_COMMENT.pattern


def test_classify_has_not_drifted_between_the_copies() -> None:
    import inspect

    from codebase_kg import staleness

    assert _body(inspect.getsource(staleness.classify)) == _body(
        inspect.getsource(kg_pre_push.classify)
    )


def test_the_split_carries_the_same_fields_in_the_same_order() -> None:
    from codebase_kg import staleness

    assert kg_pre_push.Staleness._fields == staleness.Staleness._fields


CLASSIFY_CASES = [
    # (baselines, current, expected stale / unbaselined / unreadable)
    ({"a.kt": "1" * 64}, {"a.kt": "2" * 64}, (["a.kt"], [], [])),
    ({"a.kt": "1" * 64}, {"a.kt": "1" * 64}, ([], [], [])),
    ({}, {"a.kt": "2" * 64}, ([], ["a.kt"], [])),
    ({"a.kt": "1" * 64}, {}, ([], [], ["a.kt"])),
    ({}, {}, ([], [], ["a.kt"])),
]


@pytest.mark.parametrize("baselines, current, expected", CLASSIFY_CASES)
def test_both_copies_split_the_same_way(
    baselines: dict[str, str], current: dict[str, str], expected: tuple[list[str], ...]
) -> None:
    from codebase_kg import staleness

    assert staleness.classify(["a.kt"], baselines, current) == expected
    assert kg_pre_push.classify(["a.kt"], baselines, current) == expected


@pytest.mark.parametrize("name", ["_framed_sha", "fingerprint", "link_state"])
def test_requirement_helpers_are_textually_identical(name: str) -> None:
    import inspect

    assert _body(inspect.getsource(getattr(staleness, name))) == _body(
        inspect.getsource(getattr(kg_pre_push, name))
    ), f"{name} has drifted"


SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64

FINGERPRINT_CASES = {
    "no-digests": ("The total is exact.", "The total test passes.", {}),
    "empty-acceptance": ("The total is exact.", "", {"add.py": SHA_A}),
    "unicode": (
        "Le total reste égal à la somme — 合計 \U0001f600",
        "Prüfung läuft",
        {"módulo/ñ.py": SHA_A, "z.py": SHA_B, "日本.py": SHA_C},
    ),
    "unsorted": (
        "The total is exact.",
        "The total test passes.",
        {"z.py": SHA_A, "a.py": SHA_B, "m/b.py": SHA_C, "B.py": SHA_A},
    ),
    "framing-lookalikes": ("11:requirement", "3:abc\n0:", {"1:a": SHA_A}),
}


@pytest.mark.parametrize(
    "requirement, acceptance, digests",
    list(FINGERPRINT_CASES.values()),
    ids=list(FINGERPRINT_CASES),
)
def test_both_copies_compute_the_same_fingerprint(
    requirement: str, acceptance: str, digests: dict[str, str]
) -> None:
    expected = staleness.fingerprint(requirement, acceptance, digests)
    reordered = dict(reversed(list(digests.items())))

    assert kg_pre_push.fingerprint(requirement, acceptance, digests) == expected
    assert kg_pre_push.fingerprint(requirement, acceptance, reordered) == expected


@pytest.mark.parametrize(
    "tree, blob",
    [
        (b"one\r\ntwo\r\n", b"one\ntwo\n"),
        (b"one\ntwo\n", b"one\r\ntwo\r\n"),
    ],
    ids=["crlf-tree", "lf-tree"],
)
def test_line_endings_do_not_split_the_fingerprints(
    tmp_path: Path, tree: bytes, blob: bytes
) -> None:
    (tmp_path / "a.py").write_bytes(tree)
    package = staleness.digest_tree(["a.py"], tmp_path)
    hook = {"a.py": kg_pre_push.content_sha(blob)}

    assert kg_pre_push.fingerprint("Rule.", "Proof.", hook) == staleness.fingerprint(
        "Rule.", "Proof.", package
    )


@pytest.mark.parametrize(
    "stored, current, expected",
    [
        (None, None, "unconfirmed"),
        (None, SHA_A, "unconfirmed"),
        (SHA_A, None, "unverifiable"),
        (SHA_A, SHA_A, "confirmed"),
        (SHA_A, SHA_B, "suspect"),
    ],
)
def test_both_copies_give_the_same_link_state(
    stored: str | None, current: str | None, expected: str
) -> None:
    assert staleness.link_state(stored, current) == expected
    assert kg_pre_push.link_state(stored, current) == expected


SOURCES = {
    "a.py": b"def one():\r\n    return 1\r\n",
    "pkg/b.py": b"two = 2\n",
    "módulo.py": b"three = 3\n",
    "c.py": b"four = 4\n",
}
UNICODE_RULE = "La somme reste égale — 合計."
ABSENT_PEER = "../../absent/knowledge/code_graph.db"
NODE_ANCHORS = {
    "anchored": [
        Anchor("pkg/b.py"),
        Anchor("a.py", "one"),
        Anchor("a.py", "two"),
        Anchor("módulo.py"),
    ],
    "bare": [],
    "gone": [Anchor("c.py"), Anchor("missing.py")],
    "ghost": [],
}


def _confirmed_now(base: Path, node_id: str) -> str:
    """The current fingerprint of a link from the `UNICODE_RULE` requirement to `node_id`."""
    paths = {anchor.path for anchor in NODE_ANCHORS[node_id]}
    digests = staleness.anchored_digests(base, paths)
    assert digests is not None
    return staleness.fingerprint(UNICODE_RULE, "", digests)


def _link(
    node_id: str | None = None,
    fingerprint: str | None = None,
    kind: str = "implemented-by",
    target: str | None = None,
) -> RequirementLink:
    return RequirementLink(
        kind=kind,
        node_id=node_id,
        target=target,
        fingerprint=fingerprint,
        cleared_reason="read the code" if fingerprint else "",
    )


def _requirement(
    req_id: str,
    links: list[RequirementLink],
    text: str = "The total is exact.",
    acceptance: str = "A test passes.",
) -> Requirement:
    return Requirement(
        id=req_id,
        title=f"Rule {req_id}",
        requirement=text,
        acceptance=acceptance,
        origin="stated",
        links=links,
    )


def _requirements(base: Path) -> list[Requirement]:
    confirmed = [
        _link("anchored", _confirmed_now(base, "anchored")),
        _link("bare", _confirmed_now(base, "bare")),
        _link("gone", SHA_A),
        _link("ghost", SHA_A),
        _link(target=f"{ABSENT_PEER}#thing", fingerprint=SHA_A),
    ]
    return [
        _requirement("R-1", confirmed, text=UNICODE_RULE, acceptance=""),
        _requirement(
            "R-2",
            [_link("anchored", SHA_B), _link("bare", SHA_B), _link("gone"), _link("ghost")],
        ),
        _requirement(
            "R-3",
            [_link("anchored"), _link("anchored", SHA_C, "tested-by"), _link("bare")],
        ),
        _requirement("R-4", []),
        _requirement("R-5", [_link(target=f"{ABSENT_PEER}#x", kind="tested-by")]),
    ]


def _requirement_graph(base: Path) -> Path:
    """A v5 graph whose links reach every local link state, with its sources under `base`."""
    for rel, data in SOURCES.items():
        source = base / rel
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)

    nodes = [
        Node(id=i, kind="module", description=f"Computes {i} values.", anchors=a)
        for i, a in NODE_ANCHORS.items()
    ]
    db = base / "knowledge" / "code_graph.db"
    writer.build(
        db,
        Meta(codebase="here", generated="2026-01-01"),
        nodes,
        requirements=_requirements(base),
    )

    # `writer.build` refuses a link to a missing node, so the node is removed afterwards.
    _execute(db, f"DELETE FROM {schema.NODE_TABLE} WHERE id = 'ghost'")
    return db


def _execute(db: Path, statement: str) -> None:
    conn = sqlite3.connect(db)
    try:
        with conn:
            assert conn.execute(statement).rowcount > 0
    finally:
        conn.close()


EXPECTED_STATES = Counter(
    [
        ("R-1", "anchored", "confirmed"),
        ("R-1", "bare", "confirmed"),
        ("R-1", "gone", "unverifiable"),
        ("R-1", "ghost", "unverifiable"),
        ("R-2", "anchored", "suspect"),
        ("R-2", "bare", "suspect"),
        ("R-2", "gone", "unconfirmed"),
        ("R-2", "ghost", "unverifiable"),
        ("R-3", "anchored", "unconfirmed"),
        ("R-3", "anchored", "suspect"),
        ("R-3", "bare", "unconfirmed"),
    ]
)


def _hook_view(
    db: Path, base: Path
) -> tuple[list[kg_pre_push.RequirementLink], dict[str, str]]:
    links = kg_pre_push.read_requirement_links(db)
    digests = {
        path: kg_pre_push.content_sha((base / path).read_bytes())
        for path in kg_pre_push.link_paths(links)
        if (base / path).is_file()
    }
    return links, digests


def _hook_states(db: Path, base: Path) -> Counter[tuple[str, str, str]]:
    links, digests = _hook_view(db, base)
    return Counter(
        (link.requirement_id, link.node_id, state)
        for link, state in kg_pre_push.link_states(links, digests)
    )


def _package_states(db: Path, base: Path) -> Counter[tuple[str, str | None, str]]:
    report = staleness.local_link_states(upgrade.read_graph(db), base)
    return Counter(
        (req_id, link.node_id, state)
        for req_id, rows in report.items()
        for link, state in rows
    )


def _assert_suspect_counts_agree(db: Path, base: Path, expected: int) -> None:
    graph = CodeGraph(db)
    try:
        stats = requirement_tools.requirement_stats(graph, source_base=base)
    finally:
        graph.close()
    package = sum(n for (_, _, state), n in _package_states(db, base).items() if state == "suspect")

    assert kg_pre_push.suspect_count(*_hook_view(db, base)) == expected
    assert package == expected
    assert stats["by_link_state"]["suspect"] == expected


def test_both_copies_give_the_same_state_for_every_link_in_a_graph(tmp_path: Path) -> None:
    db = _requirement_graph(tmp_path)

    assert _package_states(db, tmp_path) == EXPECTED_STATES
    assert _hook_states(db, tmp_path) == EXPECTED_STATES


def test_both_copies_normalize_a_hand_written_anchor_path(tmp_path: Path) -> None:
    db = _requirement_graph(tmp_path)
    _execute(db, "UPDATE anchor SET path = './pkg//b.py' WHERE path = 'pkg/b.py'")

    assert _package_states(db, tmp_path) == EXPECTED_STATES
    assert _hook_states(db, tmp_path) == EXPECTED_STATES


def _commit_everything(repo: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "all")


@pytest.mark.parametrize("spelling", ["./pkg//b.py", "pkg/./b.py", "pkg//b.py"])
def test_the_pre_push_digests_are_keyed_by_the_paths_the_package_fingerprints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    db = _requirement_graph(tmp_path)
    _execute(db, f"UPDATE anchor SET path = '{spelling}' WHERE path = 'pkg/b.py'")
    _commit_everything(tmp_path)
    monkeypatch.setattr(kg_pre_push, "GIT_CWD", str(tmp_path))

    graph = kg_pre_push.read_graph(db)
    assert graph is not None
    digests = kg_pre_push.repo_digests(graph, "", ["HEAD"])
    links = kg_pre_push.read_requirement_links(db)
    package = CodeGraph(db)
    try:
        assert graph.anchored == set(package.anchor_paths())
    finally:
        package.close()

    assert "pkg/b.py" in digests
    readable = {path for path in kg_pre_push.link_paths(links) if (tmp_path / path).is_file()}
    assert readable <= digests.keys()
    hook = Counter(
        (link.requirement_id, link.node_id, state)
        for link, state in kg_pre_push.link_states(links, digests)
    )
    assert hook == EXPECTED_STATES == _package_states(db, tmp_path)


def test_the_package_reads_a_hand_written_anchor_path_normalized(tmp_path: Path) -> None:
    db = _requirement_graph(tmp_path)
    _execute(db, "UPDATE anchor SET path = './pkg//b.py' WHERE path = 'pkg/b.py'")
    _execute(db, f"INSERT INTO source (path, sha) VALUES ('./pkg//b.py', '{SHA_A}')")
    graph = CodeGraph(db)
    try:
        paths = graph.anchor_paths()
        assert "pkg/b.py" in paths
        assert "./pkg//b.py" not in paths
        assert graph.sources() == {"pkg/b.py": SHA_A}
        assert graph.node_ids_for_paths(["pkg/b.py"]) == ["anchored"]
        assert graph.node_ids_for_paths(["pkg//./b.py"]) == ["anchored"]
        assert graph.node_ids_for_paths(["other.py"]) == []
        assert graph.node_ids_for_paths([]) == []
    finally:
        graph.close()


def test_the_hook_suspect_count_is_the_package_suspect_count(tmp_path: Path) -> None:
    db = _requirement_graph(tmp_path)

    _assert_suspect_counts_agree(db, tmp_path, 3)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({"a.py": b"def one():\n    return 1\n"}, 3),
        ({"a.py": b"def one():\n    return 100\n"}, 4),
        ({"módulo.py": None}, 1),
    ],
    ids=["line-endings-only", "edited", "deleted"],
)
def test_both_copies_follow_a_source_change_alike(
    tmp_path: Path, change: dict[str, bytes | None], expected: int
) -> None:
    db = _requirement_graph(tmp_path)
    for rel, data in change.items():
        if data is None:
            (tmp_path / rel).unlink()
        else:
            (tmp_path / rel).write_bytes(data)

    assert _hook_states(db, tmp_path) == _package_states(db, tmp_path)
    _assert_suspect_counts_agree(db, tmp_path, expected)


# --- the hooks' copy of the coverage helpers ----------------------------------
def test_hook_config_copies_of_the_coverage_helpers_have_not_drifted() -> None:
    import inspect

    from codebase_kg import coverage

    for name in (
        "glob_to_regex", "compile_patterns", "matches_any", "parse_patterns",
        "dir_may_hold", "_may_match",
    ):
        pkg_src = inspect.getsource(getattr(coverage, name))
        hook_src = inspect.getsource(getattr(_config, name))
        assert _body(pkg_src) == _body(hook_src), f"{name} has drifted"
    assert _config._WILDCARDS.pattern == coverage._WILDCARDS.pattern


@pytest.mark.parametrize("pattern, rel_dir", [
    ("app/src/**/*.kt", "app/src/main/build"),
    ("**/*.py", "node_modules"),
    (".githooks/*", ".githooks"),
])
def test_both_dir_matchers_agree(pattern: str, rel_dir: str) -> None:
    from codebase_kg import coverage

    ignored = _config._IGNORE_LOWER
    assert coverage.dir_may_hold(rel_dir, [pattern], ignored) == _config.dir_may_hold(
        rel_dir, [pattern], ignored
    )


@pytest.mark.parametrize("rel, expected", [
    ("app/src/main/build/Config.kt", True),
    ("app/build/Skip.kt", False),
    (".githooks/pre-push", True),
    ("docs/a.md", False),
])
def test_the_pre_push_gate_lets_covers_decide(rel: str, expected: bool) -> None:
    covers = kg_pre_push.compile_patterns(["app/src/**/*.kt", ".githooks/*"])
    assert kg_pre_push.is_source(rel, "", None, covers, None) is expected


def test_every_hook_setting_is_documented_in_the_template_and_the_schema() -> None:
    """`exclude_ext` was read by the hooks but named in neither place."""
    template = (ROOT / "templates" / "codebase-kg.local.md.example").read_text(encoding="utf-8")
    schema = (ROOT / "SCHEMA.md").read_text(encoding="utf-8")
    for key in _config.DEFAULTS:
        assert key in template, f"{key} is missing from the local.md template"
        assert key in schema, f"{key} is missing from SCHEMA.md"
