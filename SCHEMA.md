# Codebase Code-Graph — Schema

> The canonical spec for a `code_graph.db`. Generic across languages and repos.
> Skills generate and refresh graphs to this shape; the MCP server queries it.
> If you change the schema, change it here first — and then in
> `mcp/src/codebase_kg/schema.py`, which is the executable copy of §4–§6.

## Contents

- §0 What a code graph is (and is not)
- §1 One graph per repo
- §2 Why a database
- §3 The `meta` table; §3.1 declaring `covers`
- §4 The `node` table
- §5 The `description` contract; §5.1 enforcement; §5.2 good and bad
- §6 `anchor` and `edge`: §6.1 anchors, §6.2 edges, §6.3 `source` baselines, §6.4 `node_fts`
- §7 Keeping it current; §7.1 the two write paths
- §8 Per-repo config
- §9 Cross-codebase parity
- §10 Genericity rules
- §11 Migrating from `KNOWLEDGE_GRAPH.md`
- §12 `external_link` — pointers into another graph
- §13 `reference` — the documentation a node depends on
- §14 `requirement` — what the code must do, and the code that does it
- §15 `known_issue` — a defect the code has today

## 0. What a code graph is (and is not)

A code graph is a **source-accurate index of one codebase**. Nodes are the codebase's meaningful
units (a screen, a model, a service, a module, an actor); edges are the relationships between them.
An agent reads the graph to **orient and find code without re-deriving the map every session**.

The graph is a **tool that reflects current code state to reduce search cost. Nothing more.**

- **Descriptive, with one prescriptive layer.** Nodes record what the code *is*. The
  `requirement` table (§14) records what the code *must do* and links each requirement to the
  code that does it and the tests that prove it. The graph still does not assign work,
  prioritize, or track tickets. Requirements and known issues (§15) are optional: a graph with
  none is complete.
- **Source-derived, not history-derived.** Every claim traces to code as it stands. Tickets, dates
  and "what changed" belong to git and the tracker; a node that carries them is carrying a copy that
  will go stale. §5.1 makes this a rule the store enforces.
- **Point, don't copy.** Reference symbols; never paste code into the graph. Copied code rots.
- **Advisory, with one gate.** Freshness, drift, and validation surface as advice. They never gate a
  build, a tool, or a commit. The push hook gates on exactly one thing: any mapped file that has
  drifted (§6.3), including files the push touches.
- **Machine-first.** The artifact is a database, read by tools. It is not meant to be read raw.
  `git diff` shows it as JSON once a clone wires the textconv driver (§1); without the driver git
  prints `Binary files differ`.

## 1. One graph per repo

One `code_graph.db` per codebase, **identified by where it lives** (its repo / directory), not by a
platform-prefixed filename. The iOS graph lives in the iOS repo; the Android graph lives in the
Android repo. A repo's graph is generic — nothing in the schema is platform-specific.

Filename: `code_graph.db`. **Location: a `knowledge/` subdirectory** (`knowledge/code_graph.db`).
This is the single convention: there is **no repo-root fallback**. The location is configurable per
clone via `graph_path` — see §8 and `templates/codebase-kg.local.md.example`.

**It is committed.** The artifact reflects the code's current state and travels with the code.

Add this to the repo's `.gitattributes` so git treats it as the binary it is and routes `git diff`
through the `codegraph` textconv driver:

```gitattributes
knowledge/code_graph.db binary diff=codegraph
```

The attribute is committed. The driver is per-clone git config, which `/codebase-kg:setup` installs
through the committed `install.sh`. A clone without the driver still works and shows
`Binary files differ`.

Git's packfile delta compresses it across refreshes regardless — SQLite's page layout means
unchanged rows sit in unchanged pages — so committed history stays small.

## 2. Why a database

The predecessor format was a single Markdown file parsed on every load. Three things forced the
change, in order of importance:

| | Markdown | `code_graph.db` |
|---|---|---|
| **Load cost** | O(nodes) — parse the whole file every time | **O(1)** — ~1 ms at any size |
| **Integrity** | checked after the fact by `kg_validate` | **enforced at write time** by constraints |
| **Search** | linear scan over every node | persisted **FTS5** index, ~0.5 ms |
| **Update** | rewrite the whole file | change the rows that changed |

The integrity row is the one that matters most. A dangling edge is not a thing the graph reports —
it is a thing the file physically cannot contain (§6).

## 3. The `meta` table

Config and provenance, as key/value rows. The MCP server and the hooks read it.

| key | required | meaning |
|---|---|---|
| `schema_version` | ✅ | Set by the writer (`5`). A reader refuses a version outside the range it speaks rather than guessing. v3 and v4 are still readable (§13, §14). |
| `codebase` | ✅ | Short name — `android`, `ios`, `web`, `backend`. Used in `<codebase>-only` parity flags. |
| `root` | ✅ | The code root this graph describes, **repo-relative** (e.g. `app/src/main`). Anchor paths are relative to it. |
| `generated` | ✅ | `YYYY-MM-DD` the artifact was last built. **Provenance, not a contract** — nothing gates on it (§7). |
| `counterpart` | ⬜ | Path to a paired repo's `code_graph.db`, for parity, with forward slashes (the writer converts backslashes). Omit for a single-codebase repo. |
| `language` | ⬜ | Hint for symbol tooling only. Grep always works; ctags/LSP are opportunistic. |
| `covers` | ⬜ | Globs, one per line, of files a node is expected to exist for. **Declare this** — §3.1. |
| `exempt` | ⬜ | Globs, one per line, subtracted from `covers`: in scope, deliberately unmapped. |
| `peers` | ⬜ | Paths, one per line, of other graphs whose requirements may link to this graph's nodes (§14.6). Relative to the `knowledge/` directory. |

