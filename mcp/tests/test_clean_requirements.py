"""The description contract applied to requirement and known-issue text."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

import pytest
from codebase_kg import clean
from codebase_kg.models import (
    KnownIssue,
    Requirement,
    RequirementFormatError,
    RequirementLink,
)
from codebase_kg.schema import MAX_DESCRIPTION

KNOWN = ("ACME-66",)
SCANNED = ("title", "requirement", "acceptance", "why", "gap")
SHA = "0123456789abcdef" * 4


Row = TypeVar("Row", Requirement, RequirementLink, KnownIssue)


def _forced(row: Row, **changes: object) -> Row:
    # The dataclasses refuse these values on construction, so set them afterwards.
    for name, value in changes.items():
        object.__setattr__(row, name, value)
    return row


def _requirement(**changes: Any) -> Requirement:
    fields: dict[str, Any] = {
        "id": "RULE-1",
        "title": "Recovery keeps the app data",
        "requirement": "A replay that has lost its place returns by Back.",
        "origin": "stated",
    }
    return Requirement(**{**fields, **changes})


def _link(**changes: Any) -> RequirementLink:
    fields: dict[str, Any] = {"kind": "implemented-by", "node_id": "replay_recover"}
    return RequirementLink(**{**fields, **changes})


def _issue(**changes: Any) -> KnownIssue:
    fields: dict[str, Any] = {
        "id": "slow_open",
        "node_id": "store",
        "symptom": "Opening the store blocks.",
    }
    return KnownIssue(**{**fields, **changes})


def _only(reasons: list[str], *fragments: str) -> None:
    assert len(reasons) == 1, reasons
    for fragment in fragments:
        assert fragment in reasons[0]


# --- problems ----------------------------------------------------------------
def test_problems_accepts_a_known_id() -> None:
    assert clean.problems("Follows ACME-66.", known_ids=KNOWN) == []


def test_problems_refuses_a_known_id_when_known_ids_is_empty() -> None:
    assert clean.problems("Follows ACME-66.") == [
        "ticket refs (belongs in git/tracker): ACME-66"
    ]


def test_problems_reports_only_the_unknown_ticket() -> None:
    reasons = clean.problems("Follows ACME-66 and ACME-431.", known_ids=KNOWN)
    assert reasons == ["ticket refs (belongs in git/tracker): ACME-431"]


@pytest.mark.parametrize(
    "known, text",
    [
        ("ACME-6", "Follows ACME-66."),
        ("ACME-666", "Follows ACME-66."),
        ("CME-66", "Follows ACME-66."),
        ("acme-66", "Follows ACME-66."),
        ("ACME-305", "Follows ACME-305/306."),
        ("APP-ACME-7", "Follows APP-ACME-7/8."),
        ("ACME-7.2", "Follows ACME-7.3."),
        ("APP-ACME-7", "Follows WEB-ACME-7."),
    ],
)
def test_problems_exempts_by_equality_only(known: str, text: str) -> None:
    _only(clean.problems(text, known_ids=[known]), "ticket refs")


def test_problems_refuses_a_range_even_when_known_ids_holds_its_text() -> None:
    assert clean.problems("Follows ACME-305/306.", known_ids=["ACME-305/306"]) == [
        "ticket refs (belongs in git/tracker): ACME-305/306"
    ]


@pytest.mark.parametrize("token", ["REQ-1.2", "APP-REQ-1"])
def test_problems_refuses_an_unknown_id_that_contains_a_known_one(token: str) -> None:
    assert clean.problems(f"Follows {token}.", known_ids=["REQ-1"]) == [
        "ticket refs (belongs in git/tracker): REQ-1"
    ]


@pytest.mark.parametrize("text", ["REQ-1", "see REQ-1.", "(REQ-1)"])
def test_problems_exempts_a_whole_token_equal_to_a_known_id(text: str) -> None:
    assert clean.problems(text, known_ids=["REQ-1"]) == []


@pytest.mark.parametrize("token", [".REQ-1", "-REQ-1", "...REQ-1", ".REQ-1.", "--REQ-1-"])
def test_problems_exempts_a_known_id_with_leading_punctuation(token: str) -> None:
    assert clean.problems(f"Follows {token}", known_ids=["REQ-1"]) == []


@pytest.mark.parametrize("token", [".REQ-2", "REQ-1/2", "x.REQ-1"])
def test_problems_refuses_leading_punctuation_on_an_unknown_id(token: str) -> None:
    _only(clean.problems(f"Follows {token}", known_ids=["REQ-1"]), "ticket refs")


def test_problems_reports_a_match_that_also_occurs_as_a_known_token() -> None:
    _only(clean.problems("REQ-1 extends REQ-1.2.", known_ids=["REQ-1"]), "REQ-1")


@pytest.mark.parametrize("known", ["ACME-7.2", "ACME-7-b", "APP-ACME-7", "app.ACME-7"])
@pytest.mark.parametrize("template", ["Follows {}.", "Follows {} here.", "({}), then more."])
def test_problems_exempts_a_compound_known_id(known: str, template: str) -> None:
    assert clean.problems(template.format(known), known_ids=[known]) == []


@pytest.mark.parametrize(
    "text, expect",
    [
        ("Holds since 2026-07-12.", "dates"),
        ("The player no longer pauses.", "change narrative"),
    ],
)
def test_problems_refuses_dates_and_history_despite_known_ids(text: str, expect: str) -> None:
    _only(clean.problems(text, known_ids=[*KNOWN, "2026-07-12", "no longer"]), expect)


def test_problems_keeps_the_length_cap_with_known_ids() -> None:
    _only(clean.problems("x" * (MAX_DESCRIPTION + 1), known_ids=KNOWN), "too long")


# --- requirement_problems: text rules ----------------------------------------
def test_clean_requirement_has_no_problems() -> None:
    req = _requirement(
        acceptance="The replay test passes.",
        why="User data is lost otherwise.",
        status="partial",
        gap="Tablets are not covered.",
        section="Recovery",
        links=[
            _link(),
            _link(
                kind="tested-by",
                node_id=None,
                target="../../other/knowledge/code_graph.db#tests",
                fingerprint=SHA,
                cleared_reason="Replay test run passes.",
            ),
        ],
    )
    assert clean.requirement_problems(req) == []


@pytest.mark.parametrize("column", SCANNED)
def test_known_id_passes_in_every_scanned_column(column: str) -> None:
    req = _requirement(**{column: "Extends ACME-66."})
    assert clean.requirement_problems(req, KNOWN) == []


@pytest.mark.parametrize("column", SCANNED)
def test_unknown_ticket_is_refused_in_every_scanned_column(column: str) -> None:
    req = _requirement(**{column: "Extends ACME-66."})
    _only(clean.requirement_problems(req), f"{column}: ticket refs", "ACME-66")


@pytest.mark.parametrize("column", SCANNED)
def test_second_unknown_ticket_is_refused_beside_a_known_one(column: str) -> None:
    req = _requirement(**{column: "Extends ACME-66 and ACME-431."})
    reasons = clean.requirement_problems(req, KNOWN)
    assert reasons == [f"{column}: ticket refs (belongs in git/tracker): ACME-431"]


@pytest.mark.parametrize("column", SCANNED)
@pytest.mark.parametrize(
    "text, expect",
    [("Set on 2026-07-12.", "dates"), ("It used to retry.", "change narrative")],
)
def test_dates_and_history_are_refused_in_every_column(
    column: str, text: str, expect: str
) -> None:
    req = _requirement(**{column: text})
    _only(clean.requirement_problems(req, KNOWN), f"{column}: {expect}")


def test_requirement_id_and_section_are_not_scanned() -> None:
    req = _requirement(id="ACME-431", section="ACME-431")
    assert clean.requirement_problems(req) == []


def test_own_id_in_text_is_refused_unless_it_is_known() -> None:
    req = _requirement(id="ACME-9", why="ACME-9 protects data.")
    _only(clean.requirement_problems(req), "why: ticket refs")
    assert clean.requirement_problems(req, ["ACME-9"]) == []


@pytest.mark.parametrize("column", ["requirement", "acceptance", "why", "gap"])
def test_long_text_has_no_length_reason(column: str) -> None:
    req = _requirement(**{column: "Holds. " * 200})
    assert clean.requirement_problems(req) == []


def test_title_at_the_cap_is_accepted() -> None:
    assert clean.requirement_problems(_requirement(title="x" * MAX_DESCRIPTION)) == []


def test_long_title_is_reported_once() -> None:
    req = _forced(_requirement(), title="x" * (MAX_DESCRIPTION + 1))
    _only(clean.requirement_problems(req), "title: too long")


# --- constructors ------------------------------------------------------------
@pytest.mark.parametrize(
    "build, changes, message",
    [
        (_requirement, {"id": ""}, "id '' must be"),
        (_requirement, {"id": "RULE 1"}, "id 'RULE 1' must be"),
        (_requirement, {"title": ""}, "title must be 1 to 240"),
        (_requirement, {"title": "x" * (MAX_DESCRIPTION + 1)}, "title must be 1 to 240"),
        (_requirement, {"requirement": ""}, "`requirement` is empty"),
        (_requirement, {"status": "finished"}, "status 'finished'"),
        (_requirement, {"origin": "guessed"}, "origin 'guessed'"),
        (_requirement, {"status": "done", "gap": "Tablets."}, "cannot have a gap"),
        (_link, {"kind": "documented-by"}, "link kind"),
        (_link, {"target": "other.db#node"}, "exactly one"),
        (_link, {"node_id": None}, "exactly one"),
        (_link, {"node_id": None, "target": "other.db"}, "<db-file>#<node-id>"),
        (_link, {"node_id": None, "target": "#node"}, "<db-file>#<node-id>"),
        (_link, {"fingerprint": "", "cleared_reason": "read"}, "64 lowercase hex"),
        (_link, {"fingerprint": SHA.upper(), "cleared_reason": "read"}, "64 lowercase hex"),
        (_link, {"fingerprint": SHA}, "non-empty `cleared_reason`"),
        (_issue, {"id": "slow open"}, "id 'slow open' must be"),
        (_issue, {"symptom": ""}, "`symptom` is empty"),
        (_issue, {"fingerprint": SHA[:-1], "checked_reason": "read"}, "64 lowercase hex"),
        (_issue, {"fingerprint": SHA}, "non-empty `checked_reason`"),
    ],
)
def test_constructor_refuses_what_a_table_check_refuses(
    build: Callable[..., object], changes: dict[str, object], message: str
) -> None:
    with pytest.raises(RequirementFormatError, match=message):
        build(**changes)


# --- requirement_problems: structure -----------------------------------------
@pytest.mark.parametrize("column", ["title", "requirement"])
def test_whitespace_required_column_is_reported(column: str) -> None:
    req = _requirement(**{column: "  "})
    assert clean.requirement_problems(req) == [f"empty {column}"]


@pytest.mark.parametrize(
    "column, blank",
    [("id", ""), ("id", "  "), ("title", ""), ("requirement", "")],
)
def test_forced_blank_required_column_is_reported(column: str, blank: str) -> None:
    req = _forced(_requirement(), **{column: blank})
    assert clean.requirement_problems(req) == [f"empty {column}"]


@pytest.mark.parametrize("bad", ["RULE 1", "RULE/1", "RULE#1", "RÈGLE-1", "RULE-١", "RULE-1\n"])
def test_id_with_disallowed_characters_is_reported(bad: str) -> None:
    req = _forced(_requirement(), id=bad)
    _only(clean.requirement_problems(req), "id", repr(bad))


def test_id_with_every_allowed_character_is_accepted() -> None:
    assert clean.requirement_problems(_requirement(id="aZ0_.-")) == []


def test_unknown_status_is_reported() -> None:
    req = _forced(_requirement(), status="finished")
    _only(clean.requirement_problems(req), "status", "finished")


@pytest.mark.parametrize("status", ["planned", "partial", "done"])
def test_every_legal_status_is_accepted(status: str) -> None:
    assert clean.requirement_problems(_requirement(status=status)) == []


@pytest.mark.parametrize("gap", ["Tablets are not covered.", " "])
def test_gap_on_a_done_requirement_is_reported(gap: str) -> None:
    req = _forced(_requirement(), status="done", gap=gap)
    _only(clean.requirement_problems(req), "gap", "done")


def test_unknown_origin_is_reported() -> None:
    req = _forced(_requirement(), origin="guessed")
    _only(clean.requirement_problems(req), "origin", "guessed")


def test_inferred_origin_is_accepted() -> None:
    assert clean.requirement_problems(_requirement(origin="inferred")) == []


def _assert_link_reported(link: RequirementLink, expect: str) -> None:
    reasons = clean.requirement_problems(_requirement(links=[link]))
    _only(reasons, expect, repr(link.kind), repr(link.node_id), repr(link.target))


@pytest.mark.parametrize(
    "changes, expect",
    [
        ({"node_id": " "}, "empty node_id"),
        ({"fingerprint": SHA, "cleared_reason": " "}, "fingerprint without cleared_reason"),
        ({"node_id": None, "target": "other.db#"}, "<db-file>#<node-id>"),
        ({"node_id": None, "target": "/abs/other.db#node"}, "not an absolute path"),
        ({"node_id": None, "target": "C:/other.db#node"}, "not an absolute path"),
    ],
)
def test_bad_link_is_reported_and_identified(changes: dict[str, object], expect: str) -> None:
    _assert_link_reported(_link(**changes), expect)


@pytest.mark.parametrize(
    "changes, expect",
    [
        ({"kind": "documented-by"}, "kind"),
        ({"target": "other.db#node"}, "exactly one of node_id or target"),
        ({"node_id": None}, "exactly one of node_id or target"),
        ({"node_id": None, "target": "other.db"}, "<db-file>#<node-id>"),
        ({"node_id": None, "target": "#node"}, "<db-file>#<node-id>"),
        ({"fingerprint": "", "cleared_reason": "read"}, "64 lowercase hex"),
        ({"fingerprint": SHA[:-1], "cleared_reason": "read"}, "64 lowercase hex"),
        ({"fingerprint": SHA.upper(), "cleared_reason": "read"}, "64 lowercase hex"),
        ({"fingerprint": "g" * 64, "cleared_reason": "read"}, "64 lowercase hex"),
        ({"fingerprint": SHA + "\n", "cleared_reason": "read"}, "64 lowercase hex"),
        ({"fingerprint": SHA}, "fingerprint without cleared_reason"),
    ],
)
def test_forced_bad_link_is_reported_and_identified(
    changes: dict[str, object], expect: str
) -> None:
    _assert_link_reported(_forced(_link(), **changes), expect)


def test_every_bad_link_is_reported() -> None:
    links = [_link(node_id=" "), _link(), _link(node_id=None, target="other.db#")]
    reasons = clean.requirement_problems(_requirement(links=links))
    assert len(reasons) == 2


def test_several_problems_are_all_reported() -> None:
    req = _forced(_requirement(why="See ACME-1."), title="", origin="", status="")
    assert len(clean.requirement_problems(req)) == 4


# --- known_issue_problems ----------------------------------------------------
def test_clean_known_issue_has_no_problems() -> None:
    issue = _issue(fingerprint=SHA, checked_reason="Reproduced by the open test.")
    assert clean.known_issue_problems(issue) == []


def test_ticket_in_symptom_is_refused() -> None:
    reasons = clean.known_issue_problems(_issue(symptom="Blocks (ACME-431)."))
    assert reasons == ["symptom: ticket refs (belongs in git/tracker): ACME-431"]


def test_known_id_in_symptom_is_accepted() -> None:
    issue = _issue(symptom="Breaks ACME-66.")
    assert clean.known_issue_problems(issue, KNOWN) == []


def test_second_unknown_ticket_in_symptom_is_refused() -> None:
    issue = _issue(symptom="Breaks ACME-66, see ACME-431.")
    reasons = clean.known_issue_problems(issue, KNOWN)
    assert reasons == ["symptom: ticket refs (belongs in git/tracker): ACME-431"]


@pytest.mark.parametrize(
    "text, expect",
    [("Fails after 2026-07-12.", "dates"), ("The cache no longer clears.", "change narrative")],
)
def test_dates_and_history_in_symptom_are_refused(text: str, expect: str) -> None:
    _only(clean.known_issue_problems(_issue(symptom=text), KNOWN), f"symptom: {expect}")


def test_url_and_workaround_are_not_scanned() -> None:
    noisy = "ACME-431 2026-07-12 no longer"
    issue = _issue(url="https://tracker.example/ACME-431", workaround=noisy)
    assert clean.known_issue_problems(issue) == []


def test_long_symptom_has_no_length_reason() -> None:
    assert clean.known_issue_problems(_issue(symptom="Blocks. " * 200)) == []


def test_whitespace_symptom_is_reported() -> None:
    assert clean.known_issue_problems(_issue(symptom="  ")) == ["empty symptom"]


def test_forced_empty_symptom_is_reported() -> None:
    issue = _forced(_issue(), symptom="")
    assert clean.known_issue_problems(issue) == ["empty symptom"]


def test_whitespace_checked_reason_is_reported() -> None:
    issue = _issue(fingerprint=SHA, checked_reason="  ")
    assert clean.known_issue_problems(issue) == ["fingerprint without checked_reason"]


def test_forced_fingerprint_without_checked_reason_is_reported() -> None:
    issue = _forced(_issue(), fingerprint=SHA)
    assert clean.known_issue_problems(issue) == ["fingerprint without checked_reason"]
