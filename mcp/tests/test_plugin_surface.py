"""Every registered tool is reachable, and every named tool is registered.

A structure review found `kg_neighborhood` and `kg_find_by_link` registered on
the server, covered by tests, documented in the README — and named in no skill's
`allowed-tools`, so nothing could call them. The gate's own denial message
instructed an agent to use `kg_neighborhood` while every skill it might then
invoke was forbidden from doing so. Dead surface is invisible to unit tests by
construction: each half is fine, only the join is broken.

The same review found the skills allowlisting only `mcp__codebase-kg__*` though
the plugin's own hook documents that the host also names the server
`mcp__plugin_codebase-kg_codebase-kg__*` under plugin load.

These tests are about the plugin as an assembled thing, so they read the shipped
markdown rather than the Python.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

try:
    import yaml
except ImportError:  # pragma: no cover - yaml ships with the dev env
    yaml = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent.parent
SKILLS = sorted(ROOT.joinpath("skills").glob("*/SKILL.md"))
COMMANDS = sorted(ROOT.joinpath("commands").glob("*.md"))
CATALOG = ROOT / "mcp" / "src" / "codebase_kg" / "catalog.json"

BARE = "mcp__codebase-kg__"
PLUGIN = "mcp__plugin_codebase-kg_codebase-kg__"


def registered_tools() -> set[str]:
    """The tool names the MCP server actually exposes."""
    return {t["name"] for t in json.loads(CATALOG.read_text(encoding="utf-8"))["tools"]}


def cli_only_tools() -> set[str]:
    """Read tools that `kg_cli.py query` runs and the MCP server does not expose."""
    from codebase_kg import query

    return set(query.TOOLS) - registered_tools()


CLI_RUNNER = 'Bash(uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" *)'
CLI_RUNNER_NO_UV = 'Bash(python3 -I -S "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" *)'


def frontmatter(path: Path) -> dict[str, object]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---"), f"{path.name} has no frontmatter"
    assert yaml is not None, "pyyaml is required for the surface tests"
    data = yaml.safe_load(text.split("---", 2)[1])
    assert isinstance(data, dict), f"{path.name} frontmatter is not a mapping"
    return data


def allowed_entries(path: Path) -> list[str]:
    """`allowed-tools` as a list of strings, whatever YAML made of it."""
    raw = frontmatter(path).get("allowed-tools") or []
    assert isinstance(raw, list), f"{path.name}: allowed-tools is not a list"
    return [str(entry) for entry in raw]


def allowed_kg_tools(path: Path) -> set[str]:
    """The bare `kg_*` names a skill permits, both prefixes folded together."""
    out: set[str] = set()
    for entry in allowed_entries(path):
        for prefix in (PLUGIN, BARE):  # PLUGIN first — it contains BARE's suffix
            if entry.startswith(prefix):
                out.add(entry[len(prefix):])
                break
    return out


def slash_names() -> set[str]:
    """Every name that appears in the slash menu.

    A skill and a command are listed the same way, and the name comes from the
    skill's DIRECTORY rather than its frontmatter `name`. That is why a thin
    command fronting a same-named skill showed the feature twice.
    """
    return {p.parent.name for p in SKILLS} | {p.stem for p in COMMANDS}


def test_there_are_skills_to_check() -> None:
    """A glob that silently matches nothing would make every test below pass."""
    assert len(SKILLS) >= 7, [p.parent.name for p in SKILLS]


def test_setup_asks_before_writing_when_claude_starts_it() -> None:
    """Setup writes git hooks and git config. Claude may start it from the
    SessionStart notice, but only if the body makes it ask first."""
    setup = ROOT / "skills" / "setup" / "SKILL.md"
    assert "disable-model-invocation" not in frontmatter(setup)
    body = setup.read_text(encoding="utf-8").split("---", 2)[2]
    assert "## Ask before writing when you start this yourself" in body
    assert "continue only if the user says yes" in body


def test_no_feature_appears_in_the_slash_menu_twice() -> None:
    """The invariant the thin commands broke. Each feature is a skill (which
    also auto-triggers) or a command (which does not), never both under one
    name — the harness offers no way to hide either from the menu, so the only
    control is not shipping the duplicate."""
    skills = [p.parent.name for p in SKILLS]
    commands = [p.stem for p in COMMANDS]
    overlap = sorted(set(skills) & set(commands))
    assert not overlap, f"listed twice in the slash menu: {overlap}"


def test_a_skills_directory_matches_its_frontmatter_name() -> None:
    """The directory wins in the menu, so a mismatch means the skill is invoked
    under one name and describes itself as another."""
    for skill in SKILLS:
        declared = frontmatter(skill).get("name")
        assert declared == skill.parent.name, (
            f"{skill.parent.name}: frontmatter says name={declared!r}"
        )


# --- nothing invented --------------------------------------------------------
@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_every_tool_a_skill_allows_is_registered(skill: Path) -> None:
    unknown = allowed_kg_tools(skill) - registered_tools()
    assert not unknown, f"{skill.parent.name} allows tools the server does not expose: {unknown}"


# `kg_`-shaped names in the docs that are deliberately not MCP tools: the
# vendored git hooks, the in-session hooks, the CLI runner and the headers helper, and a config key.
NOT_TOOLS = {
    "kg_pre_commit", "kg_pre_push", "kg_search_gate", "kg_path", "kg_cli", "kg_headers",
}


def named_tools(text: str) -> set[str]:
    """The `kg_*` tool names a document refers to.

    The MCP prefixes are stripped first, or a plain `\\bkg_\\w+\\b` scan reads
    `mcp__plugin_codebase-kg_codebase-kg__kg_stats` as the two fragments
    `kg_codebase` and `kg__kg_stats` and every document fails.
    """
    text = text.replace(PLUGIN, " ").replace(BARE, " ")
    return set(re.findall(r"(?<![\w-])(kg_[a-z_]+)\b", text)) - NOT_TOOLS


@pytest.mark.parametrize(
    "doc", SKILLS + COMMANDS, ids=lambda p: p.parent.name if p.name == "SKILL.md" else p.stem
)
def test_every_tool_a_document_names_in_prose_is_registered(doc: Path) -> None:
    """Catches a renamed tool that only survives in an instruction."""
    unknown = named_tools(doc.read_text(encoding="utf-8")) - registered_tools() - cli_only_tools()
    assert not unknown, f"{doc} names tools neither the server nor the CLI runs: {sorted(unknown)}"


def test_the_cli_runs_the_tools_dropped_from_mcp() -> None:
    assert cli_only_tools() == {"kg_stats", "kg_validate", "kg_parity_gaps"}


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_a_skill_naming_a_cli_only_tool_may_run_the_cli(skill: Path) -> None:
    """A skill that tells the agent to run `kg_validate` must allow the runner that runs it."""
    named = named_tools(skill.read_text(encoding="utf-8")) & cli_only_tools()
    if named:
        assert CLI_RUNNER in allowed_entries(skill), (
            f"{skill.parent.name} names {sorted(named)} but does not allow {CLI_RUNNER}"
        )


# --- nothing stranded --------------------------------------------------------
def test_every_registered_tool_is_reachable_from_some_skill() -> None:
    """The dead-surface check. A tool no skill may call is capability nobody can
    reach, however well it is implemented and tested."""
    reachable: set[str] = set()
    for skill in SKILLS:
        reachable |= allowed_kg_tools(skill)
    stranded = registered_tools() - reachable
    assert not stranded, f"registered but reachable from no skill: {sorted(stranded)}"


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_a_skill_allows_both_names_the_host_may_give_the_server(skill: Path) -> None:
    """`hooks/kg_search_gate.py` matches both forms and `hooks.json` matches both
    forms; a skill that lists only one is denied its own tools under the other."""
    tools = allowed_entries(skill)
    bare = {t[len(BARE):] for t in tools if t.startswith(BARE)}
    plugin = {t[len(PLUGIN):] for t in tools if t.startswith(PLUGIN)}
    assert bare == plugin, (
        f"{skill.parent.name} lists different tools under the two server names; "
        f"only bare: {sorted(bare - plugin)}, only plugin: {sorted(plugin - bare)}"
    )


# --- the gate hands off to something that exists -----------------------------
def test_the_gate_message_names_only_real_tools() -> None:
    """The gate denies a search and tells the agent what to run instead. If that
    instruction names a tool the server does not expose, the gate has stranded
    the agent it interrupted."""
    import sys

    sys.path.insert(0, str(ROOT / "hooks"))
    import kg_search_gate as gate

    named = named_tools(gate.GATE_MESSAGE)
    assert named, "the gate message no longer names a tool to run"
    unknown = named - registered_tools()
    assert not unknown, f"gate message names unknown tools: {sorted(unknown)}"


def test_the_gate_hands_off_to_a_skill_that_exists() -> None:
    import sys

    sys.path.insert(0, str(ROOT / "hooks"))
    import kg_search_gate as gate

    referenced = set(re.findall(r"/codebase-kg:(\w+)", gate.GATE_MESSAGE))
    assert referenced, "the gate message no longer points anywhere"
    missing = referenced - slash_names()
    assert not missing, f"gate points at slash names that do not exist: {sorted(missing)}"


# --- every slash reference resolves ------------------------------------------
@pytest.mark.parametrize(
    "doc", SKILLS + COMMANDS, ids=lambda p: p.parent.name if p.name == "SKILL.md" else p.stem
)
def test_every_slash_reference_in_a_document_resolves(doc: Path) -> None:
    """`/codebase-kg:foo` in a skill or command has to name something that
    exists. The rename from `kg-refresh` to `refresh` moved every one of these,
    and a missed reference sends the reader to a slash command that is gone.
    """
    referenced = set(re.findall(r"/codebase-kg:([a-z][a-z0-9-]*)", doc.read_text(encoding="utf-8")))
    missing = referenced - slash_names()
    assert not missing, f"{doc} points at slash names that do not exist: {sorted(missing)}"


def test_a_skill_that_names_another_skill_names_a_real_one() -> None:
    """Cross-references between skills, written as `` `refresh` skill ``."""
    names = {p.parent.name for p in SKILLS}
    for doc in SKILLS + COMMANDS:
        for named in re.findall(r"`([a-z][a-z0-9-]*)`\s+skill\b", doc.read_text(encoding="utf-8")):
            assert named in names, f"{doc} names a missing skill: {named}"


# --- the CLI runner ------------------------------------------------------------
RUNNER = 'uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py"'


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_a_skill_that_runs_the_cli_pre_approves_exactly_that_command(skill: Path) -> None:
    """The rule must match the command text the skill prints, quotes included,
    or every CLI call prompts."""
    body = skill.read_text(encoding="utf-8").split("---", 2)[2]
    if RUNNER not in body or frontmatter(skill).get("disable-model-invocation"):
        pytest.skip("this skill runs no CLI on its own")
    assert f"Bash({RUNNER} *)" in allowed_entries(skill)


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_a_skill_that_allows_the_uv_runner_also_allows_it_without_uv(skill: Path) -> None:
    """A host with Python and no `uv` runs the same runner as `python3 -I -S`."""
    allowed = allowed_entries(skill)
    if CLI_RUNNER not in allowed:
        pytest.skip("this skill does not run the CLI")
    assert CLI_RUNNER_NO_UV in allowed
    body = skill.read_text(encoding="utf-8")
    assert "python3 -I -S" in body.split("---", 2)[2], "the skill does not say when to use the fallback"


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_no_skill_pre_approves_a_whole_command_family(skill: Path) -> None:
    broad = {"Bash(uvx:*)", "Bash(rm:*)", "Bash(python:*)", "Bash(uv:*)"}
    assert not broad & set(allowed_entries(skill)), skill.parent.name


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_skills_name_the_agent_tool_by_its_current_name(skill: Path) -> None:
    assert "Task" not in allowed_entries(skill), skill.parent.name