`root` must be repo-relative: the graph is committed and shared, so an absolute `root` is per-clone
and won't match anywhere else.

The authoring JSON can carry further scalar keys, either at the top level or inside an `extra`
object. The writer stores each as one more `meta` row. A key that names a row in the table above
(`schema_version`, `codebase`, `root`, `generated`, `counterpart`, `language`, `covers`, `exempt`)
cannot be set this way. The writer ignores it, so `extra` cannot overwrite what the build sets.

### 3.1 Declare `covers` — an undeclared graph cannot report what it is missing

Before this existed, "which files should be covered?" was answered by inference: the source
extensions were whatever extensions the graph *already* anchored. That is genuinely
language-agnostic, and it is silent by construction — a file type with zero coverage contributes
zero extensions, so it is never examined, so it never warns.

It was not hypothetical. On the RPN calculator all 142 anchors were `.kt`, and so:

| | files | uncovered | reported? |
|---|---|---|---|
| `.kt` | 92 | 1 | ✅ |
| `.xml` | 34 | **34** | ❌ invisible |
| `.kts` | 3 | **3** | ❌ invisible |
| `.properties` | 5 | **5** | ❌ invisible |
| `.toml`, `.pro` | 2 | **2** | ❌ invisible |

`kg_validate` was green on a graph that described none of the build config, and there was no
question you could ask it that would say so.

With `covers`, every file under `root` lands in exactly one bucket — `covered`, `gap`, `exempt`,
or `out_of_scope`. There is no fifth invisible state. `exempt` is what says "yes, in scope, and
deliberately not mapped" so a real decision is recorded rather than looking identical to an
oversight.

Patterns are gitignore-flavoured: `**/` spans path segments, `*` and `?` stay within one, a
trailing `/` means everything beneath. They match paths relative to `root`.

`covers` outranks the conventional-ignore directories (`build`, `out`, `target`, `dist`, `vendor`,
`node_modules`, `.github` and similar), which the tree walk otherwise skips. A file such as
`app/src/main/kotlin/com/acme/build/Config.kt` is classified when `app/src/**/*.kt` matches it, at any
depth. One exception: a pattern that opens with a wildcard (`**/*.py`) names no directory, so it never
admits a directory with an ignored name. The in-session hooks and the pre-push check consult `covers`
before the ignored-directory list as well.

```
covers: app/src/**/*.kt
        **/*.gradle.kts
        gradle/libs.versions.toml
        app/src/main/AndroidManifest.xml
exempt: **/test/**/*.kt
        app/src/main/res/**
```

A graph with no `covers` still works and still reports what it can — but `kg_validate` returns
`coverage.declared: false` with an explicit warning that the answer is incomplete, rather than
presenting a partial check as a clean bill of health.

The same declaration drives the pre-push hook, so all three surfaces agree on scope instead of
each carrying its own guess.

## 4. The `node` table

One row per component.

| column | required | meaning |
|---|---|---|
| `id` | ✅ | Stable kebab/snake slug, **primary key**. The handle every edge and counterpart link uses. Name it for the *concept*, not the file (`saved_articles`, not `SavedArticleEntity_kt`) so renaming a file doesn't force an id change. |
| `kind` | ✅ | **Free-text** role: `Composable`, `ViewModel`, `actor`, `@Model`, `Service`, `module`, `Repository`, `enum`, `hook`, `route`, … Free-form *by design* — this is what keeps the schema language-agnostic. Do NOT constrain it to a fixed enum. |
| `description` | ✅ | One short line: what it is and what it does. **≤ 240 chars**, present tense, no history. See §5. |
| `section` | ⬜ | Free-text grouping (`APP ENTRY`, `SERVICES`, …). Display only, no semantics. |
| `parity` | ⬜ | `matched`, `divergent`, or `<codebase>-only`. Multi-codebase only. §9. |
| `counterpart` | ⬜ | `<peer-graph-path>#<node-id>`, with forward slashes. §9. |
| `divergence` | ⬜ | One line naming *how* the two sides differ. Only when `parity = divergent`. |

## 5. The `description` contract

A description says **what the component is and what it does**. That is the part an agent cannot
cheaply recover by grepping, so it earns its place.

It must **not** carry:

- **ticket ids** (`ACME-431`) — the tracker has them
- **dates** — git has them
- **change narrative** ("now sends", "no longer pauses", "Live-verified: …", "replaced X") — a
  description states the present; the past is a commit message

This is not style advice. It is the finding that motivated the rewrite: in the live Android graph
the summaries were 62% of the payload, carried 171 ticket refs, and were the *sole* reason the
format needed a maintenance ceremony at all. Structure regenerates correctly; hand-written history
rots.

### 5.1 Enforced, not requested

`length(description) <= 240` is a CHECK constraint. The rest is enforced by the writer, which
refuses to build a graph containing a violation and names the offending node. Both surfaces run the
same rules (`mcp/src/codebase_kg/clean.py`), and `kg_validate` reports any that somehow got in.
The dates and change-narrative checks skip text inside a backtick code span, because a code span
names a file, test or symbol. Ticket ids are checked everywhere.

### 5.2 Good and bad

