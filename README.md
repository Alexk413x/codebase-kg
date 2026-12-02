# codebase-kg

A Claude Code plugin that **builds, maintains, and serves a per-repo code graph** — a structured,
source-derived map of any codebase so an agent can orient and find code *without re-deriving the map
every session*.

- **Fast at any size.** The graph is a committed SQLite file. Opening it is ~1 ms whether it holds
  175 nodes or 100,000; search runs through a persisted FTS5 index.
- **Correct by construction.** Dangling edges, duplicate ids, inconsistent parity and line-number
  anchors aren't reported after the fact — the store refuses to contain them.
- **Language-agnostic.** Node `kind` is free text, source reading is agent-driven, all per-repo
  specifics live in config. No language is hardcoded anywhere — not even in "which files are source",
  which is derived from the extensions the graph already anchors on.
- **Symbol-anchored.** Nodes point at `path#Symbol`, never line numbers — so the map doesn't rot on
  every edit.
- **Cross-codebase parity.** A node can link directly to its counterpart in *another* repo's graph,
  carrying a parity status + one-line divergence — so "find all feature gaps between the iOS app and
  its Android port" is a query across two graphs, not a hand-maintained file.
- **Advisory, with one gate.** Drift and validation surface as advice; they never gate a build or a
  tool, and never a commit. The push hook blocks on exactly one thing: any mapped file that has
  drifted, including files the push touches. Zero in a repo that is kept current, and releasable
  with an acknowledgement that names the count.

