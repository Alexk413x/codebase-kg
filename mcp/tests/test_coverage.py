"""The stored `covers` and `exempt` lists read back as they were written."""

from __future__ import annotations

import pytest
from codebase_kg.coverage import format_patterns, parse_patterns


@pytest.mark.parametrize(
    "patterns",
    [
        ["src/**/*.{kt,java}"],
        ["#notes/*.md"],
        ["app/src/**/*.kt", "gradle/libs.versions.toml"],
    ],
)
def test_a_stored_pattern_reads_back_unchanged(patterns: list[str]) -> None:
    assert parse_patterns(format_patterns(patterns)) == sorted(patterns)
