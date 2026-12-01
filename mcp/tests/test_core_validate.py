"""`core.validate` on JSON "number" arguments, compared with pydantic's lax float."""

from __future__ import annotations

import itertools
import json
from typing import Annotated, Any, Optional

import pytest
from codebase_kg import core
from pydantic import Field, TypeAdapter, ValidationError

TOOL = "number_probe"
NUMBER: dict[str, Any] = {"type": "number"}
OPTIONAL: dict[str, Any] = {"anyOf": [NUMBER, {"type": "null"}], "default": None}
BOUNDED: dict[str, Any] = {"type": "number", "minimum": 0, "maximum": 1}

UNICODE_SPACES = [
    "\t", "\n", "\v", "\f", "\r", " ", "\x85", "\xa0",
    *map(chr, (0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000)),
]
NOT_SPACES = ["\x00", "\x1c", "\x1d", "\x1e", "\x1f", *map(chr, (0x180E, 0x200B, 0x2060, 0xFEFF))]
# Arabic-Indic and fullwidth digits, dotless and dotted i, and the "fi" ligature.
LOOKALIKE_TEXT = [
    chr(0x661), chr(0xFF11), "1" + chr(0x662), chr(0x131) + "nf", chr(0x130) + "NF", "in" + chr(0xFB01) + "nity",
]

NUMBERS: list[Any] = [
    0, 1, -2, 3, 10**20 + 1, 2**63, -(2**64), 2**1023, 2**1024 - 2**971, 2**1024 - 2**970, 2**1024, 10**400,
    -(10**400), 0.0, -0.0, 0.4, 1.5, -0.1, 1e308, float("inf"), float("-inf"), float("nan"), True, False,
]
NUMERIC_TEXT = [
    "0", "1", "-1", "+1", "00012", "-0", "-0.0", "0.5", "1.", ".5", "-.5e-3", "+.5", "1e3", "1E+3", "1.e3", ".5E-1",
    "1e400", "-1e400", "1e-400", "9" * 400, "0." + "1" * 400, " 0.5 ", "  -2\t\n",
    "inf", "-inf", "+inf", "Inf", "INF", "infinity", "+Infinity", "-INFINITY", "nan", "NaN", "-nan", "+NAN", " nan ",
]
UNDERSCORE_TEXT = [
    "1_0", "1_000.5", "1.0_1", "1e1_0", "1_.5", "1._5", "+_1", "-_1", "1_e5", "1e_5", "i_nf", "in_f", "n_an", " 1_0 ",
    "_", "_1", "1_", "1__0", "_+1", "+__1", " _1", "1_ ", "_inf", "nan_", "1_0 ", " 1_0", "\n1_.5", "1_.5\t",
    "\xa01_0", " _ 1", "1 _0", "1_ 0",
]
OTHER_TEXT = [
    "", "  ", "two", "true", "False", "null", "None", ".", "+", "-", "e1", "1e", "1e+", "1.5.5", "++1", "+-1", "- 1",
    "1 0", "1,5", "0x10", "0b1", "0o7", "1d5", "1f", "1.0f", "infin", "infinityy", "nanx", "nan(1)", "[1]",
    *LOOKALIKE_TEXT,
]
OTHER: list[Any] = [None, [], [1], ["1"], {}, {"a": 1}]
VALUES = [*NUMBERS, *NUMERIC_TEXT, *UNDERSCORE_TEXT, *OTHER_TEXT, *OTHER]


def _label(value: Any) -> str:
    return ascii(value)[:40]


def _pydantic(kind: Any, value: Any) -> tuple[str, ...]:
    try:
        result = TypeAdapter(kind).validate_python(value)
    except ValidationError:
        return ("refused",)
    return ("accepted", type(result).__name__, repr(result))


