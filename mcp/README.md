# codebase-kg MCP server

A local MCP server over one repo's committed `knowledge/code_graph.db` (see
[`../SCHEMA.md`](../SCHEMA.md)), exposing **eleven typed queries and twelve targeted writes** — so an
agent answers "where does X live / what depends on it / what diverges from the peer" in one tool
call instead of re-grepping every session, and fixes one wrong description without regenerating the
whole artifact.

The server and everything it imports are **stdlib only**: it runs on the base Python 3.9 or later,
with no venv. The tool definitions are fastmcp registrations in `server.py`, a dev-only module;
`scripts/gen_catalog.py` turns them into `src/codebase_kg/catalog.json`, which the server serves.

## Queries

| Tool | Returns |
|---|---|
| `kg_search(query, kind?)` | Ranked FTS5 search over id / kind / description / anchors. CamelCase identifiers match in split form ("video playback" finds `VideoPlaybackService`). Capped at 10. A `requirements` list (`id`, `title`, `status`, `score`), also capped at 10, holds the matching requirements; `kind` does not filter it. |
| `kg_node(id)` | One full node — anchors, description, edges, parity, counterpart, divergence, inbound edges. `requirements` lists what the node serves (`id`, `title`, `status`, `kind` of link, `state`, and `graph`: `.` or a peer's path), and `known_issues` its defects (`id`, `symptom`, `workaround`, `url`, `state`). `warnings` names what was wrong with each skipped peer. `did_you_mean` on miss. |
| `kg_find_by_path(path)` | **Reverse lookup**: which node(s) own a source file, and what connects to them. Accepts a repo-relative path or a bare filename. Each node has its `known_issues`; a top-level `requirements` list covers the nodes returned (the `kg_node` fields plus `node`), with `warnings` for skipped peers. |
| `kg_neighborhood(id, depth=1)` | A node + everything within 1–3 hops, following edges either way, with hop counts. |
| `kg_find_by_kind(kind)` | All nodes whose free-text `kind` matches (substring). |
| `kg_find_by_link(target)` | **Reverse lookup across graphs**: which code node(s) point at a node in another committed graph in this repo. |
| `kg_find_by_reference(query?, kind?)` | **Reverse lookup by documentation**: which node(s) cite a URL or title matching `query`, with the `path` / `symbol` each citation narrows to. |
| `kg_requirement(id)` | One `requirement` with its text and `state`; its `links` (`kind`, `node` or `target`, `state`, `cleared_reason`, `confirmed`, and the linked node's `description`); up to 5 `similar` requirements; and `warnings`. An unknown id returns `found: false`, `error` and `similar`. |
| `kg_requirements_for(node_or_path)` | The requirements that a node, or the nodes anchoring a file, serve, from this graph and its peers: `node_ids`, `requirements` (`id`, `title`, `status`, `origin`, `kind`, `node`, `state`, `graph`) and `warnings`. A node id wins over a path. |
| `kg_overlaps(threshold=0.4)` | `requirement_pairs` (`a`, `b`, `score`) at or above `threshold`, from 0 to 1, and `duplicate_implementations` (`req_id`, `a`, `b`): two nodes with no edge between them that both implement one requirement. A threshold outside the range returns `error`. |
| `kg_known_issues(node_or_path?)` | `known_issues` for a node or file, or all of them: `id`, `node`, `symptom`, `workaround`, `url`, `state`, `checked_reason`. |

## CLI-only queries

These run through `launch/kg_cli.py query <tool> [json-args | -]` and are not in the MCP catalog. The
CLI prints the same JSON, from the same functions in `tools.py` (dispatched by `query.TOOLS`). `query`
reads the arguments from stdin only when the argument is `-`; otherwise it never reads stdin.

| Tool | Returns |
|---|---|
| `kg_parity_gaps(status?)` | Nodes flagged `divergent` / `<codebase>-only` — the gap report as a query. |
| `kg_stats()` | Counts by kind / section / parity, edge and anchor totals, isolated nodes, `generated` date, and `staleness` — the repo-wide count of mapped files that no longer match what the graph was built against, with the nodes that describe them. `requirements` holds `total`, `by_status`, `by_origin`, `by_link_state`, `nodes_serving`, `changed_nodes_serving_none` (drifted nodes that serve no requirement) and `known_issues` (`total`, `by_state`). |
| `kg_validate()` | Advisory drift check against real source: ungreppable anchors, uncovered source files, counterpart problems. `requirement_issues` lists each requirement link of this graph that is not `confirmed` (`req_id`, `kind`, `node` or `target`, `state`, `message`, `severity`); only a `broken` link is an `error` and counts against `ok`, and every other state is a `warning`. It does not report known-issue state. Never blocks. |

## Writes

For **targeted** changes — a handful of nodes, a link. Bulk work stays on the round trip below, and
each tool's description says so, because picking the wrong one is how this surface gets misused.

| Tool | Does |
|---|---|
| `kg_upsert_node(nodes)` | Creates or updates node(s). An unknown key is refused with a did-you-mean hint, and the tool schema sets `additionalProperties` to false. Only the keys supplied change; `null` clears a parity field; `anchors` / `edges` / `external_links` / `references` replace the whole list. A file the node anchors with no baseline gets one; `"rebaseline": true` re-hashes the node's files, which clears them for every node anchored there. |
| `kg_delete_node(ids, dry_run=True, cascade_inbound=False)` | Previews what cascades (anchors, outbound edges, external links, references, baselines of files no other node anchors) and what blocks (`ON DELETE RESTRICT`), then deletes. Inbound edges block unless `cascade_inbound` is true. Requirement links of this graph and known issues on the node always block. |
| `kg_add_link(node_id, target, kind='')` | Points a node at `<db-file>#<node-id>` in another committed graph. Refused if `<db-file>` is absolute, or if the peer graph is present and lacks that node. |
| `kg_remove_link(node_id, target)` | Drops one such pointer; the node is untouched. |
| `kg_add_reference(node_id, url, kind='', title='', path=None, symbol=None)` | Records where a fact the node depends on is documented. `path` / `symbol` must equal one of the node's anchors, or the write is refused. |
| `kg_remove_reference(node_id, url, path=None, symbol=None)` | Drops the node's reference(s) to `url`, or only the one with that narrowing. |
| `kg_upsert_requirement(requirements)` | Creates or updates requirement(s). Keys: `id`, `title`, `requirement`, `acceptance`, `why`, `status`, `gap`, `origin`, `section` and `links` (each a `kind` plus a `node` or a `target`). A new requirement needs `title`, `requirement` and `origin`. Only the keys supplied change; `null` resets an optional one; `links` replaces the whole list, and an unchanged link keeps its fingerprint. Returns the `similar` requirements for each id. |
| `kg_delete_requirement(ids, dry_run=True)` | Previews the requirements and their links, then deletes them. The linked nodes stay. |
| `kg_confirm_requirement(id, reason, links=None)` | Stores the current fingerprint and `reason` on the named links (node ids or targets), or on every link. Returns each link's `state_before` and `state_after`. A link that cannot be fingerprinted keeps its stored values; the call is refused when no selected link can be. |
| `kg_upsert_known_issue(known_issues)` | Creates or updates known issue(s). Keys: `id`, `node`, `symptom`, `workaround` and `url`. A new issue needs `node` and `symptom`. Only the keys supplied change; `null` clears `workaround` and `url`. |
| `kg_delete_known_issue(ids, dry_run=True)` | Previews the known issues, then deletes them. |
| `kg_confirm_known_issue(id, reason)` | Records that the defect still exists: stores `reason` and the fingerprint of the node's files. Returns `state_before` and `state_after`. Refused when those files cannot be fingerprinted. |

Only `kg_confirm_requirement` and `kg_confirm_known_issue` write a fingerprint. An upsert, a build
and an `export` → `build` round trip keep the stored ones.

Three properties, held by `edits.py` and the `edit_*.py` modules behind it:

- **Atomic.** The mutation runs against a private copy of the file inside one transaction, and the
  copy replaces the original only at the very end. A rejected edit leaves the committed graph
  byte-identical — not rolled back, never opened for writing. An accepted edit is rewritten through
  `writer.build`, so it ends in the bytes of a build of the same content at the same schema version.
- **Validated, not merely constrained.** `kg_validate` — the same function `kg_cli.py query kg_validate` calls — runs
  against the copy, and the write is refused if it introduced a finding the graph did not already
  have. The test is *no new findings*, never *clean*: a real graph carries findings, and demanding
  zero would lock the tools out of the graphs that need editing.
- **Reported.** Every call returns the rows it touched, field by field, before and after. That is
  the diff review the export path gave for free.

A node can list itself in `edges`. A graph built before self-edges were allowed refuses one with an
error that names `kg_cli.py upgrade --force`.

## Schema v5

Schema v5 adds the tables `requirement`, `requirement_link`, `requirement_fts` and `known_issue`
([`../SCHEMA.md`](../SCHEMA.md) §14 and §15). Requirements are optional: a graph with none is
complete, and no hook blocks a commit or a push on them.

v3 and v4 graphs open unchanged, and have no requirements or known issues to report. A graph becomes
v5 through any one of these (SCHEMA.md §14.10):

- `kg_cli.py upgrade`
- any `export` → `build`
- the first requirement or known issue written with a write tool

A reference written to a v3 graph moves it to v4, not v5.

## CLIs

Whole-graph writes — migration, and the bulk round trip. `kg_cli.py` runs each module with the plugin's
`src` on the path, so no install or venv is needed:

```sh
kg="<plugin>/mcp/launch/kg_cli.py"
uv run --no-project --quiet "$kg" migrate knowledge/KNOWLEDGE_GRAPH.md   # one-time: markdown → db
uv run --no-project --quiet "$kg" export -o .kg-export.json               # db → JSON
uv run --no-project --quiet "$kg" build .kg-export.json -o knowledge/code_graph.db
rm .kg-export.json                                                        # a snapshot, not a source
```

`migrate` stops when its output file exists. Pass `--force` to overwrite it, or `-o` to write elsewhere.
`upgrade` brings an older graph to the current schema in place; it refuses a graph from a newer schema.

On a graph at the current schema, `export` → `build` with no edits is byte-identical, so a no-op
refresh leaves the git diff empty.

## How it runs

One server process per machine and server build serves every session. A build is the
plugin version plus a short digest of the path, size and mtime of every `*.py` in the server package,
so a dev checkout and an installed copy at the same version never share a server.

**Which build holds the HTTP port** (`shim.replaces`). One port serves every session, so a build that
starts must decide whether it may take the port from the build that holds it:

- A copy that is a release, or that a client installed, replaces a lower version. At the same
  version the running server stays. File times decide nothing.
- A release holds the file `mcp/src/codebase_kg/RELEASE`, which only the release workflow writes.
- An installed copy sits in a client's plugin folder, at the depth that client puts a plugin:
  `<CLAUDE_CONFIG_DIR or ~/.claude>/plugins/cache/<marketplace>/<plugin>/<version>`,
  `<CODEX_HOME or ~/.codex>/plugins/cache/<marketplace>/<plugin>/<version>`,
  `~/.copilot/installed-plugins/<marketplace>/<plugin>` and `~/.gemini/config/plugins/<plugin>`.
  The place counts because a marketplace install can hold the `main` tree, which has no marker.
  Antigravity's folder inside one repository, `<repo>/.agents/plugins/<plugin>`, does not count:
  a copy there replaces a lower version only with the marker.
- A copy replaces the server that runs from its own folder after its files changed.
- Anything else is a development copy: a checkout, a worktree, a scratch copy, the copy
  `claude plugin eval` runs. It never takes the port from another build. Its session uses the server
  that holds the port, and the SessionStart hook says so in one line. `CODEBASE_KG_TAKEOVER=1` lets
  it take the port from any build; give it its own `server_port` instead when you can.
Claude Code reaches it over HTTP, MCP 2026-07-28 (`mcp/claude.mcp.json`, named by `mcpServers` in `.claude-plugin/plugin.json`, and `http_transport.py`). That file names a second server, `codebase-kg-hooks`: a stdio relay with no tools that carries Claude Code's hook calls to the same endpoint and answers them itself when the server gives no answer (`hooks/README.md`, "The hook relay"). The plugin has no root `.mcp.json`: Codex reads that file, and cannot expand `${user_config.server_port}` in its HTTP entry.

Codex reaches the same HTTP endpoint with a table in `~/.codex/config.toml`, which `kg_cli.py codex-config` prints. Codex opens with a classic `initialize` (protocol 2025-06-18), so `http_transport.py` answers a request that carries a classic protocol version, or an `initialize` with no version, through `core.classic`: plain JSON results with no `resultType` or `_meta`, no `Mcp-Session-Id`, and `notifications/initialized` answered with 202. The classic form has no server-to-client channel to ask for roots, so the session's folder comes from the `X-Codebase-KG-Cwd` header, and a `tools/call` without it returns a tool error. Codex runs `mcp/launch/kg_headers.py` once per connection, in the session's folder, with no environment of its own, so every setting is an argument:

| Argument | Effect |
|---|---|
| `--port N` | The port of the server, in place of `CODEBASE_KG_PORT` and `CLAUDE_CODE_MCP_SERVER_URL`. |
| `--home DIR` | The cache folder, in place of `CODEBASE_KG_CACHE_DIR`. |
| `--graph PATH` | The explicit graph, in place of `CODEBASE_KG_PATH`. |
| `--cwd` | Sends the folder the helper runs in as `X-Codebase-KG-Cwd`. |
| `--start` | Starts the server when nothing serves the port, and waits up to 10 s. |

On Windows, Codex runs the helper in a job object that refuses breakaway and kills every descendant when the helper exits, so `--start` starts the server through WMI (`shim.spawn_server_outside_job`), which creates the process outside that job.

Stdio clients, and Codex with `codex-config --stdio`, launch `mcp/launch/kg-shim`, which runs `shim.py` with the system Python:
`python3`, else `python`, on macOS and Linux, and `py -3`, else `python`, on Windows (`kg-shim.cmd`),
where a stock install has no `python3.exe` and both names may be Microsoft Store stubs. The shim is
stdlib only and does three things:

1. It reads `server-<build>.json` from the user cache directory (`%LOCALAPPDATA%\codebase-kg\` on
   Windows, `~/Library/Caches/codebase-kg/` on macOS, `$XDG_CACHE_HOME/codebase-kg/` or
   `~/.cache/codebase-kg/` elsewhere). The file names the port, pid and token of the running server.
2. If no live server answers, it takes a lock file and starts one, detached, as
   `python -I -S -c <entry> <plugin>/mcp/src --serve` (`shim.server_command`). With `uv` installed,
   that Python is the one `uv run --no-project` runs `kg_cli.py` on, so the server and the CLI write
   a graph with the same SQLite and the same bytes. Without `uv`, it is the base interpreter of the
   Python running the shim. It starts in about 0.2 s. The server's log is `server-<build>.log` in
   the same directory.
3. It connects to `127.0.0.1:<port>`, sends a one-line handshake (the token, the build, the session's
   cwd and its explicit graph path), and then relays JSON-RPC unchanged in both directions.

The server listens on loopback only, on a port the OS picks, and refuses a handshake with the wrong
token or build. The state file is readable only by the user. Each connection is its own classic MCP
session (`initialize`, `tools/list`, `tools/call`), served by `tcp_transport.py` from the same
`core.Core` as HTTP. A server without the HTTP port exits after 10 minutes with no connections. One
with it exits after 8 hours with no request and no connection. A server that has seen a registered
session exits earlier: after `CODEBASE_KG_SESSION_GRACE` seconds (default 300) with no live session and
no use. An idle exit removes its state file.

A session never loses its tools. If the shared server cannot be reached within 10 seconds
(`CODEBASE_KG_SHARED_TIMEOUT`), the shim runs a private stdio server for that session instead. A
shim that started the server itself waits up to 25 seconds (`CODEBASE_KG_SPAWN_TIMEOUT`) first,
so a slow start does not make it start a second server.

A session also survives a crashed shared server. The shim records the session's `initialize` request
and `notifications/initialized`, and tracks which requests await a response. If the server hangs up
while the session is open, the shim:

1. Answers each request in flight with a JSON-RPC error that says to retry the call.
2. Reconnects the way it first connected, starting a new server if none answers.
3. Replays `initialize` and `notifications/initialized`, and drops the new server's `initialize`
   result, so the session sees only one.
4. Sends whatever the session wrote while it reconnected.

If no shared server comes back, the rest of the session runs on a private server with the same replay.
When the session closes its stdin, the shim exits and does not reconnect.

### Bridge mode (opt-in)

With `CODEBASE_KG_BRIDGE=1` the shim does not use the TCP relay. It serves the session's stdio from
the shared server's HTTP endpoint (`slipspace/bridge.py`), so every client reaches one dispatcher.

- The bridge always speaks MCP 2026-07-28 to the server. A stdio client that speaks it too passes
  through, and so gets `server/discover` on stdio.
- For a client that opens with `initialize`, the bridge answers `initialize` from `server/discover`,
  absorbs `notifications/initialized`, answers `ping`, and adds the 2026-07-28 envelope to each request.
  A result of type `input_required` becomes a request to the client (`roots/list`,
  `elicitation/create`), and the bridge repeats the call with the client's answer.
- The session's folder and explicit graph path travel as `X-Codebase-KG-Cwd` and
  `X-Codebase-KG-Graph` on every request, with a per-process `X-Codebase-KG-Client` id. The server keeps
  nothing for the session, so a server restart needs no replay.
- Requests overlap: each runs on its own connection. `notifications/cancelled` closes the matching
  connection and the bridge writes no answer for that request.
- Connections are kept open and reused for up to 20 seconds. Before the token goes onto a new
  connection, the shim checks that the port's holder is this user's server (`verified_token`), and it
  caches nothing: a program that binds the port after the server exits gets no token.
- When nothing answers on the port, the bridge starts the server and tries once more. When the server
  refuses the token, the bridge opens a new connection and tries once more. A request that fails on a
  kept connection is sent once more on a new one. A request that fails on a new connection after it was
  sent is not retried, because the server may have run the call: the client gets a JSON-RPC error.
- The whole response is read before it is parsed, so a progress notification in a streamed response
  reaches the client when the call ends. The server sends plain JSON, so nothing is delayed today.
- When no shared server can start at launch, the session runs on a private stdio server, as in relay mode.
- The bridge talks to whichever build holds the HTTP port, as Claude Code does. The relay talks only to
  a server of its own build.

The relay stays the default until the bridge passes real-client checks on Codex, Copilot CLI and
Antigravity CLI.

| Variable | Effect |
|---|---|
| `CODEBASE_KG_BRIDGE=1` | Serve the session through the stdio-to-HTTP bridge and not the TCP relay. |
| `CODEBASE_KG_SHARED=0` | Skip the shared server; run a private stdio server for this session. |
| `CODEBASE_KG_UV_PYTHON=0` | Run the server on the shim's base interpreter even when `uv` is installed. |
| `CODEBASE_KG_SHARED_TIMEOUT` | Seconds the shim waits for the shared server before it falls back. Default 10. |
| `CODEBASE_KG_IDLE_TIMEOUT` | Seconds the shared server stays up with no connections. Default 600. |
| `CODEBASE_KG_HTTP_IDLE_TIMEOUT` | Seconds a server that holds the HTTP port stays up with no request and no connection. Default 28800 (8 hours). |
| `CODEBASE_KG_SESSION_GRACE` | Seconds a server that has seen a registered session waits, with none live and no use, before it exits. Default 300; negative turns it off. |
| `CODEBASE_KG_MAX_WORKERS` | Worker processes for tool calls, overriding the `max_workers` setting. Default 8; 0 runs calls in the server. |
| `CODEBASE_KG_CALL_TIMEOUT` | Seconds a worker may take for one call before it is killed. Default 60. |
| `CODEBASE_KG_PORT` | The HTTP port, overriding the `server_port` setting. 0 lets the OS pick. |
| `CODEBASE_KG_TAKEOVER` | `1` lets a development copy take the HTTP port from another build ("Which build holds the HTTP port"). For a checkout that should serve the machine; a second copy with the switch takes it back. |
| `CODEBASE_KG_CACHE_DIR` | Where the state, lock, token and log files live. |

`kg_cli.py server status` prints the build, pid and `max_workers` of the server on the HTTP port. It
reports an error when another program holds the port, and when a program accepts connections on the
port but does not answer `/health`.
`kg_cli.py server start` starts a server when none answers and waits up to 15 s for it.
`kg_cli.py server stop` stops it, so the next one reads the settings afresh.
`kg_cli.py server sessions` lists the registered sessions that are live, and `server register --session ID [--pid N]` and `server unregister --session ID` change them, for an agent with no hooks. Run
`python -m codebase_kg.daemon`, with `src` on the path and no `--serve`, to get a private stdio server.

The server logs to `server-<build>.log`. It records the pid that started it, each signal it receives,
a heartbeat line every 10 minutes (with the number of calls in flight), a Python traceback on a fatal
error and a `process exiting` line at exit. On Windows the server starts through WMI, outside the
host's job object, and falls back to a plain detached start when WMI fails (`shim.spawn_server_detached`).

## The HTTP front

`http_transport.py` serves MCP 2026-07-28 as Claude Code 2.1.293 sends it: one self-contained POST
per request, no sessions. It answers `server/discover`, `tools/list` and `tools/call`; a
notification gets 202. It declares only the tools capability, so a prompt or resource method is an
unknown method. A request that opens with a classic `initialize`, or carries a classic protocol
version, gets the classic stateless form instead (see the module docstring).

| Request | Answer |
|---|---|
| Body is not JSON | 400, `-32700` |
| Body is not one JSON-RPC message | 400, `-32600` |
| `params._meta` lacks the protocol version or client capabilities | 400, `-32602` |
| A header contradicts the body (`mcp-protocol-version`, `mcp-method`, `mcp-name`) | 400, `-32020`. Whitespace around a header value is ignored |
| A protocol version that is neither 2026-07-28 nor a classic version, or no version on a request that is not `initialize` | 400, `-32022`, with the supported versions. Checked before the envelope |
| Unknown tool | 400, `-32602` |
| A tool call that needs the client's roots, from a client that did not declare `roots` | 400, `-32021`, with `requiredCapabilities` |
| Unknown method, including `prompts/*` and `resources/*` | 404, `-32601` |
| `GET /mcp` | 405 |
| An `Accept` without JSON | 406 |
| Body over 8 MB | 413 |
| Wrong `Host`, foreign `Origin`, missing or wrong token | 403 |
| Tool error, bad arguments or refused write | 200, a result with `isError: true` |

The first tool call from an unseen client that declared `roots` returns
`resultType: "input_required"` with a roots request; the retry carries the roots in `inputResponses`. When those roots include no local folder, the
call gets an error result that tells the client to send `X-Codebase-KG-Cwd`; the server does not ask again. Request bodies may be chunked. A keep-alive
connection idle for 60 s is closed.

Arguments are checked against each tool's `inputSchema` in `core.py`, with pydantic's lax rules: an
integral float or a numeric string is an integer, `"true"`, `"off"`, `1` and `0` are booleans, an
unknown argument is refused, and a missing one takes its default. `tests/test_catalog.py` compares
the outcome with fastmcp's for each such case.

## How it finds the graph

Path resolution order:

1. First CLI arg (e.g. `codebase-kg /path/to/code_graph.db`).
2. `$CODEBASE_KG_PATH`.
3. Walk up from the current working directory, honoring an optional `graph_path` override in
   `.claude/codebase-kg.local.md` (SCHEMA.md §8 — same file the hooks read; the older `kg_path` key
   is still accepted), else `knowledge/code_graph.db`. **No repo-root fallback.**

The shared server applies the same order to each connection, using the session's CLI arg,
`$CODEBASE_KG_PATH` and cwd from the handshake, or an HTTP client's `X-Codebase-KG-Graph` header and
roots. It never reads its own cwd, environment or argv, so two sessions in two repos each see only
their own graph. `resolve.py` holds the order, for the server and for `server.py` alike.

While unresolved, the path is re-resolved on every tool call, so a graph created after the server
started (e.g. by `/codebase-kg:build`) is picked up without a restart. If the repo still has a
pre-0.2 `KNOWLEDGE_GRAPH.md`, the error names the migration command rather than just saying "not
found".

The graph is **opened per tool call and closed again**. That is affordable because opening a store
is constant-time (~1 ms) rather than a parse whose cost grows with the graph — there is nothing to
amortize. It also matters on Windows, where a held-open handle blocks the file from being replaced:
caching the connection would make `/codebase-kg:refresh` fail to write its own output whenever the
server was running.

## Module map

| Module | Role |
|---|---|
| `schema.py` | The DDL, the schema versions and the probes for tables an older graph lacks. Constraints make dangling edges, duplicate ids, inconsistent parity and line-number anchors unwritable. |
| `models.py` | The dataclasses that mirror the tables, such as `Node`, `Anchor`, `Meta`, `Requirement`, `RequirementLink` and `KnownIssue` — the write shape. |
| `codec.py` | The JSON interchange shape shared by `build` and `export`. |
| `coverage.py` | Declared coverage: the `covers` and `exempt` patterns and the check against them. |
| `staleness.py` | The one comparison that decides whether a mapped file has drifted, and the requirement and known-issue fingerprints and states built on the same file digest. |
| `links.py` | Cross-graph links: target parsing, the refusal of absolute targets, resolution against the peer graph. |
| `clean.py` | The text contract (no ticket refs, dates or change narrative) for `description`, requirement text and a known issue's `symptom`, and the description scrubber. |
| `writer.py` | Transactional, deterministic build. Validates first; writes to a temp file and renames. |
| `store.py` | `CodeGraph` — read-only query facade over one connection. |
| `server.py` | The fastmcp tool definitions `catalog.json` is generated from. Dev only: nothing at runtime imports it. |
| `catalog.json` | The `tools/list` result and the server instructions the server sends. |
| `daemon.py` | The server: `--serve` runs the shared one (state file, idle and orphan exit); without it, a private stdio server. |
| `core.py` | The catalog, argument checks, and one tool call on the pool, for every transport. Writes to one graph run one at a time. |
| `classic.py` | Deprecated: the `initialize` handshake of the revisions before 2026-07-28, for Codex over HTTP, the TCP relay and the private stdio server. Each `initialize` logs the client's name. |
| `http_transport.py` | MCP over HTTP for Claude Code: Host, Origin and token checks, `/health`, `/shutdown`, roots binding, port claim and handover. |
| `tcp_transport.py` | Classic MCP over lines: the shims' TCP listener and handshake, and the private stdio server. |
| `pool.py` / `worker.py` | The elastic worker pool and the worker that runs read and write tools. |
| `resolve.py` | Which graph a session's calls use. |
| `control.py` | `kg_cli.py server status`, `start`, `stop`, `sessions`, `register` and `unregister`. |
| `shim.py` | What stdio clients launch: finds or starts the shared server and relays the session to it. Stdlib only. It also holds the HTTP port, token and `/health` helpers that the hooks and `kg_headers.py` load by path. |
| `slipspace/bridge.py` | The stdio-to-HTTP bridge, and the translation for stdio clients that open with `initialize`. It imports nothing from the package, so it can move to a shared repository. |
| `commit_check.py` | The hook endpoint `kg_hook_commit_check`: what the commits a command just made left out of the graph, and the requirements the committed files serve. |
| `tools.py` | The read-only graph queries, `kg_stats` and `kg_validate` included. Their requirement and known-issue fields come from `requirement_tools.py`. |
| `requirement_tools.py` | The read-only requirement and known-issue queries, and the fields, counts and findings `tools.py` adds to its results. |
| `requirement_peers.py` | Requirement links across graphs, read-only: this graph's `target` links, and the peer links that name its nodes. |
| `overlap.py` | Similar requirements and duplicate implementations. |
| `edits.py` | The targeted-write facade. It re-exports the tools from the `edit_*.py` modules. |
| `edit_core.py` | The edit engine: copy, mutate in one transaction, validate, rebuild canonically through `writer.build` — or discard, leaving the committed file byte-identical. |
| `edit_nodes.py` | Node reads, patch parsing, `upsert_node` and helpers the other edit modules share. |
| `edit_delete.py` | `delete_node` and the impact preview. |
| `edit_links.py` | `add_link`, `remove_link`, `add_reference` and `remove_reference`. |
| `edit_requirements.py` | `upsert_requirement`, `delete_requirement` and `confirm_requirement`. |
| `edit_known_issues.py` | `upsert_known_issue`, `delete_known_issue` and `confirm_known_issue`. |
| `build.py` / `export.py` | `kg_cli.py build` and `export`: authored JSON to a graph, and back. |
| `migrate.py` / `markdown.py` | `kg_cli.py migrate` and the pre-0.2 markdown parser it uses. **Migration only** — nothing on the query path imports them. |
| `upgrade.py` | `kg_cli.py upgrade`: in-place schema upgrade. |
| `query.py` | `kg_cli.py query`: one read tool from a shell. |
| `cli.py` | Console I/O that survives a non-UTF-8 stdout, and UTF-8 stdin decoding. |
| `codex_config.py` | `kg_cli.py codex-config`: the Codex config table. |
| `strict_config.py` | `kg_cli.py strict-mcp-config`: the MCP config a Claude Code session started with `--strict-mcp-config` must pass, with the hook relay under the name the hooks address. |

## Development

```sh
uv sync
uv run pytest -q
uv run python scripts/gen_catalog.py   # after changing a tool in server.py
```
