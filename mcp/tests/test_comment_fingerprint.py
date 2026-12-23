"""A comment is not a behaviour: comment-only edits do not read as drift."""

from __future__ import annotations

import importlib.util
import types
from pathlib import Path

import pytest
from codebase_kg import staleness
from codebase_kg.models import Anchor, Node
from codebase_kg.writer import (
    BuildReport,
    comment_free_sha,
    content_sha,
    file_fingerprint,
    stamp_hashes,
)

SOURCE = b'''#!/usr/bin/env python3
# coding: utf-8
"""Module docstring that stays."""

# a comment-only line
def add(a, b):  # trailing comment
    """Adds two numbers. Tools read this text."""
    return a + b  # another
'''


def _comment_free(src: bytes) -> str:
    return comment_free_sha("pkg/mod.py", src)


def test_deleting_comments_keeps_the_digest() -> None:
    bare = b'''#!/usr/bin/env python3
# coding: utf-8
"""Module docstring that stays."""

def add(a, b):
    """Adds two numbers. Tools read this text."""
    return a + b
'''
    assert _comment_free(SOURCE) == _comment_free(bare)


def test_a_docstring_change_is_a_change() -> None:
    edited = SOURCE.replace(b"Tools read this text.", b"Tools read different text.")
    assert _comment_free(SOURCE) != _comment_free(edited)


def test_a_code_change_is_a_change() -> None:
    edited = SOURCE.replace(b"return a + b", b"return a - b")
    assert _comment_free(SOURCE) != _comment_free(edited)


@pytest.mark.parametrize(
    "kept",
    [b"#!/usr/bin/env python3\n", b"# -*- coding: latin-1 -*-\n", b"x = 1  # type: int\n"],
)
def test_a_shebang_coding_or_type_comment_stays(kept: bytes) -> None:
    body = b"x = 1\n"
    assert _comment_free(kept + body) != _comment_free(body)


def test_a_non_python_file_takes_the_raw_digest() -> None:
    data = b"# a comment\nkey: value\n"
    assert comment_free_sha("config.yaml", data) == content_sha(data)


def test_an_untokenizable_python_file_takes_the_raw_digest() -> None:
    data = b'def broken(:\n    """unterminated\n'
    assert comment_free_sha("bad.py", data) == content_sha(data)


def test_crlf_and_lf_give_the_same_comment_free_digest() -> None:
    assert _comment_free(SOURCE) == _comment_free(SOURCE.replace(b"\n", b"\r\n"))


def test_a_comment_only_edit_is_fresh_and_a_stale_file_stays_stale() -> None:
    before = SOURCE
    after = SOURCE.replace(b"# a comment-only line\n", b"")
    base_fp = comment_free_sha("m.py", before)
    baselines = {"m.py": base_fp}
    fresh = staleness.classify(["m.py"], baselines, {"m.py": content_sha(after)}, {"m.py": comment_free_sha("m.py", after)})
    assert fresh.stale == []

    drifted = SOURCE.replace(b"return a + b", b"return a * b")
    drifted_after = drifted.replace(b"# a comment-only line\n", b"")
    stale_before = staleness.classify(
        ["m.py"], {"m.py": base_fp}, {"m.py": content_sha(drifted)}, {"m.py": comment_free_sha("m.py", drifted)}
    )
    stale_after = staleness.classify(
        ["m.py"], {"m.py": base_fp}, {"m.py": content_sha(drifted_after)}, {"m.py": comment_free_sha("m.py", drifted_after)}
    )
    assert stale_before.stale == ["m.py"]
    assert stale_after.stale == ["m.py"]


def test_a_recorded_raw_digest_still_matches_without_fingerprints() -> None:
    raw = content_sha(SOURCE)
    assert staleness.classify(["m.py"], {"m.py": raw}, {"m.py": raw}).stale == []


def test_a_recorded_raw_digest_matches_through_the_raw_current_digest() -> None:
    raw = content_sha(SOURCE)
    after = SOURCE.replace(b"# a comment-only line\n", b"")
    # A baseline recorded before comments were ignored: the raw digest is still the match.
    result = staleness.classify(
        ["m.py"], {"m.py": raw}, {"m.py": content_sha(after)}, {"m.py": comment_free_sha("m.py", after)}
    )
    assert result.stale == ["m.py"]


def test_build_upgrades_a_raw_baseline_the_file_still_matches(tmp_path: Path) -> None:
    src = tmp_path / "pkg" / "mod.py"
    src.parent.mkdir()
    src.write_bytes(SOURCE)
    node = Node(id="add", anchors=[Anchor(path="pkg/mod.py", symbol="add")])
    raw = content_sha(SOURCE)
    report = BuildReport()

    stamped = stamp_hashes([node], tmp_path, report, {"pkg/mod.py": raw})
    assert stamped["pkg/mod.py"] == comment_free_sha("pkg/mod.py", SOURCE)


def test_build_keeps_a_raw_baseline_the_file_does_not_match(tmp_path: Path) -> None:
    src = tmp_path / "pkg" / "mod.py"
    src.parent.mkdir()
    src.write_bytes(SOURCE)
    node = Node(id="add", anchors=[Anchor(path="pkg/mod.py", symbol="add")])
    recorded = "f" * 64
    stamped = stamp_hashes([node], tmp_path, BuildReport(), {"pkg/mod.py": recorded})
    assert stamped["pkg/mod.py"] == recorded


def test_file_fingerprint_reads_both_digests(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_bytes(SOURCE)
    assert file_fingerprint(path, "mod.py") == (content_sha(SOURCE), comment_free_sha("mod.py", SOURCE))
    assert file_fingerprint(tmp_path / "missing.py", "missing.py") is None


def _hook() -> types.ModuleType:
    path = Path(__file__).resolve().parents[2] / "git-hooks" / "kg_pre_push.py"
    spec = importlib.util.spec_from_file_location("kg_pre_push_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "data",
    [SOURCE, SOURCE.replace(b"\n", b"\r\n"), b"x = 1\n", b"def f(:\n", b"no newline"],
)
def test_the_hook_copy_agrees_with_the_package(data: bytes) -> None:
    hook = _hook()
    assert hook.comment_free_sha("pkg/mod.py", data) == comment_free_sha("pkg/mod.py", data)
    assert hook.comment_free_sha("cfg.yaml", data) == comment_free_sha("cfg.yaml", data)


def test_the_hook_drift_check_ignores_a_comment_only_edit() -> None:
    hook = _hook()
    after = SOURCE.replace(b"# a comment-only line\n", b"")
    base = comment_free_sha("pkg/mod.py", SOURCE)
    findings = hook.analyze(
        [("M", "pkg/mod.py")],
        "",
        None,
        {"pkg/mod.py"},
        None,
        None,
        {"pkg/mod.py": base},
        {"pkg/mod.py": content_sha(after)},
        {"pkg/mod.py": hook.comment_free_sha("pkg/mod.py", after)},
    )
    assert findings.drifted == []