```
✅  Foreground Media3 MediaSessionService owning the video feed's ExoPlayer;
    survives backgrounding with a media notification and lock-screen transport.

❌  Foreground Media3 MediaSessionService for the video feed (ACME-433) so video
    playback survives backgrounding. Mirrors audio_service (ACME-146).
    Live-verified 2026-06-19: screen-off keeps state=PLAYING.
```

Same component. The first is durable; the second needed re-verifying every sprint.

## 6. `anchor` and `edge`

### 6.1 Anchors — symbol pointers, never line numbers

One row per anchor: `(node_id, ord, path, symbol)`. `path` is relative to `meta.root`; `symbol` is a
grep-resolvable name, or NULL for a whole-file anchor (a manifest, a config file). `ord` preserves
the author's order.

The path is normalized when the anchor is created: backslashes become slashes, `./` segments and
doubled slashes collapse, and a leading `..` stays. `src\a.kt`, `./src/a.kt` and `src//a.kt` are all
`src/a.kt`.

Line numbers are the **#1 source of drift** — they rot on every edit above them. Symbols
(`Article`, `FeedRanker.rank`) are **stable**, **greppable**, and **universal**. A CHECK constraint
rejects a symbol that starts with a digit, so a line-number anchor cannot be written.

`path` is indexed, which is what makes `kg_find_by_path` — "which node owns this file?" — a lookup
rather than a scan.

### 6.2 Edges — intra-graph, and provably resolvable

One row per relationship: `(src, dst)`, both foreign keys into `node(id)`.

- `dst` is a foreign key, so **a dangling edge cannot be written**.
- `(src, dst)` is the primary key, so a duplicate edge cannot be written.
- A self-edge `(a, a)` is allowed: a method found within its own file, a use case that references itself. It does not count as an edge from another node, so it never blocks a delete, and a node whose only edge is a self-edge still counts as isolated. A graph built before self-edges were allowed rejects them until you run `kg_cli.py upgrade --force <graph>`.
- `ON DELETE RESTRICT` on `dst`, so removing a node cannot silently strand what points at it.

Edges stay *within one graph*. Cross-graph links are `counterpart` (§9), not edges.

### 6.3 `source` — what the code looked like when the graph was built

One row per anchored file: `(path, sha)`, a SHA-256 of the file's content at build time. For a `.py` file
the digest leaves out comments, so a comment-only edit is not drift; a file whose recorded digest is its
raw content digest still matches it. Every other file is digested as raw content, with CRLF folded to LF.

This is what makes a green `kg_validate` mean something. Checking that a symbol still exists proves
the *pointer* resolves; it says nothing about whether the *description* still fits. A refactor that
keeps a class name and rewrites everything inside it passes the symbol check cleanly while turning
the description into a lie. Comparing the digest catches exactly that.

Keyed by path rather than carried on `anchor`, because the digest is a fact about the file: on the
RPN calculator 142 anchors span 91 files, so per-anchor storage would repeat 64 bytes 51 times for
nothing.

Never authored by hand — `build.py` and `kg_upsert_node` compute it from source, through the same
helper. A typed hash would be worse than none. A build gives a baseline to every anchored file
that has none, and an upsert does the same for the files its nodes anchor. Both drop the row of a
file no node anchors any more, and so does `kg_delete_node`.

Two rules keep the signal honest:

- **A mismatch is not a failure.** `kg_validate` reports it as `changed_since_built` and leaves `ok`
  true. Folding it into `ok` would fail every graph the moment anyone edited a covered file — the
  same false-alarm problem as the date-based gate this replaced.
- **A rebuild does not re-bless what nobody re-read.** Baselines already on record survive
  export → edit → build, and an upsert leaves them alone, so a node the author never looked at
  keeps flagging. Re-baselining is an explicit claim that the descriptions were re-checked:
  `--rebaseline` for the whole graph, or `"rebaseline": true` on one node in `kg_upsert_node`,
  which re-hashes the files that node anchors. The row belongs to the file, so either one clears
  the file for every node anchored to it. `--rebaseline` with no source tree in reach has nothing to
  re-hash, so it keeps the recorded baselines and says so.

A graph built with no source tree in reach simply has no rows here, reported as `unhashed` — which
reads as "no baseline", never as "nothing changed".

**One comparison, one place.** Everything that reports staleness — `kg_stats`, `kg_validate`, and
both git hooks — goes through `codebase_kg/staleness.py`. The digest carries a rule inside it (the
hash folds CRLF to LF, because the builder reads the working tree while the hooks read the git blob),
and a caller that re-derived the comparison for itself got 113 stale files where the truth was 47 —
then nearly wrote those digests back as baselines, which would have left every file it "fixed"
reading as drifted forever. The hook keeps a vendored copy because it must run with no plugin
install; `tests/test_hook_parity.py` asserts the two agree statement for statement.

**The repo-wide question.** A change set can only report the files in it, so a file that drifts and
is never re-derived is named once and then never again. `kg_stats.staleness` is the standing total —
stale files and the nodes that describe them — reported where an agent orients first.

### 6.4 `node_fts` — the search index

An FTS5 table over each node's id, kind, description and anchors. CamelCase identifiers are indexed
in split form as well as whole, so `video playback` finds `VideoPlaybackService`.

The index is **persisted in the file**. It is built once at write time and costs nothing on open —
which is why it is affordable here and was not when the format was Markdown, where any index had to
be rebuilt on every load.

## 7. Keeping it current