The node map is **descriptive** (a mirror of current code), **source-derived** (never ticket- or
history-derived), and **point-don't-copy** (references symbols, never pastes code). Optional
[requirements and known issues](#requirements-and-known-issues) record what the code must do and
the defects it has. The graph is a tool that reflects code state to reduce search cost. Nothing more.

## Install

```sh
claude plugin marketplace add Alexk413x/marketplace
claude plugin install codebase-kg@alexk413x
```

For **GitHub Copilot CLI**, use the separate [Copilot setup](copilot/README.md).
It adds a stdio transport configuration and hook adapter without changing the
Claude Code or Codex setup.

For **Antigravity CLI** (`agy`), use the separate [Antigravity setup](antigravity/README.md).
It adds a manifest, a root `hooks.json` and a hook adapter. You add the stdio MCP server with
`agy mcp add`.

### Windows: use WSL 2

The plugin runs on Windows, macOS and Linux. On Windows, run it inside
[WSL 2](https://learn.microsoft.com/windows/wsl/install): Git and file operations are faster on the
Linux file system than on a Windows drive.

1. Install WSL 2 with a Linux distribution: in PowerShell, run `wsl --install`.
2. Inside the distribution, install Claude Code and this plugin.
3. Clone each project under your Linux home folder, for example `~/projects/my-repo`. Start
   Claude Code from that folder.

Keep a project and the tools that work on it on the same system. A project on a Windows drive
(`/mnt/c/...`) opened from WSL is slower than either system alone, because every file operation
crosses between the two.

To use the plugin on Windows and in WSL on one machine, give the two different ports. WSL 2
shares its localhost ports with Windows, so a server that starts in WSL also answers on Windows
at the same port. A Windows session cannot use that server: it has no access to the server's
token and the server cannot open Windows paths. The session prints one line that says so, and
the codebase-kg tools stay off in it. Set the plugin setting `server_port` to a port that no other
program uses, such as 47921, on one of the two systems. A server that starts on Windows first is
not reachable from WSL, so the two then run side by side.

A session on Windows outside WSL prints one line that names this section, once per machine. A
session in WSL with the project on a Windows drive prints one line, once per project. Both appear
only in a repo that has a graph. To turn them off for a clone, set `platform_hint: off` in
`.claude/codebase-kg.local.md`. To turn them off for the machine, set the environment variable
`CODEBASE_KG_PLATFORM_HINT=off`.

## How it works

Each repo gets a committed `knowledge/code_graph.db`. A node is a row:

| field | example |
|---|---|
| `id` | `feed_ranker` |
| `kind` | `Domain (pure)` |
| `description` | Ranks the feed by freshness, breaking flag and normalized source/category weight. |
| `anchors` | `domain/FeedRanker.kt#FeedRanker`, `domain/FeedRanker.kt#ExploreExploitBalancer` |
| `edges` | `feed_view_model`, `reading_event_entity` |

For a paired codebase the node also carries `parity` / `counterpart` / `divergence`, linking it to
the peer repo's graph. See **[`SCHEMA.md`](SCHEMA.md)** for the full spec and
**[`docs/examples/EXAMPLE_GRAPH.json`](https://github.com/Alexk413x/codebase-kg/blob/main/docs/examples/EXAMPLE_GRAPH.json)**
for a worked iOS↔Android slice.

**`description` is one short line — what it is and what it does.** It carries no ticket ids, no
dates and no account of what changed; that content duplicates git and is the whole reason the
previous Markdown format needed constant tending. The builder rejects all three. Dates and change
narrative inside a backtick code span are not checked, because a code span names a file, test or symbol.

### Requirements and known issues

A **requirement** states what the code must do and how to prove it. Its links name the nodes that
implement it (`implemented-by`) and the nodes that test it (`tested-by`). After you check the code,
`kg_confirm_requirement` stores a fingerprint on each link you confirm. A confirmed link reads
`suspect` once the requirement or acceptance text, or a file of the linked node, changes.

A **known issue** records a defect the code has today, on the node where it lives. After
`kg_confirm_known_issue`, the issue reads `recheck` once a file of that node changes.

Both are optional, and no hook blocks on them. See [`SCHEMA.md`](SCHEMA.md) §14 and §15 for the
tables, states and rules.

### Authoring

Two ways in, and the size of the change picks between them.

**Targeted edits — the write tools.** One node's description, an anchor that moved, a link into
another graph. Each call is atomic, is validated against the whole graph before it lands, and
reports every field it changed, before and after.

**Bulk work — the round trip.** A parity sweep, a restructuring, anything where reading the diff
before applying it is the point. The artifact is a database, so it is authored through JSON. The
CLIs run through a stdlib runner beside the MCP launcher, from any repo; `<plugin>` is the plugin
folder, which skills name as `${CLAUDE_PLUGIN_ROOT}`:

```sh
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" export -o .kg-export.json      # existing graph → JSON
#   … edit …
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" build .kg-export.json -o knowledge/code_graph.db
rm .kg-export.json                                   # a snapshot, not a source
```

The round trip is lossless — building an unedited export is byte-identical — so anything in the git
diff is a change you actually made. The builder validates before writing and, if a node breaks a
rule, names it and writes nothing.

`/codebase-kg:build` and `/codebase-kg:refresh` drive this for you.

## The tools

Twenty-three MCP tools over the graph — eleven queries and twelve targeted writes. Three more read
tools run from the CLI only, so their definitions cost no context in a session that does not use them.

| query | answers |
|---|---|
| `kg_search` | "where is bookmark persistence?" — ranked FTS5 search over ids, kinds, descriptions and anchors |
| `kg_node` | the full record for one id, plus who points at it |
| `kg_find_by_path` | "I have this file open — what is it, and what connects to it?" |
| `kg_neighborhood` | everything within N hops, following edges either way |
| `kg_find_by_kind` | every `ViewModel` / `Service` / `@Entity` |
| `kg_find_by_link` | which code node(s) point at a node in another committed graph |
| `kg_find_by_reference` | "this SDK page moved — which code relies on it?" — nodes by the documentation they cite |
| `kg_requirement` | one requirement, each link with its state, and the nearest similar requirements |
| `kg_requirements_for` | "what must this code do?" — the requirements a node or file serves, from this graph and its peers |
| `kg_overlaps` | requirements that read alike (`threshold`, default 0.4), and unconnected nodes that implement the same one |
| `kg_known_issues` | the recorded defects and their states, for all of the graph or one node or file |

| CLI only | answers |
|---|---|
| `kg_parity_gaps` | the cross-codebase gap report, as a query |
| `kg_stats` | cold-start orientation: counts, kinds, sections, isolated nodes, and the repo-wide staleness total — how much of this map is out of date, and which nodes |
| `kg_validate` | advisory drift check against real source: anchors that no longer resolve, declared coverage gaps, and files edited since the graph was built |

Run a CLI-only tool with `query`, which prints the same JSON the tool returned over MCP. Arguments
go in one JSON object with the tool's parameter names. To read the object from stdin, pass `-` as the
argument. Without `-`, `query` never reads stdin.

```bash
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" query kg_stats
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" query kg_validate '{"limit": 200}'
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" query kg_parity_gaps '{"status": "divergent"}'
```

The skills that use them (`validate`, `audit`, `build`, `refresh`, `link`, `query`) allow this
command, so they need no extra permission.

These read tools also return requirement and known-issue fields:

- `kg_node`: `requirements`, with each link's `kind` and `state`, and `known_issues`.
- `kg_search`: `requirements` that match the query, beside the node results.
- `kg_find_by_path`: one `requirements` list for the matched nodes, and `known_issues` on each node.
- `kg_stats`: `requirements`, with counts by status, origin and link state, `nodes_serving`,
  `changed_nodes_serving_none`, and `known_issues` counts by state.
- `kg_validate`: `requirement_issues`, which lists each link in this graph that is not `confirmed`.
  Only a `broken` link counts against `ok`.

| write | does |
|---|---|
| `kg_upsert_node(nodes)` | creates or updates node(s); only the fields you supply change; an unknown key is refused with a did-you-mean hint |
| `kg_delete_node(ids, dry_run=true, cascade_inbound=false)` | previews the blast radius, then deletes; a requirement link or known issue on a node blocks the delete, even with `cascade_inbound` |
| `kg_add_link(node_id, target, kind)` | points a node at a node in another committed graph; refuses a target that is an absolute path |
| `kg_remove_link(node_id, target)` | drops one such pointer |
| `kg_add_reference(node_id, url, kind, title, path, symbol)` | records where a fact the node depends on is documented |
| `kg_remove_reference(node_id, url, path, symbol)` | drops a node's reference(s) to a url |
| `kg_upsert_requirement(requirements)` | creates or updates requirement(s); only the fields you supply change; `links` replaces the whole list; returns similar requirements |
| `kg_delete_requirement(ids, dry_run=true)` | previews, then deletes requirements and their links; the linked nodes stay |
| `kg_confirm_requirement(id, reason, links)` | records your evidence that the linked code meets the requirement; omit `links` to confirm every link |
| `kg_upsert_known_issue(known_issues)` | creates or updates known issue(s); only the fields you supply change |
| `kg_delete_known_issue(ids, dry_run=true)` | previews, then deletes known issues, such as fixed ones |
| `kg_confirm_known_issue(id, reason)` | records that a defect still exists, which clears `recheck` |

A write runs against a private copy of the file, inside one transaction, and the copy replaces the
original only after `kg_validate` confirms it introduced no new finding. So a rejected edit leaves
the committed graph **byte-identical** — not rolled back, never opened for writing. An accepted
edit is rewritten through the same build as `export` → `build`, so the file it leaves is byte-identical
to a rebuild of its own content, and a git diff shows only what the edit changed.

## The server

One server process per machine and build serves every session. Claude Code and Codex reach it over
HTTP at `http://127.0.0.1:47821/mcp`; other stdio clients, and Codex when you choose the fallback,
launch `mcp/launch/kg-shim`, which relays stdio to the same process over a loopback socket. The server
imports only the Python standard library: it runs on your Python 3.9 or later with no venv, starts
in about 0.2 s and holds about 25 MB while idle.

- **Starting it.** A `SessionStart` hook starts the server when nothing answers `GET /health` on the
  port, and waits up to 8 s. Claude Code retries the connection for about 7 s after a session starts,
  then gives up for that session. On Windows the hook starts the server outside the host's job object
  when WMI allows it, so the host cannot end the server with the session. To start the server by hand,
  run `kg_cli.py server start`. It waits up to 15 s for the server to answer.
- **Which shell.** Claude Code runs the hook commands and the headers helper in `sh`, Git Bash or, on
  Windows without Git Bash, PowerShell. One command works in all of them; see "How a hook starts" in
  [hooks/README.md](hooks/README.md).
- **Which repo.** The server asks Claude Code for the session's roots on the first tool call and
  resolves the graph from the first root, as a shim resolves it from its cwd. `CODEBASE_KG_PATH`
  still names a graph explicitly. Codex opens with a classic `initialize` and cannot answer a roots
  request over stateless HTTP, so its headers helper sends the folder it runs in, which is the
  session's folder, as `X-Codebase-KG-Cwd`. A call that carries no folder, or whose roots include no
  local folder, gets a tool error that tells the client to send `X-Codebase-KG-Cwd`.
- **Codex.** Codex starts no MCP server a plugin declares, so you paste one table into
  `~/.codex/config.toml`. Run `uv run --no-project --quiet mcp/launch/kg_cli.py codex-config` and
  paste the output, then restart Codex. The table sets `url` to the HTTP server and
  `http_headers_helper` to `kg_headers.py` with `--port`, `--cwd` and `--start` as literal
  arguments, because Codex gives the helper no environment and expands no variable in the command.
  The helper prints the bearer token and starts the server when nothing serves the port. Add
  `--port N` or `--home DIR` to `codex-config` to print a table for another port or cache folder.
  The path in the table holds the plugin version. You paste the table once: after an update, the
  Codex SessionStart hook moves the path, and a codebase-kg `CLAUDE_PLUGIN_ROOT` set as below, to
  the new plugin folder and prints one line. It moves a path only when its folder is missing or
  holds an older release.
  **Trust the hooks in Codex, after the install and after every update.** Codex runs a plugin's hooks
  only after you reviewed them: run `/hooks` in Codex, or choose "Trust all and continue" on the
  "Hooks need review" start screen. Codex's trust covers every file in the plugin, so each update
  asks again. Until you do, Codex skips the hooks without a message: no search gate, no push gate, no
  session notice, and no move of the config paths after an update. The git pre-push hook still blocks
  a stale push, and the graph tools still work. The gates in Codex also fail open: Codex runs the
  command when a hook fails or times out. `codex-config` ends with a line that says whether
  Codex trusts the hooks; it asks Codex itself and writes nothing. If
  the HTTP table does not work on your machine, run `codex-config --stdio` and paste that table
  instead: it starts one small relay process per session and needs no HTTP server or `py`.
  Codex sets `CLAUDE_PLUGIN_ROOT` for plugin hooks but not for the commands an agent runs, and the
  skills call their scripts through it. To set it, add this to `~/.codex/config.toml`, with the path to
  the plugin folder:

  ```toml
  [shell_environment_policy]
  inherit = "core"

  [shell_environment_policy.set]
  CLAUDE_PLUGIN_ROOT = '/absolute/path/to/codebase-kg'
  ```

  `.codex/config.toml.example` in the plugin folder holds this same table, to copy to a gitignored
  `.codex/config.toml` when you work on the plugin itself.
- **Port.** The plugin setting `server_port` (default 47821) moves it. When another program holds
  the port, the hook prints one line naming the setting. It prints the same kind of line when a
  codebase-kg server holds the port that this session cannot use, such as one that runs in WSL
  (see Windows: use WSL 2). A release or an installed copy of a higher
  version takes the port from an older server; at the same version the running server stays. A
  development copy (a checkout, a worktree, a scratch copy) never takes the port from another copy:
  its session uses the server that holds it and says so in one line. The rule is in `mcp/README.md`,
  "Which build holds the HTTP port".
- **Security.** The server binds `127.0.0.1` only, refuses any `Host` but its own loopback address
  and any foreign `Origin`, and needs a bearer token that only your user account can read. The
  `headersHelper` (`mcp/launch/kg_headers.py`) sends that token only after the server on the port
  proves, through its state file, to be yours.
- **Lifetime.** The `SessionStart` hook registers each Claude Code session with its process id, and
  the server drops a session whose process has exited. A server that has seen a registered session exits after 300 s
  (`CODEBASE_KG_SESSION_GRACE`) with no live session and no use, so a session that starts within that
  time keeps it. A server that has seen none exits after 8 hours with no request if it holds the HTTP
  port, and after 10 minutes with no connection if it serves only shims.
- **Log.** The server writes `server-<build>.log` in the cache folder. It records the pid that started
  the server, each signal the server receives, a heartbeat line every 10 minutes, a Python traceback
  on a fatal error and a `process exiting` line when the process ends.
- **Workers.** The server runs each tool call on a worker process: a plain Python interpreter of
  about 21-24 MB. A call that finds no idle worker starts one, up to the `max_workers` setting
  (default 8); later calls wait for a free one. A worker exits after 60 s with no call, so an idle
  server holds only its own process. A worker that crashes, or takes longer than 60 s
  (`CODEBASE_KG_CALL_TIMEOUT`), fails that call alone, and the next call starts a fresh one. Writes
  to one graph run one at a time. `max_workers` 0 runs every call in the server process.

### Changing `max_workers`

`max_workers` has no upper limit. Raise it when many agents query at once on a machine with spare
cores and memory; lower it, or set 0, on a machine short of memory.

1. Set the value with `/plugin configure codebase-kg`, the plugin's row in `/config`, or
   `claude plugin configure`.
2. Stop the running server. It reads the setting only when it starts:

   ```sh
   uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" server stop
   ```

   `kg_cli.py server status` shows the server's pid and the `max_workers` it runs.
3. Restart Claude Code. The `SessionStart` hook starts a new server with the new value. Sessions that
   stay open reach the new server without reconnecting.

`CODEBASE_KG_MAX_WORKERS` overrides the setting. A server that a stdio shim starts, rather than the
hook, does not see the plugin setting and uses `CODEBASE_KG_MAX_WORKERS`, else 8.

## Migrating from `KNOWLEDGE_GRAPH.md`

Once per repo:

```sh
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" migrate knowledge/KNOWLEDGE_GRAPH.md
```

It converts rather than regenerates: ids, kinds, anchors, edges and parity survive verbatim. It
scrubs ticket refs, dates and change narrative out of the summaries, drops any dangling edges and
reports everything it changed. The markdown file stays untouched. Add `--dry-run` to see the report
without writing the graph. When the output file exists, `migrate` stops; pass `--force` to
overwrite it or `-o` to write elsewhere. See
[`docs/MIGRATION.md`](https://github.com/Alexk413x/codebase-kg/blob/main/docs/MIGRATION.md) for the
report and the steps after it.

Add `*.db binary diff=codegraph` and `code_graph.db binary diff=codegraph` to the repo's
`.gitattributes` and commit the result. A repo with other `.db` files names the graph path instead:
`knowledge/code_graph.db binary diff=codegraph`. Then run `/codebase-kg:setup`. It wires the staleness
checks and the textconv driver that shows the graph as a readable diff in review. See
[`docs/REVIEW.md`](https://github.com/Alexk413x/codebase-kg/blob/main/docs/REVIEW.md) for diffs and
merges.

### Already on a `code_graph.db`?

A graph built before schema v3 has no declared coverage and no source baselines, so it cannot report
a file type it never mapped or a description whose code moved underneath it. Upgrade in place:

```sh
uv run --no-project --quiet "<plugin>/mcp/launch/kg_cli.py" upgrade --covers 'app/src/**/*.kt' --covers '**/*.gradle.kts'
```

Every node, anchor and edge is preserved verbatim. The upgrade writes schema v5, which holds
requirements and known issues ([`SCHEMA.md`](SCHEMA.md) §14.10).
`upgrade` refuses a graph with a newer schema than the plugin writes.

A graph built before self-edges were allowed rejects a node that points at itself. Rebuild it with
`kg_cli.py upgrade --force` to accept one.

## Layout

```
codebase-kg/
├── .claude-plugin/
│   └── plugin.json           # plugin manifest (name: codebase-kg)
├── .antigravity-plugin/
│   └── plugin.json           # Antigravity CLI manifest; agy reads hooks.json beside this folder
├── .codex-plugin/
│   └── plugin.json           # Codex manifest; names hooks/codex-hooks.json
├── .codex/
│   └── config.toml.example   # a Codex config table to copy from
├── .github/
│   ├── plugin/plugin.json    # GitHub Copilot CLI manifest; names hooks/copilot-hooks.json
│   └── workflows/release.yml # release automation
├── antigravity/              # Antigravity CLI setup notes (README.md)
├── copilot/                  # Copilot CLI setup notes (README.md)
├── hooks.json                # Antigravity CLI hooks (agy reads only a hooks.json at the plugin root)
├── evals/                    # eval cases for the skills (build, query, refresh, validate triggers), with fixtures and mocks
├── SCHEMA.md                 # ← the spec: node shape, anchors, parity, the description contract
├── README.md
├── CHANGELOG.md
├── LICENSE
├── docs/                     # development branch only; the release branch omits it
│   ├── DESIGN.md             # locked design decisions, genericity rules, principles
│   ├── MIGRATION.md          # moving a repo from KNOWLEDGE_GRAPH.md to code_graph.db
│   ├── REVIEW.md             # reviewing and merging a committed code_graph.db
│   ├── RELEASING.md          # release checklist — the tag is load-bearing, not bookkeeping
│   └── examples/EXAMPLE_GRAPH.json
├── templates/
│   ├── code_graph.template.json
│   └── codebase-kg.local.md.example
├── skills/                   # query / build / refresh / audit / link / validate, and setup
├── mcp/
│   ├── src/codebase_kg/      # the server and the CLIs (module map in mcp/README.md)
│   ├── launch/               # kg_cli.py (CLI runner), kg-shim and kg-shim.cmd (stdio relay), kg-hooks and kg-hooks.cmd (hook relay), kg_headers.py (HTTP headers helper), kg_copilot.py (Copilot CLI stdio configuration printer), run/ (one launcher per hook script and for kg_headers.py)
│   └── claude.mcp.json       # registers the HTTP endpoint, with kg_headers.py as the headersHelper, and the hook relay
├── hooks/                    # Claude Code, Codex, Copilot CLI and Antigravity CLI hooks: the search gate, the push gate, the unwired-clone notice, the server start
└── git-hooks/                # advisory pre-commit + pre-push staleness checks and install.sh, vendored into any repo (stdlib-only)
```

## Making the graph get used

A map nobody opens is worth nothing. Left alone, an agent reaches for `Grep` and re-derives the map
it already has — slower, and blind to the components a search string does not appear in.

The **search gate** (`hooks/kg_search_gate.py`, a `PreToolUse` hook) fixes that. In any repo that has
a `knowledge/code_graph.db`, a `Grep`, `Glob`, or shell `grep`/`rg`/`git grep`/`find -name` aimed at mapped code
is denied with the instruction to query the graph first. The gate reads the graph's
`covers` patterns to decide what counts as mapped code. A codebase-kg query clears the next
`gate_credit` searches (default 3); when that credit runs out, the gate denies again. A search that
names its files is never gated, and neither is a search of a folder the graph maps no code in. Inside a subagent, the gate adds the instruction to the
subagent's context instead of denying.

No search is ever permanently blocked: if the graph does not cover what you need, run the same
search again and it goes through, however you reword the command. When the gate would deny a search
and nothing answers as codebase-kg on the server port, it allows the search and says so once per
session. The message names `kg_cli.py server start`.

It ships with the plugin, so there is nothing to install — it activates in every repo that has a
graph, and stays silent in every repo that does not.
`search_gate: warn` in `.claude/codebase-kg.local.md` downgrades it to a message, and
`search_gate: off` disables it.

The `query` skill (`/codebase-kg:query`) is the workflow it hands off to: `kg_search` to locate,
`kg_neighborhood` to expand, then read the anchored files.

The division of labor it enforces: **the graph is authoritative for where code lives; the source is
authoritative for what it does now.** The graph is a committed snapshot, so orient with it, then read
the anchored files to confirm behavior.

### Sessions started with `--strict-mcp-config`

A Claude Code session started with `--strict-mcp-config` must pass the plugin's hook relay itself, or
it runs without gates and shows a failure notice for every hook call. Print the config to pass with
`kg_cli.py strict-mcp-config [--port N]` (`hooks/README.md`, "Sessions started with --strict-mcp-config").

## Keeping the graph in sync with commits

Three advisory layers, all pointing at the same fix (`/codebase-kg:refresh`):

- **Commit check** (Claude Code; a hook that asks the codebase-kg server after a commit): lists the
  committed files the graph does not describe to the agent, which then refreshes the graph and
  commits it before pushing.
- **Push gate for agents** (`hooks/kg_push_gate.py`, a `PreToolUse` hook on Bash): when an agent runs
  `git push` (also `git -C <dir> push`, chained, or env-prefixed) while any mapped file is stale
  against `HEAD`, the hook denies the call. The reason lists the stale files and tells the agent to run
  `/codebase-kg:refresh`, commit the graph and push again, without asking you. An agent cannot skip
  the check on its own in Claude Code: a push prefixed with `SKIP_KG=1` or a matching
  `KG_STALE_ACK=<n>` makes Claude Code ask you, in a permission prompt that lists the stale files, and
  a session with no user is refused. In Codex, Copilot CLI and Antigravity CLI those prefixes pass. A push that only deletes
  refs passes. `--no-verify` does not, because it skips git hooks and not this one. The hook fails
  open on any error. It uses the pre-push hook's
  comparison, so both agree on what is stale.
- **Commit/push checks** (`git-hooks/`): installed per-repo via `/codebase-kg:setup`. They compare
  the change set against the graph and report three kinds of drift: source no node covers, deleted
  files the graph still anchors on, and mapped files whose contents no longer match the digest
  recorded when the graph was built. That third one is the one that catches ordinary work — a change
  set is mostly modifications, and a check that reads only additions and deletions is silent through
  most of the drift. Both also report the **repo-wide** total, which no change set can see: a file
  that drifts and is never re-derived is named once and then never again. Commit-time gives that
  total one line and never blocks; push-time blocks on every stale mapped file
  (`KG_STALE_ACK=<n>`, `SKIP_KG=1` or `--no-verify` to get past it) and passes a push that only
  deletes refs. A file git renames counts as a deletion of its old path. The block tells you to run
  `/codebase-kg:refresh`, commit the graph and push again. They're stdlib-only and vendored into the
  repo, so they run for every clone and CI.

Hooks also report [requirements](#requirements-and-known-issues). The commit check and the git
pre-commit hook list the requirements that the committed or staged files serve. The git pre-push hook
and the `SessionStart` hook print the number of suspect links. These reports cover only links to nodes
in the same graph, and none of them blocks.

### One command per clone

`core.hooksPath` and the `diff.codegraph.*` settings live in `.git/config`, and **git never clones
`.git/config`** — deliberately, so that cloning a repo cannot make it execute code. So a repo can
commit the checkers, the wrappers and the `.gitattributes` line and still hand every fresh checkout
inert hooks and `Binary files differ`, with no error anywhere to say so.

`/codebase-kg:setup` therefore vendors `git-hooks/install.sh` into the repo alongside the checkers.
Everyone who clones runs it once, from the hooks folder `/codebase-kg:setup` chose (`.githooks` by
default):

```sh
sh .githooks/install.sh
```

Plain git, POSIX sh and `uv` — no Claude Code, no plugin install. Idempotent. It sets
`core.hooksPath`, fixes the exec bits, registers the textconv driver against a **tag-pinned** remote
(never a local plugin-cache path, which resolves on one machine and breaks on the next update), and
then probes the driver against the real graph rather than trusting the value it just wrote.

The plugin's `SessionStart` hook prints one line in a clone that has not run it. It does not wire
the clone — a plugin the user installed may suggest, but wiring `core.hooksPath` for them would
route around the protection git is providing. In a clone that is wired, the hook keeps the driver
current: after a plugin update it moves the release the driver pins to the installed one, once that
tag is published, and prints one line. A plugin update needs no re-run of `/codebase-kg:setup`.

Neither checks a date. An earlier version blocked pushes when the graph's `refreshed:` header wasn't
today; that measured whether someone edited the file, not whether the nodes matched the code — and
it went wrong in practice. See
[`docs/DESIGN.md`](https://github.com/Alexk413x/codebase-kg/blob/main/docs/DESIGN.md).

Because refresh reads the peer graph, two linked repos stay **eventually consistent**: each side
reconciles parity when *it* commits, so you only ever manage one repo's commit at a time.

## Privacy

The plugin collects nothing and has no telemetry. The graph is a file in your repo, and the MCP
server listens on `127.0.0.1` only, behind a token kept in your user cache folder.

It contacts the network in two cases, both to the plugin's own GitHub repository:

- Git runs the graph diff driver through `uvx`, which downloads the pinned codebase-kg release the
  first time and then uses its cache.
- After a plugin update, the SessionStart hook runs one `git ls-remote` to confirm that the new
  release tag is published before it moves the diff driver's pin.

Neither sends your code or your graph anywhere.

## License

Free to use, including at work, and free to fork and share. You may not sell it, a fork
of it, or paid setup or hosting of it, and you may not use it for fraud or scams. See
[LICENSE](LICENSE) for the full terms.
