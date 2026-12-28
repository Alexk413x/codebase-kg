---
name: query
description: Finds and explains code in a repo that has a knowledge/code_graph.db. It answers where code lives from the committed graph, then reads the anchored source to confirm what the code does now. Use when the user asks "where does X live", "what handles X", "what depends on X", "how is X wired", "show me the X code", "orient me in this codebase", "what would break if I change X", or when the codebase-kg search gate denied a Grep/Glob and said to query the graph first. (To change the graph use refresh; to check whether it is still accurate use validate or audit.)
allowed-tools:
  # Both names the host gives the server: bare when the MCP server is installed
  # directly, prefixed when it arrives as a plugin.
  - mcp__codebase-kg__kg_search
  - mcp__codebase-kg__kg_node
  - mcp__codebase-kg__kg_neighborhood
  - mcp__codebase-kg__kg_find_by_path
  - mcp__codebase-kg__kg_find_by_kind
  - mcp__codebase-kg__kg_find_by_link
  - mcp__codebase-kg__kg_find_by_reference
  - mcp__codebase-kg__kg_requirement
  - mcp__codebase-kg__kg_requirements_for
  - mcp__codebase-kg__kg_overlaps
  - mcp__codebase-kg__kg_known_issues
  - mcp__plugin_codebase-kg_codebase-kg__kg_search
  - mcp__plugin_codebase-kg_codebase-kg__kg_node
  - mcp__plugin_codebase-kg_codebase-kg__kg_neighborhood
  - mcp__plugin_codebase-kg_codebase-kg__kg_find_by_path
  - mcp__plugin_codebase-kg_codebase-kg__kg_find_by_kind
  - mcp__plugin_codebase-kg_codebase-kg__kg_find_by_link
  - mcp__plugin_codebase-kg_codebase-kg__kg_find_by_reference
  - mcp__plugin_codebase-kg_codebase-kg__kg_requirement
  - mcp__plugin_codebase-kg_codebase-kg__kg_requirements_for
  - mcp__plugin_codebase-kg_codebase-kg__kg_overlaps
  - mcp__plugin_codebase-kg_codebase-kg__kg_known_issues
  - Read
  - Grep
  - Glob
  - Bash(uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" *)
---

# query — find code through the graph, confirm it in the source

When `CLAUDE_PLUGIN_ROOT` is empty, as it is in Codex, the plugin root is the folder two levels above this `SKILL.md`.

The graph is a committed map of this codebase. Use it to answer **where** something lives, then read
the anchored files to answer **what it does now**. That split is the whole contract:

- **The graph is authoritative for structure.** It knows the components a search string does not
  appear in — the class that handles ranking without the word "rank" in it, the module a feature
  depends on three hops away.
- **The source is authoritative for behavior.** The graph is a snapshot taken at build time. A
  description can be stale; the file cannot.

A text search reverses both. It finds strings, not components, and it re-derives a map that already
exists.

## If a search gate sent you here

In a repo that has a graph, the plugin denies a `Grep`/`Glob` (or shell `grep`/`rg`/`git grep`/`find -name`)
aimed at mapped code until a codebase-kg query earns credit. One query clears the next few searches
(`gate_credit`, default 3); when the credit runs out, the gate denies again. A search that names
its files is never gated, and neither is one of a folder the graph maps no code in. The denial is this workflow's cue, not an obstacle. Run
step 1, and:

- **The graph answers it** → carry on from step 2. You are done faster than the grep would have been.
- **The graph does not cover it** → say so and run the same search again. A repeat of a denied
  search always passes, however you reword the command. Then treat the miss as a finding: a hole in
  the map is worth reporting, and `/codebase-kg:refresh` is what fills it.

Never report "the graph has nothing" without having run `kg_search` with more than one phrasing.

If nothing answers as the codebase-kg server on its port, the gate cannot be satisfied, so it
allows the search and says so once per session. The message names the fix:
`uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" server start`. Run it,
then reconnect the server from `/mcp` or start a new session. Until then, `kg_*` MCP calls fail,
but `kg_cli.py query` calls still run.

## Workflow

### 0. Confirm the repo has a graph
`Glob` for `**/code_graph.db`. If `.claude/codebase-kg.local.md` sets `graph_path`, check that path
instead. With no graph, call no `kg_*` tool and no `kg_cli.py` command: they can only fail. Answer
with `Grep`, `Glob` and `Read`, and say in one line that `/codebase-kg:build` maps the repo.

### 1. Locate
Start with **`kg_search`** — a persisted FTS5 index over ids, kinds, descriptions and anchors, with
CamelCase split, so `video playback` finds `VideoPlaybackService`. Search the concept, not the
identifier you are guessing at.

When you already have a more specific handle, go straight to it:

| You have | Use |
|---|---|
| a file path from a stack trace, diff or hook report | `kg_find_by_path` |
| a node id | `kg_node` |
| a category ("every ViewModel", "every migration") | `kg_find_by_kind` |
| a node in a paired repo's graph | `kg_find_by_link` |
| a platform API, spec or doc URL that moved | `kg_find_by_reference` |
| a node id or file path, and "why does this code exist" | `kg_requirements_for`, then `kg_requirement` |
| a requirement id, and "what does it cover" | `kg_requirement` |
| a node or file you are about to build on | `kg_known_issues` |
| a suspicion that requirements or code duplicate each other | `kg_overlaps` |
| no idea of the shape of the repo | `kg_stats` first — sections and kinds are the table of contents (see below) |

`kg_stats` runs through the CLI, not MCP, and prints JSON:
`uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query kg_stats`.

### 2. Expand
**`kg_neighborhood`** from the node you landed on. This is the step that makes the graph worth
having: it returns what the node points at and what points back, so "what breaks if I change this"
is one call rather than a recursive grep. Widen the hops only while each hop is still relevant.

### 3. Confirm in source
`Read` the files the anchors name. Anchors are `path#Symbol` relative to the graph's `root`
(`kg_stats` reports it), never line numbers, so they survive edits above them.

**Read before you answer.** If a description and the code disagree, the code wins and the description
is a finding.

### 4. Answer, and say what is graph and what is source
Cite the anchors you actually read. Where you are repeating a node description without having opened
the file, say so — that is the difference between "the map says" and "the code does".

## Requirements and known issues

A graph can also record what the code must do (requirements) and the defects it has today (known
issues).

### Read a requirement

To find an id, start from the code with `kg_requirements_for(node_or_path)`, where an empty
`node_ids` means the graph maps no node there. From a concept, use `kg_search`, which returns a
`requirements` list beside the node results.

`kg_requirement(id)` then returns:

- the full rule text: `requirement`, `acceptance` and `why`;
- `status` and `gap`, which say how much of the requirement the code meets;
- each link with its `kind` (`implemented-by` or `tested-by`), its `state`, and the linked node's
  `description`.

A row whose `graph` is not `.` comes from a peer graph, which the MCP `kg_requirement` does not
read. Pass that path to the CLI:
`uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query --graph '<path>' kg_requirement '{"id": "<id>"}'`.

### Before you build on a node

Call `kg_known_issues(node_or_path)`; `kg_node` and `kg_find_by_path` also return `known_issues`.
The state `checked` means the node's files are unchanged since someone confirmed the defect.
`recheck` means they changed since then, so verify in source. `unchecked` and `unverifiable` issues
need the same check.

### Read the states

- A link is `confirmed`, `suspect`, `unconfirmed`, `unverifiable` or `broken`. A requirement takes
  the worst state of its links, or `unlinked` when it has none.
- Only `confirmed` means someone checked the current code. Read `state`, not the `confirmed` flag on
  a link, which stays true after the link turns `suspect`.
- `origin: inferred` means an agent derived the requirement from code. It describes current behaviour,
  not stated intent. `stated` means a person stated it.
- A `confirmed` link does not replace reading the source for a claim about behaviour.

Requirements and known issues are optional. No rows is a normal answer, including on an older graph,
and not a hole in the map. Say that the graph records none; do not invent a reason the code exists.

## Report a stale map

Anything you hit along the way is worth one line at the end:

- an anchor whose symbol is no longer in the file, or whose file is gone;
- a description that no longer matches what you read;
- a file with no node at all;
- a `suspect` or `broken` requirement link;
- a known issue in `recheck`, or one the source no longer bears out.

Point at `/codebase-kg:refresh` for the fix, `/codebase-kg:validate` for a full deterministic sweep.
Do not fix the graph from inside this skill — this one only reads.

## Rules

- **Do not paste code into the answer** beyond the few lines that carry the point. Point at
  `path#Symbol`; the reader has the repo.
- **Do not treat the graph as the last word on behavior.** It is a snapshot. Every behavioral claim
  in your answer traces to a file you opened in this session.
- **Do not refresh, upsert, confirm, or delete anything.** This skill has no write tools on purpose.