There is no freshness contract, because a date cannot express one. The old format had a
`refreshed:` header and a push gate that compared it to today; the header could be — and was —
bumped without the nodes changing.

Staleness is answered by comparing the graph to the code:

- **`kg_validate`** — anchors whose file or symbol no longer exists, files under `root` that
  `covers` says should be mapped and aren't (§3.1), and files whose contents changed since the
  graph was built (§6.3). All three are facts about the source tree.
- **the staleness hooks** — the same three questions, scoped to what you are committing or pushing,
  plus the repo-wide total those three cannot see. They read the digests out of git (the index, or
  the pushed tips). `pre-commit` reports and exits 0. `pre-push` exits non-zero for one thing: any
  drifted mapped file, released by `KG_STALE_ACK=<count>`, `SKIP_KG=1` or
  `--no-verify`.
- **the commit-time check** — a hook on `git commit` that asks the codebase-kg server. It lists
  unmapped and changed files to the agent.

The rule for an update is unchanged and still matters: **update all affected nodes** — add nodes for
new files/features, edit nodes whose code changed, remove nodes for deleted code. What is gone is
the ceremony around proving you did.

### 7.1 Two ways to write, chosen by size

An agent cannot edit SQLite, so for a long time every change went through
`export → edit the JSON → build`. That is still exactly right for **bulk** work — a parity sweep, a
restructuring, a whole refresh's change set — where reviewing the diff before applying it is the
point, and where a rebuild's byte-identical no-op proves the diff is real.

It was never right for "fix one description". For that there are the **write tools**:

| tool | does |
|---|---|
| `kg_upsert_node(nodes)` | creates or updates node(s); only the keys supplied change |
| `kg_delete_node(ids, dry_run, cascade_inbound)` | previews the cascade, then deletes. Requirement links in peer graphs that name the node do not block the delete. The preview and the result list them as `peer_requirement_links`, and they turn `broken` in the peer. |
| `kg_add_link` / `kg_remove_link` | one `external_link` row (§12) |
| `kg_add_reference` / `kg_remove_reference` | one `reference` row (§13) |
| `kg_upsert_requirement` / `kg_delete_requirement` | requirement rows and their links (§14) |
| `kg_confirm_requirement` | re-fingerprints a requirement's links, with a reason (§14.4) |
| `kg_upsert_known_issue` / `kg_delete_known_issue` / `kg_confirm_known_issue` | `known_issue` rows (§15) |

`kg_upsert_node` refuses a key it does not know, at the node level and inside an anchor, link or
reference object. The error suggests the closest accepted key ("did you mean …?") and says nothing was
written. The tool schema sets `additionalProperties: false` to match.

They weaken nothing in this document:

- **Atomic.** The mutation runs against a private copy of the file inside one transaction, and the
  copy replaces the original only at the end. A rejected edit leaves the committed graph
  byte-identical — not rolled back, *never opened for writing*. An accepted edit is written through
  the same build as `export` → `build`, so it leaves the bytes a rebuild of the same content gives
  (a v3 graph stays v3 until a reference is written).
- **Validated, not merely constrained.** `kg_validate` runs against the copy, and the write is
  refused if it introduced a finding the graph did not already have. The test is *no new findings*,
  never *clean* — a graph mid-refactor carries findings, and demanding zero would lock the tools out
  of the graphs that most need editing.
- **Reported.** Every call returns the rows and fields it changed, before and after — the review the
  JSON diff gave for free.

A delete says what it takes **before** it takes it. `anchor`, `edge.src`, `external_link` and
`reference` are
`ON DELETE CASCADE` because those rows are parts of the node; `edge.dst` is `ON DELETE RESTRICT`
because something else points at it (§6.2), so the delete is *blocked* rather than quietly removing
the relationship. `dry_run` defaults to true and lists both.

## 8. Per-repo config

Everything repo-specific is **config, not code** — and the project-level config is the committed
`meta` table itself (§3). It is shared with the team because the graph is committed:

- `codebase`, `root`, `counterpart`, `language`, `covers`, `exempt` — read from the graph by the
  MCP server, the hooks and the pre-push check.

`graph_path` (where the file lives) defaults to `knowledge/code_graph.db`, with **no repo-root
fallback**. Because all of the above lives in the committed graph, **no separate config file is
needed**.

A `.claude/codebase-kg.local.md` is an **optional, per-developer override** — by the `.local`
convention it is gitignored, never committed. Use it only when one clone differs. It carries the
YAML front-matter keys `graph_path` and `root`, plus the hook settings (`search_gate`,
`gate_shell_search`, `gate_credit`, `commit_check`, `platform_hint`, `exclude_ext`). `exclude_ext` is
the list of file extensions that never count as source when the graph declares no `covers`; setting
it replaces the default list (`templates/codebase-kg.local.md.example` shows it). The older key name `kg_path` is
still read. Nothing reads `codebase`, `counterpart` or `language` from this file: set those in the
graph's `meta` table.

## 9. Cross-codebase parity

Two paired codebases keep **two independent graphs**, each a true mirror of *its own* source. Parity
is expressed by **direct node cross-linking**, not a third artifact:

- A node carries `counterpart` → the paired node in the other graph, plus a `parity` status and
  (when divergent) a one-line `divergence`.
- Detail stays on each side. No duplication.
- "Find all gaps" is a **query** (`kg_parity_gaps`), not a file.
- Links are **reciprocal**; validation flags a `counterpart` the other side doesn't link back to.

