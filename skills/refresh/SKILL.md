---
name: refresh
description: Re-derives the affected nodes of an existing code_graph.db against current source and rebuilds the committed database. This skill writes the graph. Use when the user asks to "refresh the code graph", "update the KG", "re-sync code_graph.db with the code" or says "the graph is stale", after shipping a feature that added, changed or deleted code, or after a codebase-kg pre-commit or pre-push message names unmapped, deleted-but-anchored or digest-drifted files. (For a new graph use build; for a read-only report of what is stale, use audit or validate.)
allowed-tools:
  # Both names the host gives the server: bare when the MCP server is installed
  # directly, prefixed when it arrives as a plugin.
  - mcp__codebase-kg__kg_search
  - mcp__codebase-kg__kg_node
  - mcp__codebase-kg__kg_find_by_path
  - mcp__codebase-kg__kg_upsert_node
  - mcp__codebase-kg__kg_delete_node
  - mcp__codebase-kg__kg_add_link
  - mcp__codebase-kg__kg_remove_link
  - mcp__codebase-kg__kg_add_reference
  - mcp__codebase-kg__kg_remove_reference
  - mcp__codebase-kg__kg_upsert_requirement
  - mcp__codebase-kg__kg_delete_requirement
  - mcp__codebase-kg__kg_confirm_requirement
  - mcp__codebase-kg__kg_upsert_known_issue
  - mcp__codebase-kg__kg_delete_known_issue
  - mcp__codebase-kg__kg_confirm_known_issue
  - mcp__codebase-kg__kg_neighborhood
  - mcp__codebase-kg__kg_requirement
  - mcp__codebase-kg__kg_requirements_for
  - mcp__codebase-kg__kg_overlaps
  - mcp__codebase-kg__kg_known_issues
  - mcp__plugin_codebase-kg_codebase-kg__kg_search
  - mcp__plugin_codebase-kg_codebase-kg__kg_node
  - mcp__plugin_codebase-kg_codebase-kg__kg_find_by_path
  - mcp__plugin_codebase-kg_codebase-kg__kg_upsert_node
  - mcp__plugin_codebase-kg_codebase-kg__kg_delete_node
  - mcp__plugin_codebase-kg_codebase-kg__kg_add_link
  - mcp__plugin_codebase-kg_codebase-kg__kg_remove_link
  - mcp__plugin_codebase-kg_codebase-kg__kg_add_reference
  - mcp__plugin_codebase-kg_codebase-kg__kg_remove_reference
  - mcp__plugin_codebase-kg_codebase-kg__kg_upsert_requirement
  - mcp__plugin_codebase-kg_codebase-kg__kg_delete_requirement
  - mcp__plugin_codebase-kg_codebase-kg__kg_confirm_requirement
  - mcp__plugin_codebase-kg_codebase-kg__kg_upsert_known_issue
  - mcp__plugin_codebase-kg_codebase-kg__kg_delete_known_issue
  - mcp__plugin_codebase-kg_codebase-kg__kg_confirm_known_issue
  - mcp__plugin_codebase-kg_codebase-kg__kg_neighborhood
  - mcp__plugin_codebase-kg_codebase-kg__kg_requirement
  - mcp__plugin_codebase-kg_codebase-kg__kg_requirements_for
  - mcp__plugin_codebase-kg_codebase-kg__kg_overlaps
  - mcp__plugin_codebase-kg_codebase-kg__kg_known_issues
  - Read
  - Grep
  - Glob
  - Bash(git diff:*)
  - Bash(git log:*)
  - Bash(git ls-files:*)
  - Write
  - Edit
  - Bash(rm .kg-export.json)
  - Bash(uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" *)
---

# refresh — re-derive the graph against current source

When `CLAUDE_PLUGIN_ROOT` is empty, as it is in Codex, the plugin root is the folder two levels above this `SKILL.md`.

Update `knowledge/code_graph.db` so it mirrors the code as it is **now**. Every refresh updates
*all* affected **nodes** — add new, edit changed, remove deleted — plus edges.

> **Run the graph CLIs through the Bash tool with the plugin's runner.** It needs only `uv` on
> `PATH`, works from any repo, and builds no environment. The same runner takes `build`,
> `export`, `migrate` and `upgrade`:
>
> ```sh
> uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" export -o .kg-export.json
> ```

## Two ways to write, and how to choose

Scope the change set (step 1) before picking one.

### One or two nodes → the write tools

`kg_upsert_node` for a description, an anchor list or an edge list; `kg_delete_node` for code that
is gone; `kg_add_link` / `kg_remove_link` for a pointer into another graph;
`kg_add_reference` / `kg_remove_reference` for the documentation a node depends on. Requirement and
known-issue rows have their own upsert, delete and confirm tools (step 5).

```
kg_upsert_node(nodes=[{"id": "feed_ranker",
                       "description": "Ranks the feed by freshness and per-source weight.",
                       "anchors": ["domain/FeedRanker.kt#FeedRanker"]}])
kg_delete_node(ids=["legacy_sync_worker"])                    # previews what cascades
kg_delete_node(ids=["legacy_sync_worker"], dry_run=False)
```

Only the keys you supply change, so omitting `edges` keeps them. A key the tool does not know is
refused with a "did you mean …?" hint, and nothing is written, so a misspelled key cannot pass as a
successful edit. `anchors`, `edges`,
`external_links` and `references` **replace** the whole list when present — read the node first
if you mean to append. A reference's `path` / `symbol` must equal one of the node's anchors, so
when an anchor moves, move the references that narrow to it in the same call. Add
`"rebaseline": true` only to a node you verified against current source (step 4). Each call is
atomic, runs `kg_validate` against the result and refuses anything that introduces a new finding,
and hands back every field it changed. A rejected call leaves the
committed file byte-identical, and there is no scratch file to clean up.

### A whole change set → export → edit → build

The usual case for a refresh: several nodes move together, and reading the JSON diff before it lands
is the point.

```sh
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" export -o .kg-export.json          # current graph, as JSON
#   … edit .kg-export.json …
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" build .kg-export.json -o knowledge/code_graph.db
```

Two properties make this safe:

- **Lossless.** Building an unedited export reproduces the file byte for byte, so an unchanged
  refresh leaves the git diff empty. Any change in the committed file is a change you made.
- **Validated.** The builder refuses a document that breaks a rule, names the node, and writes
  nothing. A dangling edge or a description carrying a ticket ref cannot land.

Delete `.kg-export.json` when you are done — it is a working file, not an artifact.

**Do not interleave the two in one refresh.** An export is a snapshot; building one taken before a
write-tool call silently reverts that call, and the result looks like a clean rebuild. In the bulk
path, run the requirement and known-issue writes of step 5 after the build. Rows on a node you delete
or rename are the exception: change them in the export (step 2).

## Workflow

### 1. Scope the change set
Determine what changed since the graph was last built:

- **If a pre-commit or pre-push staleness message brought you here, start from its three lists.**
  They are already scoped and categorized: source no node covers (`+`), deleted files the graph still
  anchors on (`-`), and mapped files whose contents no longer match the digest recorded at build time
  (`~` — the anchor still resolves, the description may not; `${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §6.3). Each list caps at 15
  entries, so re-derive with `git diff` only when one says "and N more".
- Otherwise, **diff from the commit that last touched the graph itself**. That commit is the
  watermark: everything after it is, by definition, code the graph has not seen.

  ```sh
  SINCE=$(git log -1 --format=%H -- knowledge/code_graph.db)
  git diff --name-only "$SINCE"...HEAD
  ```

  Use this rather than the `generated` date. A date needs a "commit near it" — a judgement call at
  the one point in the workflow where the scope has to be exact — and `${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §7 is explicit that
  the date is provenance, never a freshness claim: it can be bumped without a node changing, and a
  refresh scoped from a bumped date silently covers nothing. The graph's own commit cannot be wrong
  about when the graph last moved.

  Three cases the one-liner does not cover, each with an honest answer rather than a guess:

  | Situation | Scope |
  |---|---|
  | `$SINCE` is empty — the graph is new or uncommitted | The whole repo. There is no watermark yet, and that is `/codebase-kg:build`'s job, not a diff. |
  | `$SINCE` is not an ancestor of `HEAD` (rebased, or a branch) | `git merge-base $SINCE HEAD`, so the range is what this branch added rather than what it diverged around. |
  | The working tree is dirty | Add `git status --porcelain` — uncommitted work is exactly what the graph has not seen, and it is what the pre-commit hook will name next. |

  If unsure, or when the user named a feature, scope to that instead and say so.
- Map changed files → owning nodes with **`kg_find_by_path`** (that is what it is for), falling back
  to `kg_search` for concepts.

### 2. Re-derive each affected node
For every changed file / feature, **read the current source** and reconcile its node:

- **Unmapped** files/units — newly added, or long-present and never mapped → **add** a node (schema
  shape; grep-confirmed `path#Symbol` anchors). Not only the newly added ones: a file created ten
  commits ago and never covered is reported by the hooks and is exactly as much of a hole.
- **Changed** units → **edit** the node: fix `anchors` (symbols added/renamed/removed), rewrite the
  `description` to current behavior, update `edges`.
- **Deleted/renamed** units → **remove** or **rename** the node and fix every `edges` entry that
  pointed at it. (The builder will refuse the document otherwise, which is the safety net, not the
  plan.) A requirement link or a known issue on a node also blocks its delete (`ON DELETE RESTRICT`),
  and `cascade_inbound` does not remove either. Move or remove those rows in the same change:
  - **Write tools:** for a rename, create the new node first. Before `kg_delete_node`, send
    `kg_upsert_requirement` with the replacement `links` list, then move each known issue with
    `kg_upsert_known_issue` (`node`) or remove it with `kg_delete_known_issue`, which previews until
    `dry_run=False`. A moved link has no fingerprint until you confirm it (step 5).
  - **Export:** edit the `links` in the `requirements` array and the `node` entries in the
    `known_issues` array.

Keep descriptions inside the contract (`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §5): one short line, ≤ 240 chars, present tense,
no ticket ids, no dates, no "now does X instead of Y". If you find yourself narrating the change you
just made, that sentence belongs in the commit message.

### 3. Set `generated`
Set the document's `generated` to today. It is provenance — it records when the artifact was built.
Nothing gates on it, so it is not a substitute for doing step 2.

### 4. Build and validate
Run the builder. Then `kg_validate` — fix ungreppable anchors, and add nodes for anything under
`coverage.gaps` that deserves one (or add it to `exempt`, which records the decision instead of
leaving it looking like an oversight). Run `kg_stats` and report the delta. Both run through the
CLI, not MCP, and print JSON:

```bash
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query kg_validate
uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query kg_stats
```

Neither a build nor an edit changes a recorded baseline on its own. A drifted file stays in
`changed_since_built`, and in the pre-push stale-file list, until you say you checked it. For each node you
re-read against current source and verified, upsert it with `rebaseline: true`, after the build if
you ran one:

```
kg_upsert_node(nodes=[{"id": "feed_ranker",
                       "description": "Ranks the feed by freshness and per-source weight.",
                       "rebaseline": true}])
```

The flag re-hashes every file that node anchors, and the result lists each `source` row it changed.
Use it instead of deleting paths from the export's `sources` and rebuilding, and instead of
`KG_STALE_ACK`, which accepts stale files you chose not to fix rather than ones you verified.

The baseline belongs to the file, not the node. Re-baselining a file clears it for every node
anchored there, the same as `--rebaseline`. Before you set the flag, run `kg_find_by_path` on each
of the node's files and check every node it returns.

Nodes you did not re-read keep their old baseline and keep appearing in `changed_since_built` —
that is deliberate. Do **not** reach for `rebaseline: true` or `--rebaseline` to silence it. The
flag asserts you checked those files and `--rebaseline` asserts you checked everything. Using
either to clear a report you did not act on destroys the only signal that distinguishes a verified
description from a plausible one.

### 5. Requirements and known issues
Requirements are optional. They never block this skill, a commit or a push
(`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §14, §15). For each node you added or changed:

- **Look for a covering requirement first:** `kg_requirements_for` on the node or file, and the
  `requirements` list that `kg_search` returns.
- **Link to an existing requirement** when one covers the node. `links` replaces the whole list, so
  read the row with `kg_requirement` first and send every link you keep. Each entry holds only
  `kind` (`implemented-by` or `tested-by`) and either `node` or, for a node in another graph,
  `target`. A link you send unchanged keeps its fingerprint. A `kg_requirements_for` row whose
  `graph` is not `.` belongs to a peer graph, so edit it there.
- **Otherwise, propose one** with `kg_upsert_requirement`: `id`, `title`, `requirement` and
  `origin`. Use `inferred` for a rule you derived from code, and `stated` only when a person stated
  it. Check the `similar` list the call returns. If one of those rows covers the rule, link to it and
  remove your duplicate with `kg_delete_requirement`, which previews until `dry_run=False`.
- **Check suspect links.** A confirmed link turns `suspect` when its code or the rule text changes.
  Call `kg_confirm_requirement` only after you check that code against the rule text, with a `reason`
  that names the evidence: a test run or a code read. In `links`, name the node ids or targets you
  checked; omitting it confirms every link. Never confirm to clear a report. No other tool writes a
  link fingerprint, and `rebaseline: true` does not confirm a requirement. In the export, never
  write `fingerprint`, `cleared_reason` or `checked_reason` by hand.
- **Check known issues** with `kg_known_issues`. `recheck` means the node's files changed since the
  last confirmation, and `unchecked` means nobody has confirmed the issue. Read the code. If the
  defect is fixed, remove the row with `kg_delete_known_issue` and `dry_run=False`. If it still
  exists, call `kg_confirm_known_issue` with a `reason`. Record a newly found defect with
  `kg_upsert_known_issue`: `id`, `node` and `symptom`, plus optional `workaround` and `url`.

### 6. Commit
Commit `knowledge/code_graph.db` alongside the source change.

## Rules

- **The nodes are the deliverable.** Bumping `generated` without touching nodes is exactly the drift
  this plugin exists to prevent, and it is pointless, since nothing reads the date as a
  freshness claim.
- If the change set is large, cover it fully or state explicitly which nodes were updated and which
  remain — never imply completeness that wasn't achieved.
- Claims are **source-derived**: read the file, don't infer from the commit message or ticket.
- Keep it **point-don't-copy**: anchors and descriptions, never pasted code.

## When parity exists

If nodes carry `parity`/`counterpart`, a code change may have **closed or opened a gap** (a feature
that was `<codebase>-only` now exists on both sides, or a `matched` pair diverged). Update the
parity fields on the affected nodes, or hand the cross-codebase reconciliation to `link` if it
needs reading the peer repo. Note any parity change in the report.

Remember the store only accepts the three legal shapes (`${CLAUDE_PLUGIN_ROOT}/SCHEMA.md` §9): `matched` needs a
counterpart, `divergent` needs a counterpart *and* a divergence line, `<codebase>-only` must have
neither.

## Report format

```
## Code graph refresh — <codebase> (generated → <today>)
Scope: <feature / commit range>
Nodes: +<added> / ~<edited> / -<removed>
Edges updated: <list>
Requirements and known issues: <ids created / linked / confirmed / removed; left suspect or recheck; or none>
Parity changes: <node-id: old → new, or none>
Validation: <clean | findings>
```