def _core(monkeypatch: pytest.MonkeyPatch, prop: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    schema = {"type": "object", "properties": {"x": prop}, "additionalProperties": False}
    monkeypatch.setitem(core.TOOLS, TOOL, {"inputSchema": schema})
    return core.validate(TOOL, args)


def _outcome(monkeypatch: pytest.MonkeyPatch, prop: dict[str, Any], value: Any) -> tuple[str, ...]:
    try:
        result = _core(monkeypatch, prop, {"x": value})["x"]
    except ValueError as exc:
        assert str(exc).startswith("x: input should be ")
        return ("refused",)
    return ("accepted", type(result).__name__, repr(result))


@pytest.mark.parametrize("value", VALUES, ids=_label)
def test_a_number_is_checked_as_pydantic_checks_a_float(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    assert _outcome(monkeypatch, NUMBER, value) == _pydantic(float, value)


@pytest.mark.parametrize("char", [*UNICODE_SPACES, *NOT_SPACES], ids=ascii)
@pytest.mark.parametrize("template", ["{}1.5", "1.5{}", "{}1.5{}", "1{}5"])
def test_a_number_string_is_trimmed_as_pydantic_trims_it(
    monkeypatch: pytest.MonkeyPatch, char: str, template: str,
) -> None:
    value = template.format(char, char)
    assert _outcome(monkeypatch, NUMBER, value) == _pydantic(float, value)


def test_every_short_number_string_matches_pydantic(monkeypatch: pytest.MonkeyPatch) -> None:
    alphabet = ["1", "_", ".", "e", "+", "-", "i", "n", "f", "a", " ", "\xa0", "\x1c"]
    schema = {"type": "object", "properties": {"x": NUMBER}}
    monkeypatch.setitem(core.TOOLS, TOOL, {"inputSchema": schema})
    adapter = TypeAdapter(float)
    mismatches = []
    for length in range(5):
        for chars in itertools.product(alphabet, repeat=length):
            value = "".join(chars)
            try:
                expected = repr(adapter.validate_python(value))
            except ValidationError:
                expected = "refused"
            try:
                actual = repr(core.validate(TOOL, {"x": value})["x"])
            except ValueError:
                actual = "refused"
            if actual != expected:
                mismatches.append((value, actual, expected))
    assert mismatches == []


@pytest.mark.parametrize("text", ["0.5", '"0.5"', '" 1_0 "', "true", "2", "1e400", "NaN", "-Infinity", "null", '"x"'])
def test_a_value_decoded_from_json_matches_pydantic(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    value = json.loads(text)
    assert _outcome(monkeypatch, NUMBER, value) == _pydantic(float, value)


@pytest.mark.parametrize("value", VALUES, ids=_label)
def test_an_optional_number_matches_pydantic(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    assert _outcome(monkeypatch, OPTIONAL, value) == _pydantic(Optional[float], value)


@pytest.mark.parametrize(
    "value",
    [0, 1, 0.4, -0.0, "0.5", " 1 ", True, False, 1.5, -0.1, "2", "-1", "nan", float("nan"), "inf", "-inf", "x", None],
    ids=_label,
)
def test_bounds_apply_to_the_coerced_number_as_in_pydantic(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    assert _outcome(monkeypatch, BOUNDED, value) == _pydantic(Annotated[float, Field(ge=0, le=1)], value)


@pytest.mark.parametrize("value", ["two", "1_", None, [0.4], {"a": 1}, 10**400], ids=_label)
def test_a_refused_number_names_the_argument_and_the_input(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    with pytest.raises(ValueError) as caught:
        _core(monkeypatch, NUMBER, {"x": value})
    assert str(caught.value) == f"x: input should be a valid number, got {value!r}"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("-0.5", "x: input should be greater than or equal to 0"),
        ("1.5", "x: input should be less than or equal to 1"),
        ("nan", "x: input should be greater than or equal to 0"),
    ],
)
def test_an_out_of_bounds_number_names_the_bound(
    monkeypatch: pytest.MonkeyPatch, value: str, message: str,
) -> None:
    with pytest.raises(ValueError) as caught:
        _core(monkeypatch, BOUNDED, {"x": value})
    assert str(caught.value) == message


def test_a_nan_is_refused_by_an_upper_bound_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    prop = {"type": "number", "maximum": 1}
    assert _outcome(monkeypatch, prop, "nan") == _pydantic(Annotated[float, Field(le=1)], "nan") == ("refused",)


def test_a_number_inside_a_list_is_coerced_and_named_by_its_index(monkeypatch: pytest.MonkeyPatch) -> None:
    prop = {"type": "array", "items": NUMBER}
    assert repr(_core(monkeypatch, prop, {"x": [1, "2.5", True]})["x"]) == "[1.0, 2.5, 1.0]"
    with pytest.raises(ValueError, match=r"^x\.1: input should be a valid number, got 'two'$"):
        _core(monkeypatch, prop, {"x": [1, "two"]})


def test_a_missing_number_takes_its_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _core(monkeypatch, {"type": "number", "default": 0.4}, {}) == {"x": 0.4}