The three shapes — and these are the *only* three the store will accept:

| `parity` | Meaning | `counterpart` | `divergence` |
|---|---|---|---|
| `matched` | Same feature, equivalent implementation (allowing expected platform tooling: SwiftUI↔Compose, SwiftData↔Room, Combine↔Flow). | **required** | must be absent |
| `divergent` | Both have it, implemented differently enough to flag. | **required** | **required** |
| `<codebase>-only` | Present here, absent from the peer **in code** (a PRD mention does not count — verify against source). | must be absent | must be absent |

Every one of those rules is a CHECK constraint. A half-filled parity triple is not a validation
finding; it is a failed write. An empty or whitespace-only `parity`, `counterpart` or `divergence`
counts as unset, and the writer stores it as NULL. A `counterpart` path is stored with forward
slashes.

`counterpart` is **only** for parity between two codebases. To link a node into a graph of a
*different kind* — a screen graph, a docs graph — use `external_link` (§12). Those CHECKs are exactly
why there are two mechanisms: a link to a screen node has no parity status, "matched" between a
Composable and a screen is not a claim anyone can evaluate, and relaxing the constraints so a second
use case fits would trade this guarantee for a convenience.

## 10. Genericity rules (do not violate)

- **No language hardcoding** in the schema, skills, or MCP. `kind` is free text; source reading is
  agent-driven, so any language is handled. The "which files are source?" question is answered by
  the graph's declared `covers` (§3.1), never from a built-in list of languages.
- **Symbol discovery via Grep always**, ctags/LSP only when present — never assume a toolchain.
- **All per-repo specifics live in config** (§8), never in the generic components.

## 11. Migrating from `KNOWLEDGE_GRAPH.md`

Once per repo:

```sh
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" migrate knowledge/KNOWLEDGE_GRAPH.md
```

It converts rather than regenerates — ids, kinds, anchors, edges and parity survive verbatim — and
reports what it changed: descriptions scrubbed, dangling edges dropped, parity triples normalized.
The output goes beside the source as `code_graph.db`. The command refuses to overwrite an existing
output; pass `--force` to replace it, or `-o` to write elsewhere. The markdown file is left
untouched; delete it once you are satisfied.

Per-node `updated` dates and the header's accumulated refresh log do not carry over. They were the
duplicated-from-git content this rewrite exists to remove.

## 12. `external_link` — pointers into another graph

A project can hold several committed graphs in one `knowledge/` directory: this code graph and
graphs of other kinds, such as a screen graph. `external_link` is how a node here points at a node
in one of them. This section is the specification for this plugin's side of the mechanism.

```sql
CREATE TABLE external_link (
    node_id TEXT NOT NULL REFERENCES node(id) ON DELETE CASCADE,
    target  TEXT NOT NULL,   -- "<db-file>#<node-id>"
    kind    TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (node_id, target),
    CHECK (target <> ''),
    CHECK (instr(target, '#') > 1)
) WITHOUT ROWID;
CREATE INDEX external_link_target ON external_link(target);
```

- `target` is `<db-file>#<node-id>`. The writer stores it with forward slashes, strips a leading
  `knowledge/`, and collapses `./` segments and doubled slashes in `<db-file>`, as for an anchor
  path (§6.1). A leading `..` stays.
- `<db-file>` is relative to the `knowledge/` directory that holds the graph. It may not be absolute
  (a leading slash, a drive letter or a UNC path). An absolute path breaks on the next clone. A
  relative path may use `..` to reach a sibling checkout, as in `../../other-repo/knowledge/code_graph.db`.
  The write tools and the builder refuse an absolute target. `kg_validate` reports one that reached the file another way as `malformed`,
  without opening anything.
- `kind` says what the link means from this side: `implements`, `tests`, `presented-by`, … Free text,
  and empty means unspecified.
- The peer's node table comes from the peer's `meta.node_table`. A peer without that key is probed
  for a table named `node`, `screen` or `action`, in that order.
- A link whose peer database is **absent** is a warning: each graph must be fully usable alone, and
  the other plugin is an optional install. A peer file that exists but is not a readable graph is
  also a warning. A link whose peer exists but whose node id is **missing**, or whose target is
  malformed, is an error. `kg_validate` reports these under `external_link_issues` and `ok` becomes
  false.
- Unlike `counterpart` (§9), links are **not** required to be reciprocal. "This code presents that
  screen" is not a symmetric claim; parity between two codebases is.

**Copied, not imported.** `mcp/src/codebase_kg/links.py` is a self-contained module that each plugin
using this mechanism carries its own copy of. A shared library would extract that one file and add a
repository both plugins must version against, plus a release cycle for every one-line fix.

**Additive, and no schema bump.** A v3 graph written before this table existed simply has no
`external_link`, and the reader probes rather than assumes. An older server reading a newer graph
ignores the links, which is the same state as a graph that has none. Nothing breaks in either
direction, which is why adopting it did not invalidate a single committed artifact.

Tools: `kg_node` returns `external_links`; `kg_find_by_link(target)` is the reverse lookup;
`kg_validate` reports what did not resolve.

## 13. `reference` — the documentation a node depends on

A node relies on facts it does not own: what a platform API returns, what a spec requires, what an
upstream issue says is broken. `reference` records where each fact is documented, so that when an
SDK or a spec moves you can list what the code relies on and re-read it.

It is not `external_link` (§12). That table's target is `<db-file>#<node-id>`, a node in another
graph, and it is checked by opening that graph. A URL has no node to resolve to.

