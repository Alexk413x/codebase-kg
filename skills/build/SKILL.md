---
name: build
description: Bootstraps a committed code_graph.db from source for a repo that has no graph yet, or whose graph is too narrow to keep. It reads the source tree and writes a source-derived, symbol-anchored graph per the codebase-kg schema. Use when the user asks to "build a code graph", "build a knowledge graph", "bootstrap a KG", "create a code_graph.db", "map this codebase" or "generate the code graph". (To update an existing graph use refresh. A repo with an old KNOWLEDGE_GRAPH.md is migrated, not rebuilt; this skill says how.)
allowed-tools:
  - Read
  - Grep
  - Glob
  - Bash(git ls-files:*)
  - Bash(rm .kg-export.json)
  - Agent
  - Write
  - Edit
  - Bash(uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" *)
---

# build — bootstrap a code graph from source

When `CLAUDE_PLUGIN_ROOT` is empty, as it is in Codex, the plugin root is the folder two levels above this `SKILL.md`.

Read a repo's source tree and emit a committed `knowledge/code_graph.db` that conforms to the
**schema** (`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md`). The graph is **source-derived** (every claim traces to
code), **symbol-anchored** (`path#Symbol`, never line numbers), and **point-don't-copy** (reference
symbols; never paste code). It is **descriptive**, not prescriptive.

> Read `${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` before starting — it is the contract this skill writes to. For the parallel
> sub-agent partitioning strategy on large repos, read `references/build-strategy.md`.

**If the repo already has a `knowledge/KNOWLEDGE_GRAPH.md`, stop and migrate instead:**
`uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" migrate knowledge/KNOWLEDGE_GRAPH.md`. Converting preserves curated
structure; rebuilding throws it away. The command writes `knowledge/code_graph.db` and refuses to
overwrite one that exists: add `--force` to replace it, or `-o <path>` to write elsewhere.

**If the repo already has a `code_graph.db`** (the "too narrow to keep" case), the plugin's search
gate denies an unscoped `Grep`/`Glob` until a graph query earns credit, telling you to query the
graph instead. That instruction does not apply here — a bootstrap re-derives from source on purpose,
and the graph you are about to replace is not the authority. Run the denied search again: a repeat
of a denied search always passes. Subagents are informed rather than denied.

The replacement graph holds only what the new JSON document carries. Before you write that document,
export the old graph with the runner below, and copy its `requirements` and `known_issues` arrays
into the new document (`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §14.9, §15). Keep the node ids that those
rows name, or repoint the rows: the builder refuses a link or a known issue that names a missing node.

> **Run the graph CLIs through the Bash tool with the plugin's runner.** It needs only `uv` on
> `PATH`, works from any repo, and builds no environment. The same runner takes `build`,
> `export`, `migrate` and `upgrade`:
>
> ```sh
> uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" export -o .kg-export.json
> ```

## How the graph is written

A bootstrap is bulk work by definition — every node at once — so this skill always uses the build
path. The artifact is SQLite, so it is not written with an editor. You author a **JSON document**
and hand it to the builder:

```sh
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" build .kg-export.json -o knowledge/code_graph.db
rm .kg-export.json
```

The builder validates before writing anything. If a node breaks a rule it names that node and writes
nothing — fix that node and run again. Delete the JSON when you are done; `code_graph.db` is the
committed artifact.

The MCP write tools (`kg_upsert_node` and friends) are for **targeted** corrections to a graph that
already exists — one description, one link. Do not build a graph a node at a time with them: a
bootstrap authored that way runs the whole-graph validator once per node and produces no reviewable
diff of the result.

```json
{
  "codebase": "android",
  "root": "app/src/main/java/com/example/acme",
  "language": "kotlin",
  "counterpart": "../../acme-ios/knowledge/code_graph.db",
  "generated": "2026-07-30",
  "covers": ["**/*.kt"],
  "exempt": ["**/test/**/*.kt"],
  "nodes": [
    {
      "id": "feed_ranker",
      "kind": "Domain (pure)",
      "description": "Ranks the main feed by freshness, breaking flag and normalized source/category weight.",
      "section": "DOMAIN",
      "anchors": ["domain/FeedRanker.kt#FeedRanker"],
      "edges": ["feed_view_model", "reading_event_entity"]
    }
  ]
}
```

`covers` and `exempt` declare which files under `root` need a node and which are deliberately
unmapped (`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §3.1). Paths in `anchors` use forward slashes and are
relative to `root`.

## Workflow

### 1. Configure
Read `.claude/codebase-kg.local.md` if present. It can set `root` and `graph_path`. Infer the rest:
`root` = the main source dir (unless the file sets it), `codebase` = a short name. `codebase`,
`counterpart` and `language` go in the JSON document and then in the graph's `meta`. The local file
does not carry them. The graph is **always** written to `knowledge/code_graph.db` — create
`knowledge/` if needed. There is no repo-root fallback; only a `graph_path` override in `.local.md`
changes the location. Confirm the inferred config with the user in one message before building.

### 2. Survey the source tree
`git ls-files` (or `Glob`) under `root` to inventory files. Group them into **subsystems** — the
natural sections (entry point, navigation/shell, domain model, view-models, views, services, data
layer, DI/modules, theme, …). The grouping fits *this* codebase; do not impose another repo's
sections.

### 3. Derive nodes (parallelize on large repos)
For each subsystem, identify the meaningful units (a screen, a model, a service, a module). For
each, write a node per `${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §4:

- `id` — a stable concept slug (not the filename).
- `kind` — free text (`Composable`, `ViewModel`, `Service`, `@Model`, `module`, …).
- `anchors` — `path#Symbol` for each defining symbol, relative to `root`. **Grep the symbol to
  confirm it exists** before writing the anchor. Never write a line number.
