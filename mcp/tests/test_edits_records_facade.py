"""Tests that the `edits` facade re-exports the record write functions."""

from __future__ import annotations

import pytest
from codebase_kg import edit_known_issues, edit_requirements, edits

RECORD_WRITES = [
    (edit_requirements, "confirm_requirement"),
    (edit_requirements, "delete_requirement"),
    (edit_requirements, "upsert_requirement"),
    (edit_known_issues, "confirm_known_issue"),
    (edit_known_issues, "delete_known_issue"),
    (edit_known_issues, "upsert_known_issue"),
]


@pytest.mark.parametrize(
    ("module", "name"), RECORD_WRITES, ids=[name for _, name in RECORD_WRITES]
)
def test_the_facade_exports_the_implementation_function(module, name):
    assert getattr(edits, name) is getattr(module, name)
    assert name in edits.__all__


def test_all_is_sorted_without_duplicates():
    assert edits.__all__ == sorted(set(edits.__all__))


def test_every_exported_name_resolves():
    assert [name for name in edits.__all__ if not hasattr(edits, name)] == []