```
reference(node_id, ord, kind, title, url, path, symbol)
```

| column | meaning |
|---|---|
| `node_id` | the node that depends on the fact. Rows cascade with their node. |
| `ord` | author order, as in `anchor`. `(node_id, ord)` is the primary key. |
| `kind` | a short tag: `platform-api`, `spec`, `rfc`, `issue`. Free text; empty means unspecified. |
| `title` | a human label for the page. Searchable through `kg_search`. |
| `url` | required, non-empty. |
| `path`, `symbol` | optional. Narrow the reference to one file, or to one function in it. |

In the authoring JSON, a node carries `references`, each a bare URL string or an object:

```json
"references": [
  {"url": "https://developer.android.com/reference/android/view/TouchDelegate",
   "kind": "platform-api", "title": "TouchDelegate",
   "path": "ui/Librarian.java", "symbol": "Librarian.expandTouchTarget"}
]
```

**A narrowing must equal one of the node's own anchors.** `path` alone must be the path of one of
the node's anchors. `path` with `symbol` must be exactly one of its `path#symbol` anchors. `symbol`
without `path` is not allowed. This rule is the reason the two columns can be trusted: anchors are
what `kg_validate` already resolves against source (§6.1), so a narrowing that equals an anchor
inherits that check, and a narrowing that named anything else would be free text nobody verifies.
To narrow to a method, anchor the method.

The rule is enforced twice:

- **On write.** The builder and the write tools refuse a node whose reference narrows to something
  that is not one of its anchors. That includes an edit that removes or renames the anchor and
  leaves the reference behind, which is the moment a reference starts to go stale. Move both in the
  same call.
- **On `kg_validate`.** `reference_issues` lists any such row that reached the file another way. It
  counts against `ok`.

The URL itself is not fetched. Nothing in this plugin makes network calls, and a dead link is not a
fact about the code.

**Schema v4, and v3 still opens.** This table moved `schema_version` from 3 to 4, which
`external_link` deliberately did not. The difference is what an older server does to the rows: it
cannot see them, so its next export → build writes the graph back without them and reports success.
At v4 that server refuses the file and says to update the plugin instead. In the other direction
nothing breaks. A v3 graph is a v4 graph with no `reference` table, the reader probes for the table,
and every committed v3 graph opens and behaves as it did. A v3 graph becomes v4 in one of three ways:
`kg_cli.py upgrade`, any export → build, or the first reference written with a write
tool, which creates the table and moves the stamp in place.

Tools: `kg_node` returns `references`; `kg_find_by_reference(query, kind)` is the reverse lookup, by
URL or title substring; `kg_add_reference` / `kg_remove_reference` write one row;
`kg_upsert_node` replaces a node's whole list.

## 14. `requirement` — what the code must do, and the code that does it

A requirement states what the code must do and how to prove it. Each requirement is one row,
with its full text, so an agent reads it through the same tools it uses for code. Links tie
each requirement to the nodes that implement it and the nodes that test it. A fingerprint on
each link records what that code looked like when someone last confirmed the requirement
holds. When the code changes, the link reports as **suspect** until someone confirms it again.

Requirements are optional and never gate a build, a tool, a commit, or a push. A graph with no
requirements is complete. Agents are encouraged to add them as they work on a codebase: link
code to an existing requirement when one covers it, and write a new one when none does.

### 14.1 Tables

```sql
CREATE TABLE requirement (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    requirement TEXT NOT NULL,
    acceptance  TEXT NOT NULL DEFAULT '',
    why         TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'planned',
    gap         TEXT NOT NULL DEFAULT '',
    origin      TEXT NOT NULL,
    section     TEXT NOT NULL DEFAULT '',
    CHECK (id <> '' AND id NOT GLOB '*[^A-Za-z0-9_.-]*'),
    CHECK (title <> '' AND length(title) <= 240),
    CHECK (requirement <> ''),
    CHECK (status IN ('planned', 'partial', 'done')),
    CHECK (gap = '' OR status <> 'done'),
    CHECK (origin IN ('stated', 'inferred'))
) WITHOUT ROWID;

CREATE TABLE requirement_link (
    req_id         TEXT NOT NULL REFERENCES requirement(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,
    node_id        TEXT REFERENCES node(id) ON DELETE RESTRICT,
    target         TEXT,
    fingerprint    TEXT,
    cleared_reason TEXT NOT NULL DEFAULT '',
    CHECK (kind IN ('implemented-by', 'tested-by')),
    CHECK ((node_id IS NULL) <> (target IS NULL)),
    CHECK (target IS NULL OR instr(target, '#') > 1),
    CHECK (fingerprint IS NULL
           OR (length(fingerprint) = 64 AND fingerprint NOT GLOB '*[^0-9a-f]*')),
    CHECK (fingerprint IS NULL OR cleared_reason <> '')
);
CREATE UNIQUE INDEX requirement_link_key
    ON requirement_link(req_id, kind, coalesce(node_id, target));
CREATE INDEX requirement_link_node ON requirement_link(node_id);
CREATE INDEX requirement_link_target ON requirement_link(target);

CREATE VIRTUAL TABLE requirement_fts USING fts5(
    req_id UNINDEXED,
    text,
    tokenize = 'unicode61 remove_diacritics 2',
    prefix = '2 3'
);
```