- `description` — **one short line, ≤ 240 chars**: what it is and what it does, now. No ticket ids,
  no dates, no change narrative — see §5 of `${CLAUDE_PLUGIN_ROOT}/SCHEMA.md`. The builder rejects all three.
- `edges` — ids of nodes it depends on / relates to (intra-graph only). Every id must exist, or the
  build fails.
- `section` — the subsystem grouping.

On a repo big enough that one pass would be shallow, fan out one `Agent` sub-agent per subsystem
(read-only Explore agents) that returns nodes in the JSON node shape; then merge into one document.
See `references/build-strategy.md`.

### 4. Build
Write the JSON, then run the builder. Iterate on any node it names until it writes cleanly.

### 5. Validate
Run `kg_validate` (or the `validate` skill) and fix what it finds — chiefly ungreppable anchors
and `coverage.gaps`. Run `kg_stats` and report the shape (node/edge counts, kinds) to the user.
Both run through the CLI, not MCP, and print JSON:

```bash
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query kg_validate
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query kg_stats
```

If `coverage.declared` is `false`, go back to step 2 and write `covers`. A graph that has not
declared its scope cannot report a file type it never covered, so a clean result at this point is
not evidence of anything.

### 6. Record requirements and known issues (optional)
Requirement and known-issue rows (`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §14, §15) never block this
skill, a build, a commit or a push. A graph with none is complete. Their write tools need a built
graph, so call them after validation is clean. A build from a JSON document written before a
write-tool call silently drops that call's rows, so export again before any later rebuild. This
skill pre-approves no write tools, so a write call may prompt. Reads run through the CLI:

```bash
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query kg_requirements_for '{"node_or_path": "feed_ranker"}'
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query kg_requirement '{"id": "RULE-1"}'
```

For each node you add or change, link it to an existing requirement that covers it, or propose a new
one:

- **Check first.** Run `kg_requirements_for` on the node. Do not write a rule it returns a second
  time.
- **Propose.** `kg_upsert_requirement` takes a `requirements` list. A new row needs `id`, `title`,
  `requirement` and `origin`: `inferred` for a rule you derive from code, `stated` only when a person
  stated it. `status` defaults to `planned`, so set it to match what the code meets. Each `links`
  entry is `{"kind": "implemented-by", "node": "<node id>"}`; `kind` can also be `tested-by`, and
  `target` replaces `node` for a node in another graph.
- **Reuse.** The call returns the `similar` existing rows. If one covers the rule, link the node to
  that row and delete the duplicate you wrote (`kg_delete_requirement` with `dry_run=false`).
- **Extend a row.** `links` replaces the whole list. Read the row with `kg_requirement` first, then
  send each existing link (only `kind` plus `node` or `target`) with the new one.
- **Confirm only with evidence.** Call `kg_confirm_requirement` with `id`, a `reason` that names the
  test run or the code read, and the checked node ids or targets in `links` (omitting `links`
  confirms all of them). Otherwise leave links unconfirmed. Never confirm to clear a report.
- **Known issues.** To record a defect you find while reading the code, call `kg_upsert_known_issue`
  with a `known_issues` list: `id`, `node` and `symptom`, plus optional `workaround` and `url`.

### 7. Commit
Add these lines to the repo's `.gitattributes`, then commit the graph:

```
*.db binary diff=codegraph
code_graph.db binary diff=codegraph
```

It is a committed artifact — that is the point of it. The `diff=codegraph` half makes the file
reviewable once a clone runs `<hooks dir>/install.sh`, which `/codebase-kg:setup` commits. Committing
the attribute means every clone gets the routing even though the driver itself is local config. Both
lines, so a repo that overrides `graph_path` still matches. If the repo has other `.db` files, add
only `knowledge/code_graph.db binary diff=codegraph`, so a blanket `*.db` does not reroute them. Step
7 of `/codebase-kg:setup` makes the same check.

### 8. Wire the repo
Run `/codebase-kg:setup` once. It is idempotent and non-destructive: it vendors the advisory
pre-commit and pre-push staleness checks into the repo's hooks dir and registers the textconv driver
step 7 just declared the attribute for. Without it a freshly built graph has no wiring at all —
nothing reports when the code moves away from it.

The search gate and the commit-time check ship inside the plugin and need no install; they activate on
their own when the repo has a graph.

### 9. Parity (only if paired)
If a `counterpart` repo exists, leave parity fields out of this pass and hand off to `link`,
which reads both codebases. Building one side cleanly first is the right order.

## Quality bar

- **Every anchor greps.** If a symbol can't be found, the node is wrong — fix it, don't ship it.
- **Descriptions state the present.** If you catch yourself writing why something changed, that
  belongs in the commit, not the graph.
- **No copied code, no line numbers, no ticket-derived claims.**
- **Comprehensive, not partial.** Cover the subsystems; a half-built graph that looks complete is
  worse than none. If scope is limited, say which subsystems were covered and which were not.

## Resources

- **`references/build-strategy.md`** — partitioning a large repo across parallel sub-agents, and the
  node-derivation checklist per subsystem.
- **`${CLAUDE_PLUGIN_ROOT}/templates/code_graph.template.json`** — the JSON document the builder reads,
  with the top-level keys (`codebase`, `root`, `covers`, …) and a node shape to copy from. Its `_comment`
  lines are ignored by the builder.
- **`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md`** — the node/edge/parity contract.