| column | meaning |
|---|---|
| `id` | The requirement's handle, such as `RULE-66`. Letters, digits, `_`, `.` and `-`. |
| `title` | One line naming the rule, 240 characters or fewer. |
| `requirement` | What must hold. Required. |
| `acceptance` | How to prove it holds: the tests or the observable result. Strongly encouraged. |
| `why` | Optional. What breaks if someone bends the rule. Not who decided it or when: git has that. |
| `status` | `planned`, `partial` or `done`: how much of the requirement the code meets. |
| `gap` | What is still missing. Allowed only when `status` is not `done`. |
| `origin` | `stated`: a person stated the requirement. `inferred`: an agent derived it from code, so it describes current behaviour until a person confirms it. |
| `section` | Free-text grouping, as on `node`. Display only. |

A link names its node one of two ways. `node_id` names a node in this graph and is a foreign
key, so a link to a missing local node cannot be written, and deleting a node that a
requirement links to is blocked, as `edge.dst` is (§6.2). `target` names a node in another
graph as `<db-file>#<node-id>`, with the path rules of `external_link` (§12).

`requirement_fts` indexes each requirement's id, title, requirement and acceptance text. The
writer builds it, as it builds `node_fts` (§6.4).

### 14.2 The text contract

The cleaner (§5.1) runs on `title`, `requirement`, `acceptance`, `why` and `gap`. It refuses
dates and change narrative in every column. It refuses ticket ids too, with one exception: a
token that equals the id of a requirement in the same graph is a cross-reference, not a
ticket. The match ignores `.` and `-` at either end of the token, so `RULE-66.` and
`...RULE-66` cite `RULE-66`. `id` is not scanned. Dates and change narrative inside a backtick
code span are not checked, because a code span names a file, test or symbol. A span runs from a
backtick to the next backtick, and an unpaired backtick starts none. Ticket ids inside a span are
still refused.

### 14.3 Fingerprints and link states

A link's fingerprint is a SHA-256 over two inputs:

1. The requirement's normative text: `requirement` and `acceptance`. `title`, `why`, `gap`,
   `status` and `section` are left out, so rewording an explanation does not make every link
   suspect.
2. The digest of each file the linked node anchors, sorted by path. The digest is the one
   `staleness.py` computes (§6.3), CRLF folding included. No caller computes it another way.
   A node that anchors no files adds no digests, so its link fingerprints the text alone. This
   holds for an entity of a peer graph that is not a code graph, such as a screen.

The exact byte layout lives in one function in `staleness.py`, beside the file digest. Each
link has one state:

| state | meaning | counts against `ok` |
|---|---|---|
| `confirmed` | The stored fingerprint equals the current one. | no |
| `suspect` | The fingerprint differs: the code or the requirement text changed since confirmation. | no |
| `unconfirmed` | No fingerprint: nobody has confirmed this link yet. A link with no fingerprint is `unconfirmed` whether or not its peer graph is in reach. | no |
| `unverifiable` | The link has a fingerprint, but the peer graph or a source file is not in reach, so no current fingerprint exists to compare. | no |
| `broken` | A `target` whose peer exists but has no such node, or a malformed `target`. | **yes** |

A requirement's state is the worst state among its links, in the order `broken`, `suspect`,
`unconfirmed`, `unverifiable`, `confirmed`. A requirement with no links is `unlinked`.

Editing `requirement` or `acceptance` changes input 1, so every link of that requirement turns
suspect. That is intended: changed rule text needs the code checked against it again.

### 14.4 Confirming

`kg_confirm_requirement(id, reason, links=None)` computes the current fingerprint of each
named link, or of every link when `links` is omitted, and stores it with `reason`. `reason`
is required and names the evidence: the test run or the code read. Any agent may confirm.
The tool returns each link's state before and after.

Nothing else writes a fingerprint. A build, an export → build round trip and an upsert all
keep the stored fingerprints as they are, for the same reason a rebuild keeps file baselines
(§6.3): a fingerprint claims that someone re-checked the requirement, and only a confirm makes
that claim.

### 14.5 Overlap

Two checks find requirements or code that do the same job. Both give the same result every
run and make no network calls.

- **Similar requirements.** Similarity is the Jaccard index of the two requirements' token
  sets, taken from `title` and `requirement` after lowercasing and removing stop words. On a
  write, `kg_upsert_requirement` returns the five nearest existing requirements, found
  through `requirement_fts` and ranked by that index. The write goes ahead either way; the
  agent decides whether to link to an existing requirement or keep the new one.
- **Duplicate implementations.** Two local nodes that are both `implemented-by` links of one
  requirement, with no edge between them in either direction, may be two pieces of code
  delivering the same outcome.

`kg_overlaps(threshold=0.4)` lists both: requirement pairs at or above the threshold, and
duplicate-implementation pairs.

### 14.6 Requirements in another graph

A requirement can live in one repo while its code lives in another. Its link then uses
`target`. To answer "which requirements does this node serve", a graph reads the
`requirement_link` rows of its peers, opened read-only. The peers are the paths in
`meta.peers`. When that key is absent, they are the graphs that this graph's
`external_link` targets name. A peer that is absent or unreadable is skipped with a warning,
as in §12.

### 14.7 Tools

| tool | does |
|---|---|
| `kg_requirement(id)` | The row, each link with its state and the linked node's description, and the nearest similar requirements |
| `kg_requirements_for(node_or_path)` | The requirements that a node, or the nodes anchoring a file, serve, from this graph and its peers |
| `kg_overlaps(threshold)` | §14.5 |
| `kg_upsert_requirement(requirements)` | Creates or updates rows. Only the keys supplied change. `links`, when supplied, replaces the list; a link kept unchanged keeps its fingerprint. Returns the similar requirements. |
| `kg_delete_requirement(ids, dry_run)` | Previews, then deletes rows and their links. The preview lists, as `cited_by`, the requirements and known issues whose text cites a deleted id. The delete is refused while any remains, because the citation would become a ticket ref. |
| `kg_confirm_requirement(id, reason, links)` | §14.4 |

The read tools gain these fields:

- `kg_node` returns `requirements`: the requirements the node serves, with link kind and
  state.
- `kg_search` returns a `requirements` list beside its node results, from `requirement_fts`.
- `kg_stats` returns `requirements`: counts by status, origin and link state; the number of
  nodes that serve a requirement; and the number of nodes whose files changed since the
  graph was built and that serve none.
- `kg_validate` returns `requirement_issues`. Each issue has a `severity`. A `broken` link is an
  `error` and counts against `ok`; every other state is a `warning`, which is advice.

### 14.8 Hooks

The hooks report and never block on requirements:

- **SessionStart** adds one line when the graph has suspect links:
  `N requirement links are suspect; kg_requirement shows them`.
- **The commit-time check** lists the requirements whose linked nodes anchor a staged file.
- **pre-push** prints the suspect count. The push gate (§0) stays on drifted mapped files only.

The hooks count only links whose node is in this graph (`node_id` links) and never open a peer
graph. `kg_requirement` and `kg_stats` also report `target` links.

### 14.9 Authoring JSON

The export carries a top-level `requirements` array:

```json
"requirements": [
  {"id": "RULE-66", "title": "Recovery keeps the app's data in every path",
   "requirement": "A run or replay that has lost its place returns by Back, ...",
   "acceptance": "test_pathreplay.py::test_a_relaunch_keeps_the_apps_data_...",
   "why": "", "status": "partial", "gap": "...", "origin": "stated",
   "section": "Recovery",
   "links": [
     {"kind": "implemented-by", "node": "replay_recover",
      "fingerprint": null, "cleared_reason": ""},
     {"kind": "tested-by",
      "target": "../../cartographer/knowledge/code_graph.db#tests_pathreplay"}
   ]}
]
```

A link carries `node` or `target`, never both. `fingerprint` and `cleared_reason` round-trip
unchanged.

### 14.10 Schema v5

These tables move `schema_version` from 4 to 5, for the reason §13 gives: a v4 server cannot
see the rows, so its next export → build would drop them. A v5 server refuses nothing older. A
v3 or v4 graph has no `requirement` table, the reader probes for it, and the graph opens and
behaves as it did. A graph becomes v5 through `kg_cli.py upgrade`, any export → build, or the
first requirement or known issue written with a write tool.

## 15. `known_issue` — a defect the code has today

A known issue records a defect or limitation that the code has today, anchored to the node
where it lives. It tells the next agent not to rediscover the defect and not to build on the
broken behaviour. Delete the row when the fix lands.

```sql
CREATE TABLE known_issue (
    id          TEXT PRIMARY KEY,
    node_id     TEXT NOT NULL REFERENCES node(id) ON DELETE RESTRICT,
    symptom     TEXT NOT NULL,
    workaround  TEXT NOT NULL DEFAULT '',
    url         TEXT NOT NULL DEFAULT '',
    fingerprint TEXT,
    checked_reason TEXT NOT NULL DEFAULT '',
    CHECK (id <> '' AND id NOT GLOB '*[^A-Za-z0-9_.-]*'),
    CHECK (symptom <> ''),
    CHECK (fingerprint IS NULL
           OR (length(fingerprint) = 64 AND fingerprint NOT GLOB '*[^0-9a-f]*')),
    CHECK (fingerprint IS NULL OR checked_reason <> '')
) WITHOUT ROWID;
CREATE INDEX known_issue_node ON known_issue(node_id);
```

| column | meaning |
|---|---|
| `symptom` | What goes wrong, observably. The cleaner (§5.1) runs on it. |
| `workaround` | Optional. How callers avoid the defect today. |
| `url` | Optional. The issue in a tracker. The only place a ticket appears. It is not fetched. |
| `fingerprint` | The digests of the node's anchored files when someone last checked that the defect still exists, computed as in §14.3 input 2. |

`ON DELETE RESTRICT` blocks deleting a node that carries a known issue. Delete or move the issue
in the same change.

A known issue reports one of four states:

| state | meaning |
|---|---|
| `unchecked` | No fingerprint yet: nobody has confirmed that the defect exists. |
| `checked` | The stored fingerprint equals the current one. |
| `recheck` | The node's files changed since the fingerprint: the change may have fixed the defect. |
| `unverifiable` | The issue has a fingerprint, but its node or one of the node's source files is not in reach. |

`kg_confirm_known_issue(id, reason)` records that the defect still exists. Moving an issue to
another node clears its fingerprint and `checked_reason`, so it reads `unchecked` there. A fixed
defect is deleted with `kg_delete_known_issue`. No known-issue state counts against `ok`.

Tools: `kg_node` and `kg_find_by_path` return `known_issues`; `kg_known_issues(node_or_path)`
lists them; `kg_stats` counts them by state; `kg_upsert_known_issue`, `kg_delete_known_issue`
and `kg_confirm_known_issue` write them. The authoring JSON carries a top-level
`known_issues` array with the columns above, keyed by `node`.
