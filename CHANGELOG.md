# Changelog

All notable changes to the `codebase-kg` plugin.

## Unreleased

### Added

- `kg_cli.py merge` merges two versions of a graph node by node. Changes to different nodes merge; a node both sides changed differently stops the merge and is named. A merged graph
  that `build` refuses stops the merge too, and nothing is written.

### Changed

- A comment-only edit to a Python file no longer marks it stale. Baselines for `.py` files
  ignore comments; a shebang, a coding declaration on the first two lines and a `# type:` comment
  still count. Docstrings still count. Builds upgrade a baseline the file still matches to the
  comment-free digest, so an existing graph needs one build before its comment edits are exempt.
  A git hook copy from before this change reads a comment-free baseline as drift. Run
  `/codebase-kg:setup` in each repo to update the copy before the next build there.
  A file keeps the raw digest when Python versions can disagree about its comments: an f-string or
  t-string that holds a `#`, reuses its own quote, has a backslash in a field, or is single-quoted
  with a line break in a field; a t-string with a backslash anywhere; a comment-only line after a line that ends in a backslash; a
  bare carriage return; or a file the tokenizer rejects.
- The git pre-push check blocks a stale push on every branch, not only `main` and `master`. It reads
  the refs git lists on stdin, and each commit's graph from that commit. When the commit holds no
  readable database (an untracked graph, a Git LFS pointer, a submodule, a path in another case), it
  reads the graph on disk. Run `/codebase-kg:setup` in each repo to update the installed checker.
  That disk graph belongs to the checkout, so it can block a fresh branch in a Git LFS repo, or a
  tag or branch on a commit from before the graph existed. `KG_STALE_ACK` accepts it.
- The check reads the tip of each ref git lists. A tag or a new branch on an old commit whose graph
  is stale is blocked, even when a later commit refreshed the graph and the remote already has the
  old commit. `KG_STALE_ACK` accepts it.
- With no refs on stdin, the rule is unchanged: the check reads `HEAD` and blocks only on `main`,
  `master` or a detached `HEAD`. This covers a push with nothing to publish, a manual run, and a hook
  that read stdin before the check.
- The agent push gate reads the graph from the committed `HEAD`, as the git hook does. A refreshed
  graph that is not committed does not clear the block. When `HEAD` holds no readable graph, the gate
  reads the one on disk. A command that commits and then pushes is still denied, and the deny says the
  commit in that command does not count.
- The agent push gate and the git hook differ for a push of a clean tag while `HEAD` is stale: the
  hook allows it, because it checks only the commits published, and the gate denies it, because it
  checks `HEAD` on every push. A stale graph blocks every push through the gate.
- A stored `covers` or `exempt` value is one glob per line. A comma or a leading `#` is part of the glob.

### Fixed

- A `KG_STALE_ACK` with a non-ASCII digit no longer opens the git pre-push check.

## [0.19.4] — 2026-12-18 — An exited server is reported as gone on macOS

### Changed

- The pre-push check blocks stale mapped files only on a push to `main` or `master`. On any other
  branch it warns, so work in progress can be pushed before the graph is refreshed. A repository
  gets this when its `.githooks` copy is updated.

### Fixed

- On macOS, a server that had exited but was not yet reaped counted as running, because the check
  read `/proc`, which macOS does not have. The shim and `server stop` could wait on a server that
  was already gone. The check asks `ps` there.

## [0.19.3] — 2026-12-02 — The server and the CLI write a graph with the same bytes

### Changed

- With `uv` installed, the server runs on the interpreter that `uv run --no-project` runs
  `kg_cli.py` on. SQLite lays a database file out differently from one version to the next, so a
  graph the server wrote and a graph the CLI built from the same export differed in bytes when the
  two ran on different Pythons. Without `uv`, the server runs on the shim's base interpreter, as
  it did. `CODEBASE_KG_UV_PYTHON=0` keeps the base interpreter with `uv` installed. A running
  server keeps its interpreter until it is restarted.
  The shim finds `uv` on PATH and never in the working folder, and runs it outside the repository
  with `--no-config`, so a repository cannot choose the server's interpreter.

## [0.19.2] — 2026-12-02 — A code span between two words no longer reads as a history phrase

### Fixed

- The text cleaner refused a sentence whose words on each side of a code span form a history
  phrase, such as "named `<host>.keyboard` from the description". 0.19.1 replaced the span with a
  space, which joined the two words. A build refused the whole document for one such row.

## [0.19.1] — 2026-12-02 — File names and dates in code spans are accepted, and the commit check masks unprintable text

### Fixed

- The text cleaner no longer refuses a file, test or symbol name that holds a history word or a
  date. Dates and change narrative inside a backtick code span are not checked, so a requirement
  can cite `tests/regression/test_feed.py`. The rule covers node descriptions, requirement text
  and known-issue symptoms. Ticket ids inside a code span are still refused.
- The `pre-commit` git hook and Claude Code's commit check replace every non-printable character in
  a listed requirement id or title with `?` and cut a title at 120 characters. A title from the
  graph can no longer send an escape sequence or a line break to the terminal.

## [0.19.0] — 2026-11-30 — Requirements and known issues in the graph, reported when their code changes

### Added

- Requirements: rows that state what the code must do and how to prove it, linked to the nodes that
  implement them (`implemented-by`) and test them (`tested-by`). An agent can look up the rules a
  file serves before it changes the file. A link can also name a node in another committed graph.
  Requirements are optional and never block a build, a tool, a commit or a push.
- Link states, which show the rules that nobody has checked against the current code. A
  confirmation stores a fingerprint of the `requirement` and `acceptance` text and of the node's
  anchored files. A link is `confirmed`, `suspect` (the text or a file changed since then),
  `unconfirmed`, `unverifiable` (a peer graph or source file is not in reach) or `broken` (a
  malformed target, or a peer graph without that node). A requirement takes the worst state of its
  links, and one without links is `unlinked`.
- Known issues: defects the code has today, each on the node where it lives, so the next agent does
  not rediscover one or build on it. An issue reports `unchecked` until confirmed, then `checked`,
  and `recheck` once the node's files change. It reports `unverifiable` when a confirmed issue's
  files are not in reach.
- Ten tools:
  - Read: `kg_requirement`, `kg_requirements_for` (the requirements behind a node or file),
    `kg_overlaps` (requirements that read alike, and nodes with no edge between them that implement
    the same requirement) and `kg_known_issues`. `kg_cli.py query` runs them too.
  - Write: `kg_upsert_requirement` (returns similar existing requirements), `kg_delete_requirement`,
    `kg_confirm_requirement`, `kg_upsert_known_issue`, `kg_delete_known_issue` and
    `kg_confirm_known_issue`. The deletes preview unless `dry_run=false`. Only the two confirm tools
    write a fingerprint, and each needs a reason.
- Requirement text and known-issue symptoms cannot hold dates, change narrative or ticket ids. A
  requirement id is allowed as a cross-reference, and a ticket goes in a known issue's `url`.
- New fields on the read tools: `kg_node` returns `requirements` and `known_issues`;
  `kg_find_by_path` returns `requirements`, and `known_issues` on each node; `kg_search` lists
  matching `requirements`; `kg_stats` counts requirements, link states and known issues; and
  `kg_validate` returns `requirement_issues`, where only a `broken` link counts against `ok`.
- The authoring JSON carries top-level `requirements` and `known_issues` arrays. An export writes
  them and a build reads them back, fingerprints included.
- Advisory reports from the hooks, which check only links to nodes in the same graph:
  - Session start prints a line when links are suspect.
  - Claude Code's commit check and the `pre-commit` git hook list the requirements on the committed
    or staged files.
  - The `pre-push` git hook prints the suspect count. A push is still blocked only by stale mapped
    files.
- The query skill answers which requirements a file serves and which known issues it has. In Claude
  Code, the hook that allows graph writes without a permission prompt covers all twelve write tools.

### Changed

- Schema v5 adds the `requirement`, `requirement_link`, `requirement_fts` and `known_issue` tables.
  v3 and v4 graphs open and behave as before, with the new read fields empty. They show no
  requirements from peer graphs until they are v5. A graph becomes v5 through `kg_cli.py upgrade`,
  any export → build, or the first requirement or known issue written with a write tool. A reference
  written to a v3 graph moves it to v4, not v5.
- Before a repo's graph becomes v5, update the plugin for everyone who works on the repo. Any
  refresh that rebuilds the graph makes it v5, with or without requirements. An older server cannot
  read the new rows, so it refuses the graph and asks for a plugin update. `git diff` on the graph
  fails in a clone whose diff driver pins a release below 0.19.0. The session-start hook moves that
  pin once the 0.19.0 tag is published; the committed `install.sh` keeps its pin until setup is
  re-run.
- `kg_pre_commit.py` and `kg_pre_push.py` are vendored into repos. A wired repo gets their
  requirement reports only after you run `/codebase-kg:setup`, which copies them again, and commit
  the result. Older copies keep checking for drift. The session-start line and Claude Code's commit
  check come from the plugin and need no copy.
- `kg_delete_node` refuses a node that has requirement links or known issues, also with
  `cascade_inbound=true`. The preview lists them; remove them or move them to another node first.
- An unexpected failure in `kg_cli.py export`, `upgrade` or `query` prints a message instead of a
  traceback. `kg_pre_commit.py` prints a message and exits 0 on one.

## [0.18.1] — 2026-11-26 — Installing the same version again no longer restarts the server

### Fixed

- A build was named from its files' sizes and times. A client that installed the same version
  again wrote the same files with new times, the copy read as changed, and the next session
  replaced the shared server that every open session used. A build is named from the files'
  contents.

## [0.18.0] — 2026-11-26 — Hooks answered by the server through a quiet local relay, and a server no copy can take over

### Added

- Antigravity CLI support for the search gate, the push gate and the session notice. `agy` reads
  `hooks.json` at the plugin root and `.antigravity-plugin/plugin.json`, both new. The hooks file holds
  only `command` handlers, because `agy` skips the whole file for one `mcp_tool`, `http` or `agent`
  handler. `hooks/kg_antigravity.py` turns `agy` payloads (`run_command`, `call_mcp_tool`) into the
  shape the shared gates read and answers `{"decision": "deny", "reason": ...}`. It exits 0 on any
  error, because `agy` blocks a tool call when a hook fails. A graph query through the `codebase-kg`
  MCP server earns search credit. See `antigravity/README.md`. Tested on `agy` 1.5.18 on Windows.

- A commit check for Claude Code. After a `Bash` or `PowerShell` command that made a commit, the
  agent receives the committed source no node covers, the deleted source the graph still anchors on
  and the mapped source that changed since the graph was updated, with the instruction to run
  `/codebase-kg:refresh` and commit the graph in a follow-up commit before pushing. The hook calls
  the codebase-kg server directly (type `mcp_tool`, tool `kg_hook_commit_check`), so it starts no
  process. It is advisory and says nothing when the server is unreachable. `commit_check: false` in
  `.claude/codebase-kg.local.md` turns it off for a clone. Tested on Claude Code 2.1.332.
- `GIT_CWD` in `git-hooks/kg_pre_push.py`, which the server sets to run the shared staleness rule in
  a session's repository. The git hooks leave it unset and behave as before. The file is vendored
  into repos, so a wired clone receives this change the next time `git-hooks/install.sh` runs.

- A stdio-to-HTTP bridge for stdio clients, opt-in with `CODEBASE_KG_BRIDGE=1`
  (`mcp/src/codebase_kg/slipspace/bridge.py`). The shim then serves the session from the shared
  server's HTTP endpoint and not through the TCP relay, so every client reaches one dispatcher and a
  stdio client can use MCP 2026-07-28, `server/discover` included. A client that opens with
  `initialize` is translated in the bridge, which also delivers the server's input requests
  (`roots/list`, `elicitation/create`) to it. The TCP relay stays the default.

- `kg_cli.py strict-mcp-config [--port N]`, which prints the MCP config a `--strict-mcp-config` session
  of Claude Code needs: the HTTP server and the hook relay under its full name (see Changed).

- `kg_cli.py codex-config` ends with a line that says whether Codex trusts the plugin's hooks. Codex
  skips an untrusted hook without a message, and its trust covers every file in the plugin, so the
  gates stop in Codex after each plugin update until you run `/hooks` there. No hook can report
  that, because the session-start hook is skipped too. The command asks Codex itself and writes
  nothing; when Codex cannot be asked it prints nothing. `--no-hooks` leaves the check out. The
  README and the setup skill say to run `/hooks` after the install and after every update.

### Changed

- A Claude Code session started with `--strict-mcp-config` must pass the hook relay itself. Such a
  session loads the plugin's hooks and none of its MCP servers, and the hooks address the relay by the
  name `plugin:codebase-kg:codebase-kg-hooks`. Without a server of that name no gate runs, and Claude
  Code prints a "hook failed" notice for every hook call. Version 0.17.1 gated these sessions, because
  its hooks were scripts. `kg_cli.py strict-mcp-config [--port N]` prints the config to pass
  (`hooks/README.md`, "Sessions started with --strict-mcp-config").
- Claude Code's hooks go through a hook relay. The plugin declares a second MCP server,
  `codebase-kg-hooks`, which Claude Code starts on stdio with each session. It lists no tools and
  adds nothing to the model's context. It passes each hook call to the shared server and answers an
  empty result itself when that server gives none, so every gate fails open without a failure notice.
  After a failure it starts the server again, which also brings the gates back after a plugin update
  and `/reload-plugins`. `/mcp` shows the two servers.
- The server counts a graph query for the agent process that made it, not for the client connection,
  because hook calls and model calls arrive on two connections. A subagent's query earns credit for
  its session as before.
- The server answers a hook tool it does not know (`kg_hook_*`) with an empty result, so a session
  whose hook list is newer than the server gets no error from it. The result carries a mark, and the
  hook relay does not report the gates as back on for it.
- The push gate takes `prompts: false` from a client that shows no permission prompt. It then denies
  a skip prefix too and offers none in its reason. Codex does not honor a hook's `ask`: it runs the
  command. Codex's own hooks still run the gate scripts in this release; `hooks/README.md`
  ("Codex: gates answered by the server") holds the managed-hooks text for a machine you manage.
- A graph query from Codex over HTTP earns search credit on the server. The older handshake path
  passed no caller, so a gate answered by the server there never saw the query before it.
- The hook relay always sends a command that may hold a `git push`, also while it leaves the server
  alone after a failed call, so a search that got no answer does not let the next push through.
- In Claude Code the search gate runs in the server. `hooks.json` has one hook of type `mcp_tool`
  (`kg_hook_pre` on `Grep|Glob|Bash|PowerShell`, shared with the push gate) where it had 27 command hooks, one per search word, so a search
  starts no Python process. The rule is unchanged: the server loads `hooks/kg_search_gate.py`, the script
  Codex and Copilot CLI still run. Behavior changes for Claude Code:
  - `SKIP_KG` no longer applies to the search gate in Claude Code. A direct hook passes no
    environment, and a skip is the user's choice: `search_gate: off` in `.claude/codebase-kg.local.md`
    replaces it. An agent's own way through is unchanged: repeat the search. The git hooks, Codex and
    Copilot CLI read `SKIP_KG` as before.
  - The server counts graph queries itself and holds the count in memory, per session. The hook that
    started a process on every codebase-kg tool call to record the query is gone. A server restart
    resets the count and the list of denied searches; a session older than the server is told once.
  - With the server unreachable a search is allowed with no message. The script printed one.
  - Every `Bash` and `PowerShell` call reaches the server, not only the ones an `if` rule named.
- In Claude Code the push gate runs in the server too (`kg_hook_push_gate`), and an agent can no longer
  skip it on its own. A stale push whose prefix carries `SKIP_KG=1` or a matching `KG_STALE_ACK=<n>`
  gets `permissionDecision: "ask"`: Claude Code shows its permission prompt with the stale files, also
  in a session that runs with permissions bypassed, and the push runs only when the user says yes. A run
  with no user is denied. `SKIP_KG` and `KG_STALE_ACK` in the environment of the Claude Code process no
  longer open the gate. The deny tells the agent to refresh the graph, commit it and push again without
  asking the user. Codex and Copilot CLI run the script as before.
- A hook answers `allow` for the six graph write tools in Claude Code, so a graph refresh does not stop
  at a permission prompt. A graph update changes no code, and the graph file is in git.
- Every tool has a written title, and `kg_add_link` and `kg_add_reference` carry `idempotentHint`: a
  repeat of either changes nothing, so a client may send the call again after a dropped connection.
- `kg_search` carries `_meta["anthropic/alwaysLoad"]`, so Claude Code does not put the entry point
  behind its tool search. The search gate denies a text search until a graph query runs.
- A client that closes the HTTP connection while a read runs cancels it: the server stops that read's
  worker. A write always runs to its end. Closing the connection is the cancel signal of MCP 2026-07-28.
- The `initialize` handshake of the older MCP revisions lives in one module, `classic.py`, marked
  deprecated. Each `initialize` writes one line to the server log with the client's name and version.
  Nothing is removed: Codex over HTTP, the TCP relay and the private stdio server still use it.

### Fixed

- A server that was away, older or slow filled the screen or stalled the session. Claude Code prints
  a two-line "hook failed" notice for every hook that calls a server which is not connected or does
  not know the tool, and the hooks called the shared server directly: one notice for each plain
  command, three for each git command. A server that hung made every hook wait its whole timeout,
  10 to 20 seconds for each tool call. The hooks call a local relay now (see Changed). The user gets
  one line when the gates go off and one when they return, and a server that hangs costs one wait of
  1.5 seconds.
- A copy of the plugin could take over the shared server for every session on the machine. The server
  that held the port gave it up to any copy of the same version whose files were newer, so a
  checkout, a worktree, a scratch copy, or another agent's cached copy replaced the installed server
  as soon as one of its sessions started, and every other session was then served by that copy. Now
  only a release or an installed copy of a higher version replaces a running server. At the same
  version the running server stays, and file times decide nothing. A development copy never takes
  the port from another copy: its session uses the server that holds it, and one line names that
  server's version and the `server_port` setting. `CODEBASE_KG_TAKEOVER=1` lets a development copy
  take the port. A release holds the file `mcp/src/codebase_kg/RELEASE`, which the release workflow
  writes. An installed copy sits in a client's plugin folder (Claude Code, Codex, Copilot CLI,
  Antigravity CLI), so an install that holds the `main` tree counts too. `mcp/README.md` has the rule.
- One build could not serve two ports. The state file was named by build alone, so a second server of
  the same build on another `server_port` replaced it and the first server exited. The file is named
  by build and port; on the default port the name is unchanged, so older versions still find it.
- `kg_cli.py server start --port N` started the server on the `server_port` setting, not on `N`.
- A search with an environment assignment in front of it was not read as a search, so
  `X=1 grep -rn x src` and `env X=1 rg x` passed the search gate without a word, in every client. The
  parser took the assignment for the command. It reads past `NAME=value` assignments, `env` and
  `command` to the command word.
- A `KG_STALE_ACK` value of non-ASCII digits, such as a superscript two, made the push gate script
  raise, and a hook that errors allows the push. Only ASCII digits count.
- Four answers of the 2026-07-28 HTTP front that the official conformance suite
  (`@modelcontextprotocol/conformance` 0.2.0-alpha.12) reports against the specification:
  - Whitespace around the `Mcp-Name` or `Mcp-Method` header value no longer reads as a header
    mismatch (-32020).
  - `prompts/list`, `resources/list` and `resources/templates/list` are unknown methods (404,
    -32601). The server declares only the tools capability and answered them with empty lists.
    Clients on the classic `initialize` path still get the empty lists.
  - A tool call that needs the client's roots, from a client that did not declare the `roots`
    capability, gets -32021 with `requiredCapabilities` and HTTP 400. It used to get a roots request
    the client could not answer. A client that sends `X-Codebase-KG-Cwd` is served as before.
  - An unknown tool gets -32602 and HTTP 400, before any roots request. It used to get a roots
    request, or a result with `isError`.
- An unsupported protocol version is reported (-32022) before a missing request envelope (-32602),
  and a notification with no version header gets 202.

- A lone `git grep` that the search gate denied opened with "nothing in this command ran" and listed
  itself as a part that was refused with the search. The gate did not read `git grep` as the search.
- In a subagent, and in `warn` mode, the gate lets the search run and adds its instruction as context.
  That context opened with "denied a search of". It says the search ran.
- A session of a development copy (a checkout, a scratch copy) moved a clone's graph diff driver pin
  to that copy's version and called it the installed plugin. Only a release or an installed copy
  moves the pin.
- `kg_node` and `kg_neighborhood` left out the id one letter away from a wrong id when five other ids
  shared a word with it. The closest spelling comes first in `did_you_mean`.
- Two servers that started at the same moment in a cache folder that did not exist yet could lose one
  of them: it exited with "not a codebase-kg build". The check of a state file's name resolved the
  folder twice, and on Windows a folder resolves to another spelling once it exists.
- A server that was killed left its state file in the cache folder for good, one for each build and
  port that ever ran. A starting server removes the state files of servers that no longer run.

### Removed

- The `SessionEnd` hook (`hooks/kg_session_end.py`). The server already drops a session whose process
  has exited, which covers Claude Code, Codex and the stdio bridge, so nothing has to unregister one.
- The post-edit nudge (`hooks/kg_post_edit_check.py`) for Claude Code, Codex and Copilot CLI. It
  printed a message the model never received, and it started Python on every edit. The
  `post_edit_nudge` and `nudge_every` keys are no longer read; a per-clone file that still has them
  loads as before.

## [0.17.1] — 2026-11-21 — The manifest drops a key the plugin schema does not define

### Removed

- `privacyPolicyUrl` from `.claude-plugin/plugin.json`. The plugin schema has no such key, so a
  marketplace sync stripped it and reported a warning. The README Privacy section stays.

## [0.17.0] — 2026-11-18 — The search gate stops blocking files it cannot help with, and catches `git grep`

### Changed

- A search that names its files is never gated, for `Grep` and for a shell command alike. That
  holds whether or not the graph anchors the file, and whether or not the file exists yet:
  `cp a.md b.md && grep x b.md` reaches the hook before `b.md` does. `Grep` used to let through only
  an anchored file, while a shell `grep` let through any existing file.
- A directory search is gated only when it falls inside the graph's `covers`, outside `exempt`, and
  the graph anchors at least one file beneath it. Searches of `docs/`, a root `README.md`, scratch
  folders and gitignored output pass without a repeat. With `covers` declared, a path outside every
  pattern no longer counts as mapped code just because it sits outside the ignored directories.
- Relative paths in a shell command resolve from the shell's own directory, the `cwd` the hook
  receives, and no longer from the project root. The Bash tool keeps a `cd` from an earlier call,
  so `grep x final.md` run from `.claude/scratch/review` read as a grep of `<repo>/final.md` and was
  denied. The parser also follows a `cd` inside a subshell, such as `(cd src && grep -rn x .)`.
- A denial starts with the folder it refused and the reason, for example
  `codebase-kg: denied a search of vscode/src: a directory the graph maps code under, searched
  before any graph query.` After a query, a denial says the searches that query cleared are used up.

### Added

- The gate covers searches that used to slip past it: `git grep` (with `-C`, revisions and `--`
  pathspecs), `git ls-files | xargs grep`, and `rg x`, `grep -r x`, `ag`, `ack`, `fd` and
  `find -name` with no path operand, which search the working directory. A glob operand such as
  `src/*.ts` counts as a search of `src`. `hooks.json` starts the search gate for `Bash(git *)` and
  `PowerShell(git *)` beside the push gate. `git grep x -- path/file.kt` still names its file and
  passes, and `git grep x -- '*.md'` can only match files no graph anchors.
- Codex and Copilot CLI sessions started in a subfolder find the graph. Neither sets
  `CLAUDE_PROJECT_DIR` (the Copilot adapter clears it), so every hook took the session folder as the
  project, found no graph there and stood down. Without that variable the hooks walk up from the
  session folder to the nearest folder that holds a graph or `.claude/codebase-kg.local.md`, and stop
  at the nearest `.git`, so a monorepo subproject with its own graph keeps it.
- The gate reads a shell call's `workdir`, which Codex can pass per command, as the folder it runs
  in.
- A Copilot CLI `grep` with a `paths` list follows the named-file rule for each entry: a list of
  files passes, and a list that holds a mapped folder is gated.
- `kg_cli.py gate explain` prints the verdict for one search and the rule behind it, without
  reading or writing session state. Pass the shell command, or `--tool Grep` or `--tool Glob` with
  the pattern and `--path`. `--cwd` sets the shell's directory; the project is the nearest folder
  above it that holds `.git`, unless `CLAUDE_PROJECT_DIR` or `--project` names one.
- `kg_cli.py gate explain` reports a search aimed where only the shell can resolve, such as
  `cd "$DIR" && grep -rn x .`, as `unplaced`, not as a read of stdin.

## [0.16.3] — 2026-11-14 — The search gate leaves out-of-repo searches alone and says when nothing ran

### Fixed

- The search gate denied searches aimed outside the repo, such as the plugin cache under
  `~/.claude/plugins/cache`, although its rules say those are free. Three forms reached it:
  - A `Glob` with no `path` and an absolute or `~` pattern read as unscoped, so the gate treated it
    as a search of the whole repo. The gate now scopes it to the pattern's fixed prefix.
  - `Select-String -Path <dir> -Pattern x` read the path as the pattern and `x` as a path inside the
    repo. The gate now reads `-Path`, `-LiteralPath`, `-Pattern` and `-Include` by name.
  - `Set-Location`, `pushd` and `Push-Location` did not move the clauses after them the way `cd`
    does. A `cd` to a place only the shell can resolve, such as `cd "$DIR"` or a bare `cd`, joined the
    literal text under the repo. Relative paths after such a `cd` are now out of scope.
- A denied shell command that also wrote a file gave no sign that the write did not run. A hook can
  only refuse a whole call, so `cat >> notes.md <<'EOF' … EOF` followed by a grep lost the append, and
  the denial read like any other. When a denied command holds parts other than searches, `cd`s and
  pipe readers, the denial opens with `nothing in this command ran` and names up to three of them.

## [0.16.2] — 2026-11-13 — Launchers never run an interpreter or script from the project folder

### Security

- On Windows, a project could run its own code through codebase-kg. `cmd.exe` looks in the working
  folder before `PATH`, and the hook launchers, the headers helper and `mcp/launch/kg-shim.cmd` all
  start `py`, `python3` or `python` through `cmd.exe`. A hook runs in the project, so a `py.bat`
  committed to a repo ran in place of the real `py`. It affected the hooks under PowerShell (Windows
  without Git Bash), the headers helper, and stdio clients that launch `kg-shim.cmd` in the project.
  Each batch launcher now sets `NoDefaultCurrentDirectoryInExePath=1` before it starts an
  interpreter, which turns that lookup off.
- The `sh` half of each launcher no longer falls back to the working folder to find the plugin. In
  a shell other than bash with no `CLAUDE_PLUGIN_ROOT`, such as `dash` on Linux, it ran
  `./hooks/<script>.py` from the project. It now finds the plugin folder from `CLAUDE_PLUGIN_ROOT`,
  the launcher's own path in bash, or `$call`, which the headers helper command sets. Without any of
  them it prints `cannot find the plugin folder` and exits 127.
- New tests run every launcher in a project folder that holds a planted `py.bat`, `python3.bat`,
  `python.bat` and plugin scripts, through `cmd.exe`, Windows PowerShell, PowerShell 7, `sh`, `bash`
  and `dash`, and check that none of them runs.

## [0.16.1] — 2026-11-13 — The MCP server connects on Windows again

### Fixed

- On Windows the `codebase-kg` MCP server never connected: `/mcp` showed "requires authentication",
  and Authenticate and Reconnect both failed. Claude Code starts the `headersHelper` with `cmd.exe`
  on Windows, not with the Git Bash or PowerShell it uses for hooks, and `cmd.exe` cannot run the
  0.16.0 command `. "<launcher>"`. The helper printed nothing, so Claude Code sent no bearer token
  and the server answered 403. The `headersHelper` is now
  `call="${CLAUDE_PLUGIN_ROOT}/mcp/launch/run/kg_headers.cmd"; . "${CLAUDE_PLUGIN_ROOT}/mcp/launch/run/kg_headers.cmd"; exit $LASTEXITCODE`.
  `cmd.exe` reads the first statement as `call "<launcher>"`. `sh` reads it as a variable
  assignment and then sources the launcher. PowerShell runs the second statement. Each prints one
  JSON object and exits 0; PowerShell also writes an unknown-command error for `call` to stderr. A
  plugin folder whose path holds `^` or `%` does not work in `cmd.exe`. After you update, restart
  Claude Code or run Reconnect in `/mcp`.
- Hook commands are unchanged: Claude Code runs them in `sh`, Git Bash or PowerShell, never in
  `cmd.exe`.
- New tests run the configured `headersHelper` string through `cmd.exe` the way Node's
  `shell: true` starts it, and through `sh`, `bash`, `dash`, Windows PowerShell and PowerShell 7,
  with the placeholder replaced. Each run must print one JSON object and exit 0.
- The 0.16.0 release renamed an older `[Unreleased]` heading in this file to the 0.16.0 title.
  The heading reads `[Unreleased]` again.

## [0.16.0] — 2026-11-12 — Plugin updates need no setup re-run, and the hooks run in PowerShell

### Changed

- Shorter tool descriptions: the 13-tool catalog the server sends every session drops from 17.1 KB
  to 11.8 KB, and `kg_upsert_node` from 4.4 KB to 2.3 KB. The descriptions keep the choice between
  sibling tools, argument shapes, the replace-the-whole-list, `null`-clears and `dry_run` rules, and
  what comes back. Rationale and field notes the error messages already carry are gone. No tool,
  parameter, type or behaviour changed.
- A plugin update no longer asks you to re-run `/codebase-kg:setup`. When a wired clone's
  `diff.codegraph.textconv` pins an older codebase-kg release, the SessionStart hook moves the pin
  to the installed release and prints one line. It first checks that the new tag is published, and
  changes nothing when it cannot. The committed `install.sh` keeps its own pin until setup is re-run.
- Codex: you paste the `codex-config` table once. The Codex SessionStart hook moves the launcher
  path in `[mcp_servers.codebase-kg]`, and a codebase-kg `CLAUDE_PLUGIN_ROOT` in
  `[shell_environment_policy.set]`, to the installed plugin's folder when the old folder is missing
  or holds an older release. The first session after an update may need a restart of Codex.
- Hook commands in `hooks.json` now run in Windows PowerShell (Windows without Git Bash) as well
  as in `sh` and Git Bash. The `headersHelper` in `mcp/claude.mcp.json` got the same command, which
  fails on Windows, where Claude Code runs it in `cmd.exe`; 0.16.1 fixes that. Each hook command is
  `. "${CLAUDE_PLUGIN_ROOT}/mcp/launch/run/<script>.cmd"; exit $LASTEXITCODE`: one launcher file that `sh` sources and
  PowerShell runs through `cmd.exe`. It picks one interpreter (`py -3`, else a `python3` that
  starts, else `python`) and runs the script once; a script that exited non-zero used to run again
  under the next interpreter in the old `||` chain. See "How a hook starts" in `hooks/README.md`.
- Python 3.9 is the floor everywhere: `requires-python`, the pyright target and the `kg_cli.py`
  header move from 3.10 to the 3.9 that `ruff.toml` already stated. `fastmcp`, a dev dependency,
  needs 3.10, so it carries a marker and the tests that import it are skipped on 3.9.
- `compact` stays out of the SessionStart matchers on purpose; `hooks/README.md` says why. The README
  and `docs/RELEASING.md` now describe `.codex/config.toml.example`, `evals/fixtures/graph.json` and
  `templates/code_graph.template.json`, and `skills/build` points at the template.
- The SessionStart notice keeps all its git calls inside one 8 s budget, so a stale pin on an
  offline machine can no longer pass the 10 s hook timeout. `git ls-remote` gets `--` before the URL.
- The search-gate credit hook leaves no state file in a repo without a graph, and loads the server
  shim once per run. Gate state is replaced through a temp file instead of rewritten in place.
- Windows: a server started through WMI keeps the `server_port` and `max_workers` plugin settings.
  The Codex config refresh keeps the file mode of `config.toml` and writes through a symlink.
- `git-hooks/README.md`, `hooks/README.md`, `docs/DESIGN.md`, the layout tree in `README.md`,
  `SCHEMA.md` and the local config template describe the current behaviour, including `exclude_ext`.

### Fixed

- Every write tool (`kg_upsert_node`, links, references, `kg_delete_node`) now leaves the bytes an
  `export` -> `build` of the same content gives, instead of the page layout the in-place edit left.
  An edit still keeps the recorded baselines and a v3 graph stays v3 until a reference is written.
  On a 20,000-node graph an edit takes about 4 s, as before.
- `mcp/launch/kg-shim` runs each interpreter (`py -3`, `python3`, `python`) before it uses it, so the
  Microsoft Store `python3` stub no longer breaks the launcher under Git Bash on Windows.
- The push gate no longer misses a push hidden by a `#` inside a word (`git commit -m fix#12 && git
  push`) or a comment line, and sees pushes behind `timeout`, `nice`, `stdbuf`, `xargs`, `eval`,
  backticks, `cmd /c`, `pwsh -c`, a backslash-newline, `sudo --user`, and `git subtree push`.
  PowerShell here-strings and backtick-escaped quotes no longer make it give up. `git push
  --dry-run`, `-n` and `--help` send nothing and are no longer denied.
- A write that outlived the call timeout left `.code_graph.db.*.edit` in `knowledge/`; the next
  write removes copies older than 10 minutes.
- An unauthenticated local connection no longer keeps the shared server alive: the server counts a
  connection as use only after the handshake succeeds.
- Two processes that both found the spawn lock abandoned could both take it; clearing it is now
  exclusive, and a process releases the lock only when it still holds it.

### Added — after the review

- The SessionStart hook reports a diff driver whose pin is too old to read the graph's schema when
  it could not move the pin (offline, or the release tag is not published). Before, that case was
  silent and `git diff` on the graph failed with no reason given.
- The server-start hook shows "Starting the codebase-kg server" while it waits.
- A Privacy section in the README, and `privacyPolicyUrl` in the manifest that points to it.

### Fixed — after the review

- A refused HTTP request (403, 404, 405, 406) could reach the client as an aborted connection on
  Windows. The server closed the connection with the request body unread, which resets it. The
  server now reads up to 1 MB of the body, for at most 2 s, before it closes.
- The package builds on Python 3.9: the build backend is `hatchling>=1.27.0`, down from 1.29.0.

### Changed — PowerShell is a full path for the hooks

- A hook script's exit code now reaches Claude Code through PowerShell. Before, a script that
  exited 3 came back as 0: the batch half of the launcher ended in a bare `exit /b`, and PowerShell
  reports only success or failure unless the command exits with the code. Each hook command and
  the headers helper now end in `; exit $LASTEXITCODE`, and the launcher ends each run in
  `call exit /b %%errorlevel%%`.
- The launcher finds its script from its own folder in PowerShell, and falls back to its own path
  or the working folder in `sh`, so it no longer depends on `CLAUDE_PLUGIN_ROOT` being exported.
- The plugin has an icon, `.claude-plugin/icon.png`.

## [0.15.4] — 2026-11-08 — Claude can start setup from the SessionStart notice

### Added

- GitHub Copilot CLI support, separate from the Claude Code and Codex entry points: a manifest in
  `.github/plugin/plugin.json`, a hook adapter in `hooks/copilot-hooks.json`, and
  `mcp/launch/kg_copilot.py`, which prints a project-scoped stdio MCP configuration so each Copilot
  session reaches its own repository's graph. See `copilot/README.md`.

### Fixed

- The vendored commit check left an untracked `.githooks/__pycache__/kg_pre_push.cpython-*.pyc` in
  every repo it ran in, because `kg_pre_commit.py` imports `kg_pre_push.py` from the hooks dir.
  `kg_pre_commit.py` now turns off bytecode writing before that import. Re-run `/codebase-kg:setup`
  to re-vendor it, then delete any `__pycache__/` already in the hooks dir.

### Changed

- Claude can start `/codebase-kg:setup` itself. The skill drops `disable-model-invocation`, and its
  description triggers when the SessionStart notice reports an unwired clone or an older pinned
  diff driver, or when the user asks to wire, repair or update codebase-kg in a repo. When Claude
  starts it, the skill lists the committed files and git config it changes and asks before it writes.
- `setup` pre-approves the CLI runner it uses for merge-conflict resolution, as the other skills do.

## [0.15.3] — 2026-11-01 — Codex hooks run on Windows

### Fixed

- Under Codex on Windows, every codebase-kg hook exited 1. Codex runs a hook's `commandWindows` in
  PowerShell, where `${CLAUDE_PLUGIN_ROOT}` is an empty variable, so each script path resolved to
  `C:\hooks\...`. `hooks/codex-hooks.json` now names the scripts through `$env:PLUGIN_ROOT`, which Codex
  sets for plugin hooks. The Claude hooks are unchanged.

## [0.15.2] — 2026-10-23 — No console window for the server started through WMI

### Fixed

- On Windows with Windows Terminal as the default terminal, each start of the shared server through
  WMI (`shim.spawn_server_outside_job`, used by the SessionStart hook and `kg_cli.py server start`)
  opened a blank terminal window titled with the path of `python.exe`, and the window stayed open for
  the life of the server. `CREATE_NO_WINDOW` on the PowerShell launcher does not reach a process that
  WMI creates, so the new `python.exe` allocated its own console. The WMI call now passes
  `Win32_ProcessStartup` with `ShowWindow=0`, which opens no window. The plain start
  (`shim.spawn_server`) already used `CREATE_NO_WINDOW` and is unchanged.

## [0.15.1] — 2026-10-23 — Link targets may climb with `..`

### Fixed

- A link target with a `..` segment is allowed again. 0.15.0 refused it, which made a graph that
  links to a sibling checkout (`../../other-repo/knowledge/code_graph.db#node`) impossible to
  rebuild, and `kg_validate` reported every such link as malformed. An absolute `<db-file>` (drive
  letter, leading slash, UNC) is still refused on every write path and reported as malformed.

## [0.15.0] — 2026-10-23 — Review fixes, PowerShell push gate and server start

### Added

- `kg_cli.py server start` starts the shared server when none answers and waits up to 15 s for it.
  The `server` command takes `status|start|stop|sessions|register|unregister`.
- `kg_cli.py server status` reports a port that accepts connections but does not answer `/health`.
- The server log records the pid that started the server, each signal it receives, a heartbeat every
  10 minutes and a traceback on a fatal error.
- A graph stores self-edges (a node that lists itself in `edges`). A graph built earlier refuses one
  until you run `kg_cli.py upgrade --force`.
- `kg_cli.py migrate --force` overwrites an existing output file.
- `kg_cli.py query <tool> -` reads the JSON arguments from stdin.

### Changed

- The push gate also checks `git push` run through the PowerShell tool. Before, only the git
  `pre-push` hook caught it, after the push had started, so the refresh commit could not join that
  push and the push failed once.
- The search gate allows a search and gives one notice per session when nothing answers as
  codebase-kg on the server port.
- `kg_cli.py query <tool>` reads stdin only when the argument is `-`. It blocked when stdin was an
  open pipe.
- `kg_cli.py migrate` refuses to overwrite an existing output file unless you pass `--force`.
- `kg_upsert_node` refuses unknown keys, in the node and in its anchor, link and reference items,
  with a did-you-mean hint. The tool schema sets `additionalProperties` to false.
- A link target that is absolute or contains `..` is refused on every write path. An existing one is
  reported as malformed and the peer file is not opened.
- A `covers` pattern outranks the pruned-directory defaults (`build`, `out`, `target`, `dist`,
  `vendor`) at any depth. A leading wildcard such as `**/*.py` still does not descend into
  `node_modules`, `.venv` or `vendor`. The post-edit nudge and the search gate read `covers`, and the
  nudge reads `exempt`, from the graph.
- The `.local.md` key `kg_path` works as an alias for `graph_path` in the hooks.
- The `SessionStart` hook, the shim and the headers helper start the server outside the host's Windows
  job object through WMI, and fall back to a plain detached start.
- An HTTP request whose roots include no local folder gets an error result that tells the client to
  send `X-Codebase-KG-Cwd`. The server no longer asks for roots again.
- The `pre-commit` and `pre-push` wrappers use the first of `py -3`, `python3` and `python` that runs.
- A push that only deletes refs passes the push gate and `pre-push`.
- `pre-commit` reports the old path of a renamed file as a deletion.
- `edits.py` is a facade over `edit_core.py`, `edit_nodes.py`, `edit_delete.py` and `edit_links.py`.
  `hooks/_shell_search.py` holds the search gate's shell-command parsing, and `hooks/_shim_loader.py`
  loads `shim.py`.

### Fixed

- The description scrub no longer deletes `SHA-256` and `UTF-8`.
- The edit gate's `gap_count` counts every coverage gap, not only the listed ones.
- `kg_find_by_path` keeps the leading dot of dot-directories.
- A TCP session answers its in-flight calls before it closes.
- `upgrade` accepts a relative path and refuses a graph with a newer schema.
- Link resolution works for paths that contain `#` or `%`.
- `extra` cannot overwrite the reserved meta keys.
- `--rebaseline` without a source tree keeps the baselines.
- `build` and `query` decode stdin as UTF-8 on Windows.
- `root: .` is normalized to the whole repo.
- Anchor symbols that start or end with a non-word character resolve.
- A write detects a concurrent writer during an edit.
- Search handles Unicode terms. `LIKE` wildcards in an id or kind query match literally.
- An empty token file no longer makes the server answer 403 to every request.
- The spawn lock checks the holder's pid before it counts as stale.
- The pool replaces an idle worker that died.
- A tool exception returns an error result instead of dropping the call.
- A non-ASCII bearer token gets 403 instead of an exception.
- An apostrophe in a Windows profile path no longer breaks the `codex-config` TOML.
- Session-file writes retry on Windows.
- The shim keeps the requests queued during a reconnect when the replay fails to send.
- The post-edit nudge resets its counter when the graph file changes, not only when you edit it.
- Git Bash `/c/...` paths work in the push gate and the search gate.
- The push gate ignores heredoc bodies, and finds `git push` after `if`, `then` and `bash -lc`.
- The search gate honors `root` and the ignored directories for shell searches, and treats a quoted
  pattern that starts with `<` or `>` as a pattern.
- A BOM in `.claude/codebase-kg.local.md` no longer disables the file.
- The git hooks read non-ASCII file names unescaped.

### Removed

- `links.format_target`, `links.LINKS_SPEC_VERSION`, `CodeGraph.is_anchored` and
  `codebase_kg.__version__`.

## [0.14.4] — 2026-10-21 — The server exits with its last session

### Added

- The server exits when the last agent session ends. The `SessionStart` server-start hook registers
  each Claude Code session (`sessions/<session_id>.json` in the cache folder, with the agent's pid),
  and the new `SessionEnd` hook `hooks/kg_session_end.py` unregisters it. A server that has seen a
  registered session exits after `CODEBASE_KG_SESSION_GRACE` seconds (default 300) with no live
  session and no use, so a session that starts soon after keeps it. It drops a session whose agent
  process has exited, which covers a crashed agent and a `SessionEnd` hook that did not finish.
- `mcp/launch/kg_headers.py --start`, which Codex runs on each connect, registers the Codex process as
  `codex-<pid>`. Codex has no `SessionEnd` hook; the server drops the session when that process exits.
- `kg_cli.py server sessions|register|unregister`, for an agent without these hooks.

### Fixed

- A session that started while a newer server build took over the port could record the server as
  needing authentication. The outgoing server deleted its state file before it freed the port, so
  the headers helper found a codebase-kg it could not verify and sent no token. The server now
  deletes the state file after it frees the port, and the helper keeps polling while a codebase-kg
  on the port does not yet verify.
- The `SessionStart` hook reported that the server did not answer after 3 s, but a cold Python
  start takes 2 to 5 s on a loaded Windows machine. The hook and the helper now wait up to 8 s.

## [0.14.3] — 2026-10-14 — Codex uses the shared HTTP server

### Fixed

- Codex could not use the shared HTTP server, because it needs a bearer token Codex had no way to
  read. Every Codex session started its own relay process (`kg-shim`) beside the server, and the
  `codex-config` table could not name anything else. Codex now runs `http_headers_helper`, so the
  table connects it to the server directly and starts no process per session.
- The HTTP server answered only the 2026-07-28 `server/discover` protocol, so a client that opens
  with `initialize`, as Codex does, got -32022 with HTTP 400 and no tools.

### Added

- The HTTP front answers the classic stateless form of `initialize`, `tools/list`, `tools/call` and
  `ping` for protocol versions 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05, with plain JSON
  results, no `Mcp-Session-Id` and `notifications/initialized` answered with 202. The Claude Code
  path is unchanged. A classic `tools/call` takes the session's folder from `X-Codebase-KG-Cwd`,
  because stateless HTTP has no roots request, and returns a tool error when the header is missing.
- `mcp/launch/kg_headers.py` takes `--port`, `--home`, `--graph`, `--cwd` and `--start` as
  arguments, for a client that gives its helper no environment. `--cwd` sends the folder the helper
  runs in, and `--start` starts the server when nothing serves the port.
- On Windows, `--start` starts the server through WMI (`shim.spawn_server_outside_job`). Codex runs
  the helper in a job object that refuses breakaway and kills every descendant when the helper
  exits, so a server started the usual way died within a second.

### Changed

- `kg_cli.py codex-config` prints the HTTP table (`url` and `http_headers_helper`) and takes
  `--port N` and `--home DIR`. `codex-config --stdio` prints the stdio table that the command
  printed before. You paste one table into `~/.codex/config.toml` and run the command again after
  each update, because the path holds the plugin version. `/codebase-kg:setup` step 11 shows both.

## [0.14.2] — 2026-10-11 — Codex support

### Fixed

- Codex followed `mcpServers` in the Claude manifest, loaded the HTTP entry, and could not expand
  `${user_config.server_port}`. Every Codex start logged `invalid port number` three times, and no
  tool ever came from the plugin. The plugin has a `.codex-plugin/plugin.json` with no MCP entry,
  and `.mcp.json` is now `mcp/claude.mcp.json`, named by `mcpServers` in the Claude manifest. A
  checkout of this repo no longer loads it as a project server, so Claude Code in the checkout no
  longer reports `INVALID_CONFIG`.
- Codex ignores the per-hook `if` field, so `hooks.json` started 11 codebase-kg processes for every
  shell command. `hooks/codex-hooks.json`, named by the Codex manifest, starts two: the push gate and
  the search gate. Each script decides for itself whether the command is a git push or a search.
- Codex reports every file edit as `apply_patch`, so the post-edit nudge never ran there. The hook
  now reads the files named in the patch text. A Claude `Edit` or `Write` is handled as before.

### Added

- `kg_cli.py codex-config` prints the `[mcp_servers.codebase-kg]` table that runs the stdio shim.
  Codex starts no MCP server a plugin declares, so you paste the table into `~/.codex/config.toml`
  and run the command again after each update, because the path holds the plugin version.
  `/codebase-kg:setup` step 11 shows it.
- Tests for both manifests, the Codex hooks file, the patch parser and the gates on Codex payloads.

### Changed

- The Codex hooks file has no `Grep`, `Glob` or `PowerShell` entry and no server-start hook: Codex
  has no such tools, and the stdio shim starts the shared server.
- The release checklist has a fifth version file, `.codex-plugin/plugin.json`.

## [0.14.1] — 2026-10-08 — the query skill leaves a repo with no graph alone

### Fixed

- The `query` skill called `kg_search` before it checked that the repo had a graph, so every
  question in an unmapped repo cost a failed tool call. The skill now globs for `code_graph.db`
  (or the `graph_path` setting) first and answers with `Grep`, `Glob` and `Read` when there is none.
  The `no-graph-negative` eval scored 0.50 with the plugin and now scores 1.00.

### Changed

- The self-hosted `.claude-plugin/marketplace.json` is removed. Install from the `alexk413x`
  marketplace: `claude plugin install codebase-kg@alexk413x`.
- The release workflow tags `codebase-kg--v<version>` when a push to `main` carries a version
  with no tag.
- `ruff.toml` pins the lint rules and Python 3.9 as the target, and the code passes them. The one
  behavior-neutral refactor: `_word_pattern` uses `functools.cache` in place of a mutable default.

## [0.14.0] — 2026-10-08 — public release

### Changed

- The plugin is public and installs from the `alexk413x` marketplace:
  `claude plugin install codebase-kg@alexk413x`. That marketplace installs from the `release`
  branch, which `.github/workflows/release.yml` builds from `main` without development files.
- The licence changes from proprietary to the no-resale licence: Apache 2.0 terms plus the
  no-resale and prohibited-use conditions. `EULA.md` is removed.

## [0.13.0] — 2026-10-07 — start and end tools move to the CLI

### Changed

- `kg_stats`, `kg_validate` and `kg_parity_gaps` leave the MCP catalog for every transport: HTTP,
  the shim and a private stdio server. Their definitions cost context in every session, and a task
  runs them once at its start or end. They run through
  `mcp/launch/kg_cli.py query <tool> [json-args]`, which prints the same JSON. The MCP surface is 13
  tools: 7 lookups and the 6 write tools, which stay on MCP.
- The `validate`, `audit`, `build`, `refresh`, `link` and `query` skills run the three with
  `uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" query <tool>` and allow
  that command. A skill or agent definition that lists `mcp__codebase-kg__kg_stats`,
  `kg_validate` or `kg_parity_gaps` must switch to the CLI.
- The `pre-push` hook no longer runs `claude -p "/codebase-kg:refresh"` before it blocks. The
  headless run did nothing whenever the plugin did not load in a print-mode session, for example
  when the plugin is installed only at project scope for another repo: the session reported an
  unknown command, no codebase-kg tools attached, and the hook then reported files "still stale
  after the refresh". A stale push is blocked as before. The block message tells the session or
  the person pushing to run `/codebase-kg:refresh`, commit the graph and push again, as the
  `PreToolUse` push gate already does. `KG_AUTO_REFRESH` and `KG_REFRESHING` are gone;
  `KG_STALE_ACK=<n>` and `SKIP_KG=1` still pass. `git-hooks/install.sh` pins 0.13.0.
- The migrate report names `kg_cli.py query kg_stats` and `kg_cli.py query kg_validate`.

## [0.12.0] — 2026-10-07 — one shared HTTP server for Claude Code

### Changed

- Claude Code reaches codebase-kg over HTTP at `http://127.0.0.1:47821/mcp` instead of launching a
  stdio shim per session. Each open session cost a shim process whether or not it called a tool:
  eight sessions held 317 MB across 18 processes. Over HTTP, an idle server holds 26 MB in one
  process, however many sessions connect. `kg-shim` and the TCP path stay unchanged for Codex and
  other stdio clients, in the same server process.
- The server imports only the standard library. It runs on the base Python with `-I -S`, with no
  venv and no `uv run`, starts in about 0.2 s instead of 2.2-2.4 s, and holds 26 MB idle instead of
  83 MB. It serves MCP 2026-07-28 over HTTP and classic MCP to the shims from one core, and refuses
  any older protocol version over HTTP with `-32022`. Single calls take 4-6 ms instead of 10-12 ms,
  and with 16 agents calling at once the median call is 81-115 ms instead of 147-161 ms.
- `fastmcp` is a dev dependency only. `server.py` keeps the tool definitions;
  `mcp/scripts/gen_catalog.py` writes them to `src/codebase_kg/catalog.json`, which the server sends,
  and a test fails when the two differ. The server checks arguments with pydantic's lax rules, and a
  test compares 79 argument cases with fastmcp's validation.
- The server learns each Claude Code session's repo by asking for its roots on the first tool call,
  and caches the answer per connection. The `headersHelper` runs in the plugin folder and cannot see
  the session's cwd. `CODEBASE_KG_PATH` still names a graph, and a relative one resolves against the
  session's root.
- A server that holds the HTTP port exits after 8 hours with no request
  (`CODEBASE_KG_HTTP_IDLE_TIMEOUT`), not 10 minutes. Claude Code never restarts a server that stopped
  mid-session, so an idle exit would leave the session with failing tools.
- A server exits within 5 s once its state file is gone or names another server. Nothing can
  verify such an orphan, so it would otherwise hold the port with every session refused.

### Added

- Plugin settings `server_port` (default 47821) and `max_workers` (default 8, no upper limit).
  `CODEBASE_KG_PORT` overrides the port for any client, and `CODEBASE_KG_MAX_WORKERS` the pool size.
  A running server keeps the `max_workers` it started with; the README says how to apply a change.
- The shared server runs tool calls on an elastic pool of worker processes, for HTTP and shim
  sessions alike. A worker is a plain Python process of about 21 MB. The pool starts a worker when a
  call finds none idle, up to `max_workers`, queues calls beyond that, and stops a worker after 60 s
  with no call. A worker that crashes or exceeds `CODEBASE_KG_CALL_TIMEOUT` (default 60 s) fails
  only that call. Writes run on the workers too, one at a time per graph, and keep their refusal
  answer and `written` flag. `max_workers` 0 runs calls in the server process. A private stdio
  server, which `kg-shim` falls back to, has no pool.
- `kg_cli.py server status` prints the build, pid and `max_workers` of the server on the port, and
  `kg_cli.py server stop` stops it, so the next one reads the settings afresh.
- `hooks/kg_server_start.py`, a `SessionStart` hook that starts the server when nothing answers
  `GET /health`, or an older build does, and waits up to 3 s. It prints one line only when the port
  belongs to another program or the server does not come up.
- `mcp/launch/kg_headers.py`, the `headersHelper`. While nothing listens on the port it waits up to
  3 s for the server the hook starts. A request without the token gets 403, and Claude Code then
  records the server as needing auth and stops connecting to it.
- `GET /health` reports the service, build, pid and `max_workers`. `POST /shutdown` stops the
  server; it takes that server's own state-file token. A newer build asks an older one on the port
  to stop and takes the port; an older build leaves a newer one running and serves only shims.

### Removed

- The server's venv (`venv-<key>` in `CLAUDE_PLUGIN_DATA` or the cache dir), `CODEBASE_KG_DATA_DIR`,
  and the server's `uv run` launch. Venvs earlier builds made stay on disk; delete them to reclaim
  the space.
- uvicorn, starlette and the `mcp` package from the server process.

### Security

- The HTTP server binds `127.0.0.1` only, refuses a request whose `Host` is not its loopback address
  or whose `Origin` is foreign, and requires a per-user bearer token. It answers a missing or wrong
  token with 403, not 401, which would start Claude Code's OAuth flow. A request body may be at most
  8 MB, and a keep-alive connection idle for 60 s is closed.
- The helper and the takeover send a credential only to a server whose pid and port match a live
  state file of this user. A build name from `/health` must match the format a build has, so a
  reply cannot point the check at a file outside the cache dir.

## [0.11.0] — 2026-10-07 — pre-push blocks on every stale file

### Added

- `mcp/launch/kg_cli.py query <tool> [json-args]` runs any of the ten read tools from a shell and
  prints the same JSON as the MCP tool. It needs only the standard library. `mcp/bench/` compares it
  with the MCP server.

### Changed

- The `pre-push` hook blocks on every stale mapped file, including files the
  push touches. A mapped file is stale when its contents no longer match the
  digest recorded when the graph was built. Before, the hook blocked only on
  stale files the push did not touch and let drift in pushed files through as
  advice. A push publishes the code, so the graph has to match it first. Run
  `/codebase-kg:audit`, then `/codebase-kg:refresh`.
- The block message lists every stale file as a repo-relative path.
- `KG_STALE_ACK=<n>` names the total stale count, not the count of files the
  push leaves untouched. The ack still stops matching when the count moves.
  `SKIP_KG=1` and `git push --no-verify` work as before.
- Before the hook blocks, it runs `claude -p "/codebase-kg:refresh"` headless
  in the repo root, with the stale files listed in the prompt. The run gets the
  graph's MCP tools, `Read(./**)`, `Grep` and `Glob`, and a minimal
  environment. It gets no shell, `Write`, `Edit` or CLI runner, so text in the
  repo cannot steer it into writing or running anything else. Even read-only
  `git` is left out, because `git diff` and `git log` take `--output=<file>`.
  It runs only when `claude` is on `PATH`,
  `KG_AUTO_REFRESH` is not `0`, `KG_REFRESHING` is not set, a pushed ref points
  at `HEAD`, and the graph file has no uncommitted changes. When the run exits
  0 and no mapped file is stale, the hook commits the graph as "Refresh the code
  graph" and exits 1. A pre-push hook cannot add a commit to the push in
  progress, so you run `git push` again. When `claude` fails or times out (900
  seconds), a file stays stale, or anything raises, the hook prints the reason,
  leaves any graph change uncommitted and prints the normal block. Each stale
  push costs one headless model run. `KG_AUTO_REFRESH=0` turns the refresh off.
- A new `PreToolUse` hook, `hooks/kg_push_gate.py`, denies an agent's `git push`
  while any mapped file is stale against `HEAD`. It parses the Bash command, so
  `git -C <dir> push`, chained commands and env prefixes are covered. The reason
  lists up to 20 stale files and tells the agent to run `/codebase-kg:refresh`,
  commit the graph and push again. `SKIP_KG=1` and a matching
  `KG_STALE_ACK=<n>` pass it. `--no-verify` does not, so an agent cannot skip
  the check silently. The hook uses the pre-push hook's staleness comparison and
  fails open on any error. When it denies, the pre-push hook's headless refresh
  does not run.
- The change-set findings (unmapped, deleted and drifted files in the pushed
  commits) stay advisory, `pre-commit` stays advisory, and an error inside the
  check still exits 0.
- `git-hooks/README.md`, `README.md`, `SCHEMA.md` and the setup and refresh
  skills describe the new rule. `git-hooks/install.sh` pins 0.11.0.

## [0.10.0] — 2026-09-28 — retire the kg_stats CLI field

### Removed

- `kg_stats` no longer returns `cli`, and the helpers behind it are gone. The
  skills run the CLIs through `mcp/launch/kg_cli.py` since 0.9.0, and each
  plugin build runs its own server, so no shipped skill reads the field. The
  `codebase-kg-build`, `-export` and `-migrate` console scripts stay: every
  consumer repo's textconv driver runs `codebase-kg-export`.
- The search gate no longer reads the one-key `denied` state that versions
  before 0.8.1 wrote. A session that began before 0.8.1 and is resumed now can
  be denied once more for a search it had already repeated.

### Changed

- The eval suite's mocked tools carry the server's real `tools/list`
  (`evals/mocks/codebase-kg/_tools.json`), and the no-graph case answers with
  the server's real missing-graph error. A test keeps the saved list equal to
  the server's.

## [0.9.0] — 2026-09-28 — tooling for current Claude Code, and no top-level bin/

### Changed — the MCP launchers moved to `mcp/launch/`

claude.ai rejects a plugin with a top-level `bin/` on upload and org sync, and
Cowork does not install it. `.mcp.json` now runs
`${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg-shim` (`kg-shim.cmd` on Windows). The
process model is unchanged: the launcher runs `shim.py` with the system Python,
and the shim connects to one shared server.

### Changed — the server venv lives outside the plugin folder

The shared server's venv is `venv-<key>` in `CLAUDE_PLUGIN_DATA`, or the user
cache directory when that is unset. The key is the third-party dependency set
in `uv.lock`, so an update that keeps the dependencies reuses the venv instead
of building a new one. The server runs as `python -c` with this checkout's
`src` first on `PYTHONPATH`. A shim that started the server waits up to 25 s
(`CODEBASE_KG_SPAWN_TIMEOUT`) before it falls back to a private server, because
the first start after an update builds the venv and took longer than the 10 s
connect budget.

### Changed — the skills run the CLIs through a stdlib runner

`mcp/launch/kg_cli.py` runs `build`, `export`, `migrate` and `upgrade` from any
repo. The skills call it through the Bash tool as
`uv run --no-project --quiet "${CLAUDE_PLUGIN_ROOT}/mcp/launch/kg_cli.py" …`.
Before, the skills asked `kg_stats` for the command. In `/codebase-kg:build`
the repo has no graph yet, so `kg_stats` failed and the `python -m` fallback was
a `ModuleNotFoundError`. Server and store errors print the same runner command.
`kg_stats` keeps its `cli` field for one more release.

The skills pre-approve exactly that command and `rm .kg-export.json`, instead
of any `uvx` or `rm` command, and name `Agent` instead of `Task`.

### Changed — the search gate

- Claude Code starts the gate for a `Bash` or `PowerShell` call only when an
  `if` rule names a search command in it, so `git status` starts no Python
  process. When two rules match one call, one gate process decides.
- Inside a subagent, the gate adds its instruction as context instead of
  denying. A subagent without a codebase-kg tool could never earn credit.
- The gate message names the codebase-kg server's `kg_search`, because other
  plugins ship a `kg_search` that clears nothing here.
- `warn` mode reaches the model through `additionalContext`, and still shows
  the user the message.
- The parser finds a search on its own line after a newline, reads
  `Get-ChildItem -Path`, `-Filter` and `-Include`, and treats an unscoped
  `Get-ChildItem -Recurse` as a search of the working directory.
- The credit-granting hook on codebase-kg calls runs in the background.
- Every hook runs `py -3` when the `py` launcher exists, else `python3`, else
  `python`.

### Changed — the MCP tools

- The server sends `instructions` that say what the tools answer and that they
  apply only in a repo with `knowledge/code_graph.db`.
- `kg_find_by_kind`, `kg_parity_gaps`, `kg_find_by_reference`,
  `kg_find_by_path` and `kg_neighborhood` take `limit` (default 50, up to 1000)
  and `offset`, and return `total`, `truncated` and `next_offset`.
  `kg_validate` caps each issue list at `limit` and reports `issue_counts`.
- Every parameter has a schema description. `kg_upsert_node.nodes` has a typed
  schema, and its description drops from 2,034 to 1,089 characters.
- A refused write returns `isError: true` with the same
  `{"ok": false, "written": false, "error": …}` body.
- The query tools declare `readOnlyHint`, so Claude Code can run them in
  parallel. The writes declare their destructive and idempotent hints.
- A write reads the source tree once for its before and after validations. A
  one-field upsert on a 3,000-file graph takes 3.0 s instead of 5.1 s.

### Changed — skills, docs and manifest

- `setup` is a skill with `disable-model-invocation: true`, so only the user
  starts it.
- Skill descriptions lead with what the skill does. `audit` checks graphs of
  about 25 nodes or fewer itself instead of starting subagents.
- The docs describe the credit gate instead of the old one-denial-per-session
  gate. `SCHEMA.md` has a table of contents, and skills name it by its
  `${CLAUDE_PLUGIN_ROOT}` path.
- The SessionStart notice also reports a graph diff driver that pins an older
  release or a missing plugin folder.
- Tool descriptions and the template use cartographer's v6 graph path.
- `plugin.json` declares `"license": "LicenseRef-Proprietary"`.
- An eval suite for `claude plugin eval` lives in `evals/`.

### Removed

`MultiEdit` from the post-edit hook (Claude Code no longer has the tool), and
`suppressOutput` from hook output (it has no effect on these events).

## [0.8.2] — 2026-09-26 — an upsert can clear verified drift

### Fixed — `kg_upsert_node` could not clear staleness (#25)

`kg_upsert_node` wrote the `node` and `anchor` tables but never `source`, which
holds each anchored file's baseline SHA-256. Only a build wrote it. An agent
that re-read a drifted node and upserted it left the file in
`changed_since_built` and in the pre-push backlog. In one repo an agent verified
10 drifted nodes and upserted them, and still could not push. The only exits
were an export, edit and build round trip with those paths deleted from
`sources`, or skipping the gate with `KG_STALE_ACK`. A new anchor path added by
an upsert also got no baseline, where a build gives it one.

An upsert now keeps `source` in step with the anchors, in the same transaction
as the node:

- Each file an upserted node anchors that has no baseline gets one, hashed the
  way a build hashes it. A file that cannot be read gets no row.
- A node with `"rebaseline": true` has every file it anchors re-hashed. That is
  the per-node form of `build --rebaseline`: it states you checked the node
  against its source. Without it, a recorded baseline never changes, so a
  description edit alone cannot hide drift. The flag must be a boolean, and a
  re-baseline of a file that cannot be read is refused.
- The baseline belongs to the file, so re-baselining a file clears it for every
  node anchored there. The tool description says so: set the flag only after
  checking every node on those files.
- A file no node anchors any more loses its baseline, after an upsert and after
  `kg_delete_node`. The delete preview lists these under `baselines`.

The result lists each `source` row it created, re-hashed or dropped. The refresh
skill now tells an agent to upsert each verified node with `"rebaseline": true`
instead of a round trip or `KG_STALE_ACK`, and keeps the warning that
re-baselining without reading is dishonest.

## [0.8.1] — 2026-09-25 — a session survives a crashed shared server

### Fixed — a crashed shared server took codebase-kg away from every session

The shim relayed bytes until the shared server's socket closed, and then it
exited. One crash of the shared server therefore cost every connected Claude
Code session its codebase-kg tools, and each session got them back only after a
manual `/mcp` reconnect or a restart.

The shim now carries the session across a lost server. It parses the JSON-RPC
it relays, only to track state, and still passes each line through unchanged.
It records the session's `initialize` request and `notifications/initialized`,
and which requests still await a response. When the server hangs up while the
session is still open, the shim:

- answers each request in flight with a JSON-RPC error that carries its id and
  says to retry the call, so no call hangs;
- reconnects the way it first connected, starting a new server if none answers,
  with three attempts and a backoff;
- replays `initialize` and `notifications/initialized` to the new server, and
  drops the new server's `initialize` result, so the session never sees a second
  one;
- sends whatever the session wrote during the reconnect, then resumes.

If no shared server comes back, the rest of the session runs on a private
server, with the same replay. When the session closes its stdin, the shim exits
as before and never reconnects. The server log now appends, so a respawned
server keeps the log of the one that crashed.

### Fixed — a dev checkout and an installed copy shared one server

The state file and the handshake keyed on the plugin version alone. A dev
checkout loaded with `--plugin-dir` and an installed copy at the same version,
or a working tree edited without a version bump, shared one server, which ran
whichever copy's code started first. The server identity is now the version plus
a short digest of the path, size and mtime of every `*.py` in the server
package. It names the state, lock and log files, and the server refuses a
handshake from any other build, so different code never shares a server.

### Fixed — a module could shadow the standard library under the shim

Run as a file, the shim put its own package folder first on `sys.path`, so a
module there that shared a stdlib name would have replaced the stdlib module.
Cartographer lost its shim this way to a `selectors.py` that broke `socket`. The
shim now drops that folder from `sys.path` before any other import, and a test
fails if a module in the package shares a stdlib name.

### Fixed — the gate denied searches it should have let through, and the retry rarely worked

Sessions on an iOS repo drew up to fourteen gate denials each. Replaying all 131
distinct denied shell commands found four causes. With them fixed, 62 of the 131
now pass, and the rest are real tree hunts, which the escape hatch now releases.

- **A flag's value read as a path.** In `grep -A 20 x File.swift`, the `20` was a
  "target" that did not exist, and a missing path reads as "still hunting". So a
  grep of one known file was denied. Value-taking flags are now known per tool
  (grep, rg, ag, ack, fd), including short clusters (`-nA 3`) and `-e`/`-f`,
  after which the first operand is a path, not the pattern.
- **Shell variables read as paths.** `grep x $S/test.log` and `grep x $f` named
  literal `$S/…` paths. An unexpanded operand is now no evidence either way.
- **The escape hatch needed a byte-identical repeat.** Agents reword: they add
  `-maxdepth 4`, widen the path, drop an `|| echo`. Each variant drew a new
  denial. A repeat now matches on what is searched for (grep pattern,
  `find -name` value, Glob pattern). The hatch also stays open for the rest of
  the session instead of alternating deny/allow. The one-slot `denied` record is
  now a bounded list, so two searches denied in parallel no longer evict each
  other. A state file written by an older version is still read.
- **Non-source lookups were gated.** A search that can only find a `.plist`,
  `.xcscheme`, image, or other file no graph anchors, or that is scoped inside an
  `.xcodeproj`/`.xcassets`, is no longer gated. `find` filters AND unless joined
  by `-o`, and `--include`/`-g` filters are alternatives. The gate message now
  says a rephrased retry works.

## [0.8.0] — 2026-09-25 — one server process for every session

### Fixed — every session started its own copy of the server

`.mcp.json` ran `uv run ... codebase-kg` once per Claude Code session, and each
copy is four processes: `uv`, the console-script launcher, the venv trampoline
and the interpreter. Measured on Windows, that is about 140 MB per session for
the same thirteen tools. Ten open agents held forty processes and about 1.4 GB.

`.mcp.json` now runs `bin/kg-shim`, which starts `mcp/src/codebase_kg/shim.py`
with the system Python. It is a shell script on macOS and Linux, and
`kg-shim.cmd` on Windows, which tries the `py` launcher before `python`: a stock
Windows install ships no `python3.exe`, and both `python3` and `python` can be
Microsoft Store stubs, so a bare `python3` lost the tools there. The
shim is stdlib only, about 19 MB, and relays the session to one shared
`codebase-kg --serve` process per machine and plugin version, which it starts on
first use. Two sessions measured 8 processes and 284 MB before, and 7 processes
and 187 MB after. Each further session adds one shim instead of another server.

The shared server listens on 127.0.0.1 only, writes its port and a random token
to a user-only state file in the user cache directory, and refuses a handshake
with the wrong token or version. It exits after 10 minutes with no connections
(`CODEBASE_KG_IDLE_TIMEOUT`). If it cannot be reached within 10 seconds
(`CODEBASE_KG_SHARED_TIMEOUT`), the shim runs a private stdio server for that
session, so a session never loses its tools. `CODEBASE_KG_SHARED=0` always does.

One server serving many repos must never answer from the wrong graph. Each
connection's handshake carries the session's cwd and explicit graph path, and
every tool call resolves from those, including the
`.claude/codebase-kg.local.md` override walked up from that cwd. The server
never reads its own cwd, environment or argv in serve mode. A tool call with no
connection context raises rather than fall back to them. Tests start the server
inside a repo that has a graph, point its `CODEBASE_KG_PATH` at that graph, and
prove no connection sees it.

Plain `codebase-kg`, with no `--serve`, is the same stdio server as before.

### Fixed — the search gate no longer denies searches it documents as free

This fix reached main in c820cd6 without a version bump, so no install has it
until this release. Three bugs in the shell-command analysis broke the gate's
own exemptions:

- A grep alternation such as `grep -n "a\|b" file` was split on the `|` inside
  the quotes, which fabricated a clause and defeated the "already names an
  anchored file" exemption.
- Redirections (`2>/dev/null`, `> out.log`, `2>&1`) were read as path operands.
  They do not exist as files, so an already-located search was gated again.
- `~` was never expanded, so `find ~/.claude ...` resolved under the repo and
  defeated the "aimed outside the repo" exemption.

## [0.7.0] — 2026-09-20 — a node can say where the facts it depends on are documented

### Added — the `reference` table, and schema v4

A code node could not record where a platform fact it relies on is documented.
One consumer file reads a dozen Android framework APIs and carried no reference
URL at all, so when the SDK moves there is nothing to review. `external_link`
cannot hold this: its target is a node in another graph, checked by opening that
graph, and a URL has no node to resolve to.

```
reference(node_id, ord, kind, title, url, path, symbol)
```

`path` and `symbol` are optional and narrow a reference to one file or one
function. They must equal one of the node's own anchors. Anchors are what
`kg_validate` already resolves against source, so a narrowing that equals an
anchor inherits that check; a narrowing that named anything else would be free
text that nobody verifies. The rule is enforced on write — the builder and the
write tools refuse the node, including an edit that removes an anchor and leaves
the reference behind — and `kg_validate` reports `reference_issues` for a row
that reached the file another way. Both count against `ok`.

Three new tools: `kg_find_by_reference(query, kind)` lists nodes by the
documentation they cite, and `kg_add_reference` / `kg_remove_reference` write one
row. `kg_upsert_node` accepts `references`, `kg_node` returns them, a delete
preview lists them, and reference titles are searchable. See SCHEMA.md §13.

### Changed — `schema_version` is 4, and the store reads v3 to v4

`external_link` did not bump the version and `reference` does. The difference is
what an older server does to the rows. It cannot see them, so its next
export → build writes the graph back without them and reports success. At v4 that
server refuses the file and says to update the plugin.

In the other direction nothing breaks. The store now accepts a range: a v3 graph
is a v4 graph with no `reference` table, the reader probes for the table, and
every committed v3 graph opens and behaves as it did. A v3 graph becomes v4 through
`python -m codebase_kg.upgrade`, through any export → build, or when the first
reference is written to it, which creates the table and moves the stamp in place.
An edit that adds no reference leaves a v3 graph at v3.

One consequence to plan for: a repo's vendored textconv driver is pinned to a
plugin version. Once a graph in that repo is v4, a driver pinned below 0.7.0
cannot export it, and `git diff` falls back to `Binary files differ` until
`install.sh` is re-vendored.

### Docs — a release checklist, with the tag step made mechanical

`docs/RELEASING.md`. The tag is not bookkeeping: `install.sh` pins the textconv
driver to it, and a version whose tag was never pushed leaves every `git show` of
a committed graph printing `Binary files differ` with nothing explaining why.
0.5.5 and 0.5.6 both shipped that way.

The checklist calls `claude plugin tag --push`, which builds the tag from
`plugin.json`, checks it against the marketplace entry, and refuses on a dirty
tree. It also makes verification a step of its own — a tag listing proves the ref
exists, not that the pinned URL installs, so the check is a throwaway clone with
the installer run against it.

## [0.6.1] — 2026-09-18 — a vendored comment that broke other people's repos

### Fixed — `git-hooks/install.sh` no longer carries a drive-letter path

A comment explained why the installer uses `--show-prefix` by showing the two
spellings Git Bash produces for the same directory on Windows. One of them was a
literal `<letter>:/Users/...`.

`install.sh` is vendored: consumer repos commit a copy. Two of them have a guard
that greps committed files for exactly that shape, and the comment turned a
branch red in cartographer. The guard is right — it cannot tell an example from a
real machine path, which is the point of having it. The comment now describes the
difference instead of showing it.

Fixing it downstream does nothing on its own: the next re-vendor brings it back.

### Added — a test that no vendored file carries a machine path

`tests/test_vendored_portability.py` checks every file under `git-hooks/`, not
just `install.sh`. All of them get copied into other people's repos, so an
absolute path naming one computer is a defect by construction. This one reached
two repos before a downstream guard caught it.

### Fixed — tags `codebase-kg--v0.5.5` and `codebase-kg--v0.5.6` were missing

Both releases existed as commits on `main` and `install.sh` pinned 0.5.6, but
neither tag was ever pushed. The textconv driver `install.sh` writes is pinned by
tag:

```
uvx --from "git+https://github.com/Alexk413x/codebase-kg.git@codebase-kg--v<version>#subdirectory=mcp"
```

A clone wired while 0.5.6 was current resolved a tag that did not exist. The
probe failed, `diff.codegraph` was left unset, and every `git show` of a
committed graph printed `Binary files differ` with nothing explaining why — git
says nothing when a textconv command cannot resolve, it just falls back.

Both tags are backfilled at the merge commits that carried the version bump:
0.5.5 at `81f44ae`, 0.5.6 at `84f52d0`.

### Docs — integrating into an existing `pre-push` needs more than placement

`git-hooks/README.md` said to add the call near the top. That is necessary and
not sufficient: a shell script exits with the status of its **last** command, so
a wrapper that runs its own gates afterwards overwrites a block with their `0`
and the push goes through silently. Observed in a repo running android-driver
quality gates after the staleness check. The README now shows capturing the
status and re-raising it at the end.

### Housekeeping

The 0.5.5 and 0.5.6 changelog entries had been appended to the bottom of this
file, below 0.1.0. They are back in release order.

## [0.6.0] — 2026-09-18 — the total nobody was showing

A staleness backlog went unnoticed for months in a consumer repo. 126 nodes were
re-read against source; 35 were wrong — mostly missing edges, plus one
description advertising a check the code has never performed. The tool was not
wrong. Nothing ever showed the standing total.

Both git hooks scope to a change set. That is right for per-commit noise and
wrong for a backlog: a file that drifts and is never re-derived is reported once,
in the commit that touched it, and never again. Miss it once and it is invisible.
`kg_validate` computed the repo-wide number and nothing routine ran it.

### Added — one staleness helper, and every caller goes through it

`codebase_kg/staleness.py` holds the comparison. `kg_stats`, `kg_validate`, the
pre-commit hook and the pre-push hook all call it; none of them decides for
itself what "changed" means any more.

This is not tidiness. The digest carries a rule inside it — `content_sha` folds
CRLF to LF, because the builder reads the working tree while the hooks read the
git blob, and on a Windows checkout those differ for every text file — and the
rule was visible only to whoever opened the hashing helper. A hand-rolled check
over raw `sha256(read_bytes())` reported 113 stale files where the truth was 47.
Written back as baselines, those digests would have left every file the fix
"repaired" reading as drifted forever.

The hook keeps a vendored copy, as it does for `content_sha` and the coverage
globs, because it must run in repos with no plugin install.
`tests/test_hook_parity.py` compares the two statement for statement.

### Added — `kg_stats` reports repo-wide staleness

A `staleness` block: `stale_files`, `stale_nodes`, samples of each,
`unbaselined_files`, `unreadable_files`, and `checked`. `kg_validate` returns the
identical block from the same helper, so the tool an agent orients with and the
tool it validates with cannot report different numbers.

`checked: false` when the source tree could not be located. "Nothing drifted" and
"I could not look" are different answers and a bare zero conflates them into the
reassuring one.

`changed_since_built` is unchanged, and `ok` still ignores it. Folding drift into
`ok` would make every graph fail the moment anyone edits a covered file, which is
the false-alarm mode the date-based gate had.

### Changed — pre-push reports the whole repo, and blocks on the backlog

The hook now compares every anchored file against its baseline, not only the
pushed range, and prints the standing total with the nodes it puts in doubt.

It **blocks** on one thing: mapped files that have drifted and that this push
does not touch. Everything scoped to the pushed commits stays advisory.

The split is the design. Drift you are introducing now was already named at
commit time and you are plainly still working on it; blocking on it would fire on
every push that touches mapped code, and a gate that fires on every push is one
people route around permanently. Drift you walked away from is what no change set
will ever mention again. In a repo kept current the backlog is zero and the hook
is silent — which is the answer to this file's own standing objection that a hard
gate gets `--no-verify`'d and then ignored. That objection holds for a gate that
fires constantly, and is met by narrowing what gates rather than by not gating. A
commit is provisional; a push is publication.

Three ways past it, all explicit:

| | |
|---|---|
| `KG_STALE_ACK=<n>` | accept this exact backlog; `<n>` is the count the message prints, so the ack stops matching the moment the backlog moves |
| `SKIP_KG=1` | skip the check, as at commit time |
| `git push --no-verify` | skip every hook |

An unexpected error inside the check is never a block: it reports itself and
returns 0. The `pre-push` wrapper no longer swallows the status with `|| true` —
that is what makes the gate a gate — and now guards against a missing interpreter
or a missing checker instead, which is what `|| true` was really covering.

`/codebase-kg:setup` and `git-hooks/README.md` carry the new wrapper form for
repos that already have a `pre-push`, and say how to keep the reporting without
the gate.

### Changed — pre-commit gains one line

The repo-wide total when it is non-zero. One line, and one line only: the staged
report is correctly scoped and stays that way. Without it the backlog was
invisible at both hooks.

Commit-time remains advisory. Exit status is always 0.

### Not changed, deliberately

- `changed_since_built` still does not count against `ok`.
- Nothing re-baselines on its own. `stamp_hashes` keeps the baselines already on
  record, and `--rebaseline` is still the explicit claim that the descriptions
  were re-checked.

## [0.5.6] - 2026-09-11

### Changed — fastmcp 4

fastmcp 4 splits the transport-heavy pieces out of the default install. For a
stdio server that never serves HTTP, the saving is most of the package:

| | 3.x | 4.0.3 |
|---|---|---|
| venv on disk (`--no-dev`) | 77 MB | 10 MB |
| `import fastmcp` | 1.01s | 0.65s |

That lands on cold start, which was venv creation almost end to end.

Also picks up the pending dependency updates: `hatchling>=1.32.0`,
`astral-sh/setup-uv` v10.0.1, `trufflesecurity/trufflehog` v3.97.4.

## [0.5.5] - 2026-09-11

### Fixed — MCP servers no longer fail during Claude Code startup

A plugin install is a fresh clone with no `.venv`. With `uv.lock` gitignored,
uv re-resolved the whole dependency set on every server launch — roughly 20s
each, 20.1s wall for seven concurrent — against Claude Code's 30s MCP startup
budget. Servers were killed mid-handshake and surfaced only as
`connection closed: initialize response`.

- `uv.lock` is now committed. It is what lets uv skip resolution entirely.
- The server launches with `uv run --project ... --frozen --no-dev`. The
  `--no-dev` matters on its own: uv installs the dev dependency group by
  default, which was pulling pyright and pytest into the runtime venv.

Measured: warm concurrent start 20.1s → 6.5s, cold 46.2s → 34.6s.

## [0.5.4] — 2026-09-06 — the verification that verified the wrong repo

Three fixes to the wiring 0.5.3 introduced. All are the same defect 0.5.3 set
out to remove: a check that passes by testing something other than what it
claims.

### Fixed — `install.sh` configured the caller's repo, not its own

Its header said it wires "THIS clone", but every path was keyed off the caller's
working directory. Run as `sh /path/to/clone/.githooks/install.sh` — which is
exactly what setup's step 10 instructed — it configured whatever repo the caller
happened to be standing in. Reproduced from an unrelated throwaway repo: it set
`core.hooksPath` to a `.githooks` that did not exist there, wrote the textconv
driver, and exited 0.

So step 10 wired and probed the outer repo, then reported the clone as verified.
The installer now anchors on its own location, checks that path is inside a work
tree, and `cd`s to that repo root before touching config.

### Fixed — step 10's clone omitted `.gitattributes`

`sparse-checkout set --no-cone .githooks knowledge` left out the file that routes
the graph to `diff=codegraph`. Without it `check-attr` resolves to nothing and
the diff falls back to `Binary files differ` however correct the wiring is.

Found in a repo where, in one run, the installer's own probe reported JSON and
the verification clone reported binary. A confident false failure, in the
direction that costs most: it tells someone their driver is broken when it works.

### Fixed — step 10 diffed a range that never touched the graph

`HEAD~1 HEAD` is normally the wiring commit. An empty diff proves nothing either
way. It now picks the last two commits that actually touched the graph, and says
so when there is only one.

The recipe also runs the installer from inside the clone and asserts `check-attr`
before reading the diff, so a regression in either fix surfaces as itself rather
than as a confusing binary fallback.

## [0.5.3] — 2026-09-06 — the wiring a clone never got

### Added — `git-hooks/install.sh`, the one command per clone

`core.hooksPath` and the `diff.codegraph.*` settings live in `.git/config`, and
git never clones `.git/config`. So `/codebase-kg:setup` wired the one shell it
ran in, and every other clone of that repo got inert hooks and
`Binary files differ` on the graph — with nothing anywhere reporting it, because
git falls back silently when a textconv command is missing.

The installer is vendored beside the checkers and committed, so a fresh clone
needs exactly one command:

```sh
sh .githooks/install.sh
```

Plain git, POSIX sh and `uv` — no Claude Code and no plugin install. It sets
`core.hooksPath` (refusing to clobber one that points elsewhere), `chmod +x`es
the four hook files, registers the three `diff.codegraph.*` settings, and then
runs the driver against the real graph rather than trusting the value it just
wrote. Idempotent: a second run changes nothing.

`KG_VERSION`, `KG_SOURCE` and `KG_TEXTCONV` override it per clone without
editing the committed file.

The driver is probed before it is configured, and a driver that fails is left
unset — including one an earlier run wrote. A broken textconv does not degrade
to `Binary files differ`; git aborts with `fatal: unable to read files to diff`.
An unreachable driver is worse than no driver.

### Fixed — the textconv command was machine-local

Setup wrote `uvx --from ${CLAUDE_PLUGIN_ROOT}/mcp codebase-kg-export` into
`.git/config`, where `${CLAUDE_PLUGIN_ROOT}` had already expanded to a
version-stamped local cache path. It resolved on exactly one machine, and broke
there on the next plugin update.

It is now a tag-pinned remote, which means the same thing everywhere:

```
uvx --quiet --from "git+https://github.com/Alexk413x/codebase-kg.git@codebase-kg--v0.5.3#subdirectory=mcp" codebase-kg-export
```

`--quiet` is load-bearing — without it uv prints resolution lines into the body
of every diff. A tag, never a branch: this runs on every diff of the graph and
must not change under the repo silently. Setup stamps the version it shipped
with, after checking the tag is actually published.

`diff.codegraph.cachetextconv` is now conditional on a git identity existing.
Its cache lives in a notes ref, and without an identity git fails the whole diff
rather than falling back — a worse outcome than no caching.

### Fixed — setup verified the textconv driver in the shell that had set it

Step 9 ran `git diff` one line after `git config`. That passes no matter how
machine-local the value is, which is exactly how the command reported the driver
as live in a repo where every other clone saw `Binary files differ`.

It now verifies from a throwaway clone with its own empty `.git/config`, so the
only thing that can make it pass is the committed installer.

### Fixed — the shipped hook templates were committed non-executable

`git-hooks/pre-commit`, `pre-push`, `kg_pre_commit.py` and `kg_pre_push.py` were
all `100644` in this repo. `cp` preserves the source mode, so a repo wired from
a POSIX plugin cache inherited hooks git would skip. Same defect as below, one
level up — a test now pins the modes.

### Fixed — setup did not check the committed exec bit

A hook committed as mode `100644`, the normal outcome of writing it from
Windows, is skipped by git on macOS and Linux with no message at all. `chmod +x`
does not fix it from Windows either, where `core.filemode` is false and only the
index travels. Setup now reads `git ls-files -s` and corrects the mode with
`git update-index --chmod=+x`; the installer names any file still committed
non-executable.

### Added — a `SessionStart` notice for an unwired clone

`hooks/kg_session_start.py` prints one line naming the install command when this
clone has the committed checkers but no `core.hooksPath` or no
`diff.codegraph.textconv`.

**It prints and does nothing else.** Git leaves `.git/config` out of a clone on
purpose: cloning a repo must not be able to make it execute code, and
`core.hooksPath` is the switch that makes a repo's vendored `.githooks/*.py`
run. Wiring it automatically routes around that protection. A plugin the user
installed may suggest; it may not decide. This is now locked design decision #11.

Silent unless all of: inside a git work tree, the graph exists, a hooks dir with
both vendored checkers exists, and one of the two settings is unset. Never fires
when `core.hooksPath` already points somewhere else — that repo made a
deliberate choice, and nagging it toward clobbering its own config is worse than
saying nothing.

## [0.5.2] — 2026-09-06 — the gate reads the command, not just the word `grep`

### Changed — the search allowance is flat

A query granted one search per file its answer named, plus a buffer. Those files
are located searches, which are free — so the grant scaled with the one quantity
that cannot consume it, and an answer naming three files bought six searches to
cover three accesses that already cost nothing.

The allowance is now a flat `gate_credit` (default 3), and it is for the
opposite case: what the answer did NOT name. A partial answer leaves a remainder
the graph does not know about, and finding it takes exactly the unlocated
searching this pays for.

`anchors_named` goes with the scaling it existed for, and so does the
`PostToolUse` pass on the codebase-kg tools: it existed to read the answer,
nothing reads the answer, and the `PreToolUse` pass already grants the same.
Four hook entries become three.

### Fixed — a heredoc body is data, not commands

A commit message that discusses `grep` was read as a search, so writing about
this feature was denied by it. A heredoc is a closed lexical rule rather than
general shell grammar — `<<WORD` opens one, a line equal to WORD closes it — so
stripping the bodies before analysis is a dozen lines, not a parser.

Splitting clauses now treats a newline as the separator it is. Without that a
search on its own line stayed attached to whatever ran above it and was never
seen, which the heredoc tests caught.

### Fixed — a shell search is scoped to this repo, and only when it is a search

The gate resolves the repo once, from the session, so it had no way to tell what
a shell command was actually doing. `Grep` and `Glob` answer three questions
through `tool_input["path"]` — which repo, reading what, and is the file already
named — and none of them reached a command string. Everything below was denied:

- `cd other-repo && grep -rn x .` — another repo, which this graph cannot answer
  for. The worst of the four: the gate refused a search using a map of somewhere
  else.
- `cat f | grep x` — reads a pipe, never the tree.
- `grep -m1 version pyproject.toml` — names one file, so the question the gate
  asks is already answered.
- `gh pr merge && ... && grep x f.json` — a `PreToolUse` hook allows or denies
  the whole call, so one incidental clause took an unrelated merge down with it.

One rule now covers all four, and it is the rule `Grep` already followed: gate a
search aimed at the mapped tree that has not already located its file. It is
strictly a narrowing, so a real repo-wide search is still denied.

Two bugs found while testing it, both of which would have made the fix worse
than the problem:

- `shlex.split(posix=True)` reads a backslash as an escape, turning
  `C:\Users\me\repo` into `C:Usersmerepo` — a path resolving nowhere, so a
  search of another drive read as a search of this one. Splitting with
  `posix=False` and stripping quotes by hand keeps Windows paths intact.
- `find <path> -name x` collects predicates after its paths, so `-name`'s own
  value was counted as a path. It does not exist, a missing path reads as "still
  hunting", and the located-search exemption never applied.

## [0.5.1] — 2026-09-06 — one slash entry per feature

### Changed — the thin commands are gone; each feature is just its skill

Every feature shipped twice in the slash menu: `/codebase-kg:refresh` (a command)
and `/codebase-kg:kg-refresh` (the skill it immediately delegated to). Thirteen
entries for seven features.

There is no way to hide either one. Skill frontmatter carries `name`,
`description`, `allowed-tools` and `version` and nothing for visibility, and
auto-discovery lists everything it finds — so the only control is not shipping
the duplicate.

The six thin commands are deleted and their skills renamed `kg-refresh` →
`refresh`, `kg-build` → `build`, and so on. The slash name comes from the
skill's *directory*, so the short names survive the deletion, and every existing
`/codebase-kg:refresh` reference — including the ones the hooks print — still
resolves. Nothing was lost with the commands: their scoping already lived in the
skills, and a skill auto-triggers on its description where a command never did.

`setup` stays a command. It has no skill, being a fixed procedure with no
judgement in it, so it was never duplicated.

The one real cost is `argument-hint`, the menu affordance that showed what a
command takes. Skills have no equivalent; arguments still pass.

`test_plugin_surface.py` now asserts the invariant rather than the old pairing:
no name appears as both a skill and a command, a skill's directory matches its
frontmatter `name`, and every `/codebase-kg:x` reference in any document
resolves to something that exists.

## [0.5.0] — 2026-09-06 — the gate keeps asking, and the digest means something

### Changed — the search gate keeps asking instead of standing down

0.4.0's gate denied one search per session and then stood aside. An agent paid
that toll once and grepped freely for the rest of the turn, which is most of a
turn, so the gate was a formality rather than a habit.

It now denies every search aimed at mapped code, and there is no force flag: a
PreToolUse hook cannot add an argument to `Grep`, and a self-declared override
is a rubber stamp an agent learns to always pass. Three ways through, each
inferred from what the agent actually did:

- **A query buys credit** — one search per distinct file the answer named, plus
  `gate_credit` as a buffer (default 3, per-repo). The grant is `max`, not `+`,
  so five cheap answers naming nothing are worth 3 rather than 15, and a small
  answer never lowers an allowance a bigger one already earned.
- **A located search is free** — a search already scoped to a file the graph
  anchors is never gated and spends nothing. A directory still is; that is where
  you look when you do not know the file.
- **Repeating insists** — the identical search after a denial always passes.
  That is the escape hatch for unmapped code, and it is what makes the gate
  unable to strand anyone.

The anchor count is uncapped on purpose: it is not a guess the hook is making,
it is how many files the graph itself just named.

### Fixed — the source digest was unusable on Windows

The builder hashes the working tree; the git hooks hash the blob. On a repo with
`text=auto eol=lf` checked out on Windows those are never the same bytes, so
every mapped text file compared unequal and `changed_since_built` fired on all
of them. The signal carried no information at all — which is worse than the
`A`/`D`-only check it replaced, because that one at least stayed quiet.

`writer.content_sha` folds CRLF to LF before hashing, and the vendored hook
carries the same rule beside its copy of the coverage block. A line ending is
not something a description can be wrong about.

This invalidates every baseline written by 0.4.0: the first refresh after this
change re-hashes them, and until then the affected files report as drifted.

The unit tests could not have caught it. They wrote LF fixtures, where the two
readers agree by accident. `test_drift_check.py` now builds a repo that stores
LF and checks out CRLF, and `test_hook_parity.py` holds the two copies of the
digest rule together the way it already holds the coverage block.

### Fixed — `kg_stats.cli` was wrong in the only configuration that ships

`cli_invocations` resolved the package root by looking for a `pyproject.toml`
beside the package. That is true in a source checkout and false under
`uvx --from <plugin>/mcp`, where the package lives in a venv — so the field added
to give skills a runnable command handed them a bare `codebase-kg-build`, which
is on no skill's PATH. The test only ever exercised the checkout.

`package_root()` now tries three things in order: the repo checkout, the
directory the distribution records in PEP 610 `direct_url.json` (what `uvx --from`
leaves behind), and `CLAUDE_PLUGIN_ROOT`. Verified against a real uvx install
from a copied plugin cache, not just the checkout.

### Fixed — `setup.md` step 7 prescribed an attribute that breaks multi-graph repos

It said to add `*.db binary diff=codegraph`. Git applies the last matching
pattern, so in a repo that already routes `*_driver_graph.db` or
`*cartographer_graph*.db` to their own exporters, that line captures them too and
renders them through the wrong one — an error on every `git show`, not a diff.
Step 7 now reads `git check-attr` first, leaves correct wiring alone, and adds
only the specific path when other `.db` files exist.

### Fixed — the export CLI required the repo root as its cwd

`export.py` defaulted to a relative `knowledge/code_graph.db` with no parent
search while the MCP server had always walked up, so every skill instruction that
runs the exporter carried an unwritten "from the repo root" precondition. The
walk-up lives in `store.discover_graph` and is shared rather than copied. An
explicitly named path is still taken as given.

### Changed — `commands/refresh.md` stops restating the skill

The two write paths were explained in the command, the skill, `skills/README.md`
and `SCHEMA.md` §7.1. The command now points at the skill, which is what "thin →
skills" meant.

### Fixed — the last four pyright errors

`test_links.py` called `.links` on `CodeGraph.node`'s `Node | None`. A `node_of`
helper asserts the node exists, so a missing one fails as a named assertion
rather than an `AttributeError`.

## [0.4.0] — 2026-09-06 — the graph gets consulted first, and one command wires the repo

### Added — a PreToolUse search gate

`hooks/kg_search_gate.py`. The graph was complete, indexed, committed, and unused: nothing made an
agent reach for it, so `Grep` re-derived the map every session — slower than the graph, and blind to
the components a search string does not appear in. Documentation did not fix this, because an
instruction that competes with a habit loses.

The gate denies the **first** `Grep`, `Glob`, or shell `grep`/`rg`/`fd`/`find -name` of a session,
with the instruction to query `kg_search` / `kg_node` / `kg_neighborhood` first, then stands down for
the rest of that session — complied with or not. Any codebase-kg MCP call stands it down too, so an
agent that already started at the graph never sees it.

Three properties, in this order:

- **It cannot strand an agent.** One interruption per session, spent before the message is emitted so
  a failure between the two cannot re-gate the next search. A malformed payload, an unreadable graph,
  or an unwritable state file all fail *open*. No search is permanently blocked: if the graph does
  not cover it, run it again.
- **It fires on the search, not the neighbors.** Shell detection is deliberately narrow — a false
  positive denies unrelated work — so `find` and `Get-ChildItem` count only with a name/path filter,
  and an ordinary `find . -type d` does not.
- **It stays out of repos it has no business in.** No graph, `SKIP_KG` set, `search_gate: off`, or a
  search scoped outside `root` or into an ignored dir, and it is silent.

`search_gate` (`block` | `warn` | `off`) and `gate_shell_search` join the per-dev
`.claude/codebase-kg.local.md`. `search_gate: off` arrives at the hook as a bool, because the
frontmatter parser coerces `off` — handled, since the alternative is a setting that reads as unknown
and silently stays on.

Ships with the plugin. There is nothing to install per repo.

### Added — `kg-query`, the skill the search gate hands off to

The gate denies a search and instructs the agent to run `kg_search`, then `kg_node` /
`kg_neighborhood`, then read the anchored files. No skill owned that workflow, no description
triggered on "where does the feed ranking live", and `kg_neighborhood` and `kg_find_by_link` were
registered, tested, documented in the README, and named in **no** skill's `allowed-tools` — so the
gate interrupted an agent and handed it to nothing.

`/codebase-kg:query` and `skills/kg-query` are that handoff: locate through the index, expand through
the neighborhood, confirm in the source, and report any stale map you crossed on the way. Read-only
by construction — it has no write tools.

### Fixed — the CLIs the skills instruct are now runnable outside the plugin

Every skill's build step said `python -m codebase_kg.build`. That works inside the plugin's own
checkout and nowhere else: a target repo has the plugin but no importable `codebase_kg`, so the
instruction was a `ModuleNotFoundError` at the moment a skill had finished its real work. The
`uvx --from <plugin>/mcp` form would have worked, but a skill cannot build it — `CLAUDE_PLUGIN_ROOT`
is not set in the shell a skill's Bash runs in, and the console scripts are not on PATH.

`codebase-kg-build` and `codebase-kg-migrate` join `codebase-kg-export` as entry points, and
`kg_stats` now reports a `cli` field carrying the invocation that works *in this repo* — the
`uvx --from` form from a source checkout, the bare console script from a wheel install. The server is
the one component that knows where it was loaded from, so it answers rather than the caller guessing.
The skills read it before running anything.

### Fixed — the staleness checks read status `M`, and the digests they never opened

`analyze()` split a change set into `A` (source nothing anchors) and `D` (anchored source that is
gone) and dropped everything else. A real change set is mostly `M`, so both hooks were silent
through the drift that actually accumulates. On one repo that let a graph fall 48 commits behind:
the check would have named the 27 new files and said nothing about the 47 modified ones — two
thirds of the drift. The `source` table of SHA-256 digests, written on every build and documented in
SCHEMA.md §6.3 as the thing that makes a green `kg_validate` mean something, was read by neither
hook.

Two changes, one bucket each:

- **A modified file that no node covers is now reported.** Keying the gap bucket on `A` meant a file
  that predates the graph was invisible forever — it is never "added" again, so it was never
  mentioned again.
- **A modified file that *is* mapped is compared against its recorded digest.** A mismatch is the
  `changed_since_built` signal, scoped to the change set: the anchor still resolves, so nothing else
  in the toolchain notices, but the description may no longer fit.

Digests come out of git, never off disk — the index (`:path`) at commit time, the pushed tips at
push time, one `git cat-file --batch` for the whole set. Reading the working tree would have
compared a push of a branch that is not checked out against whatever happened to be on disk. A file
with no baseline is not reported: absent evidence reads as "no baseline", never as "unchanged".

`read_graph` and `analyze` now return `NamedTuple`s (`Graph`, `Findings`) rather than bare tuples,
so the next field is an addition instead of a break.

### Changed — `/codebase-kg:setup` replaces `install-hooks` and `setup-diff`

Two commands to wire one repo left the textconv driver reading as optional, and it is not: without it
`git diff` says "Binary files differ" and a reviewer takes the commit message on faith. One
idempotent command now does the git hooks, the `.gitattributes` attribute, and the textconv driver,
and is safe to re-run to repair the wiring.

## [0.3.0] — 2026-09-06 — write tools, and hooks that actually fire

### Added — write tools, so a one-field fix is not a whole rebuild

Four MCP tools: `kg_upsert_node`, `kg_delete_node`, `kg_add_link`, `kg_remove_link`. Nine read-only
tools became thirteen.

An agent cannot edit SQLite, so every change went through `export → edit the JSON → build`. That
round trip is genuinely good for bulk work and absurd overhead for "change one node's description" —
and it left a scratch JSON in the repo root that somebody had to remember to delete. The absence of
write tools was the gap; the scratch file was a workaround for it.

**The round trip stays.** It is still the path for a parity sweep, a restructuring, or anything where
reading the diff before applying it is the point. Every tool description says which is which, and the
eleven docs describing the loop now say so too.

Three properties, all in the new `edits.py`:

- **Atomic.** The mutation runs against a private copy of the file inside one transaction, and the
  copy replaces the original only at the end — the same mechanism `writer.build` already used. A
  CHECK violated by the third of five nodes leaves the committed graph byte-identical: not rolled
  back, *never opened for writing*. It also keeps `CodeGraph` strictly read-only, so a bug in an
  edit still cannot mutate the artifact.
- **Validated, not merely constrained.** The CHECKs reject a malformed row; they cannot see that a
  delete stranded the counterpart the peer graph links back to. `kg_validate` — the same function
  the tool calls — runs against the copy, and the write is refused if it introduced a finding the
  graph did not already have. The test is *no new findings*, never *clean*: a real graph carries
  findings, and demanding zero would lock the tools out of the graphs that most need editing.
- **Reported.** Every call returns the rows it touched, field by field, before and after. That is
  the diff review the export path gave for free, and a tool that mutated silently would remove it.

A delete says what it takes before it takes it. `dry_run` defaults to true and lists the anchors,
outbound edges and external links that cascade, plus the inbound edges that `ON DELETE RESTRICT`
blocks it on — those need an explicit `cascade_inbound`.

`writer._fts_text` and `writer._replace` became public (`fts_text`, `replace_file`) so the edit path
and the build path cannot drift on how a node is indexed or how a new file lands. `server._open_peer`
moved to `tools.open_peer`, because a write judged by a validation run that skipped the peer would
accept the one thing that check exists to catch.

### Added — the staleness check runs at commit, not only at push

`pre-push` compares against the upstream branch. Once you have pushed, that range is empty and the
check reports nothing — which is exactly when someone thinks to look at it. A repo can drift a whole
session's work past the graph and be told nothing at any point.

`pre-commit` asks the same question of the staged change set. Staged-against-HEAD is a comparison
that is always available, and the commit needing the graph update is still the one in front of you.

`kg_pre_commit.py` imports the coverage rule from `kg_pre_push.py` rather than repeating it, so there
is one implementation to keep in step with `codebase_kg/coverage.py`.

**Neither hook refreshes, and neither can.** `/codebase-kg:refresh` maps changed files to nodes,
hands a JSON diff to a person to read, and decides what to add, edit or remove. A shell hook has no
way to make those calls, and one that wrote its own guess into the graph would be manufacturing
knowledge rather than recording it. The hooks say the graph needs attention; a person refreshes it.

Advisory and never blocking, like the hook beside it — a gate that stops a commit gets bypassed with
`--no-verify` and then ignored. On by default, silenced with `SKIP_KG=1` when a change deliberately
outruns the graph.

### Fixed — `root: "."` silenced both hooks while the graph validated clean

A graph whose `meta.root` was `.` rather than the empty string disabled the post-edit nudge and the
pre-push staleness check completely. Both guard on `rel == root or rel.startswith(root + "/")`, and
`.` is truthy while being a prefix of no repo-relative path — so every file was discarded before any
check ran. Installed, executable, correctly wired, and mute.

It hid because the two surfaces treat `root` differently. The package **joins** it (`repo / "."` is
`repo`), so `kg_validate`, `kg_stats` and coverage all reported the graph healthy; the hooks
**compare** it as a string prefix, where the same value matches nothing. A real repo ran this way
with 198 anchored files and no hook output at all.

`Meta.__post_init__` now folds `.` to `""` on construction, so no newly built graph can carry it, and
a rebuild repairs an existing one. Both vendored copies gained an identical `norm_root()` for the
graphs already committed, with parity tests asserting the two do not drift — the same guarantee
`IGNORE_DIRS` has.

## [0.2.3] — 2026-08-01 — the untested surfaces, tested

Coverage across everything shipped: **89% → 92%**, 304 → 394 tests. The headline number moved a
little; what moved a lot is where the coverage is.

| | before | after |
|---|---|---|
| `hooks/kg_post_edit_check.py` | **0%** — never imported | 96% |
| `hooks/_config.py` | 64% | 99% |
| `codebase_kg/server.py` | 82% | 95% |

The post-edit hook runs after every `Edit`/`Write`/`MultiEdit` in every repo that installs the
plugin, and no test had ever imported it — `coverage.py` reported it as `never imported` while the
package around it sat at 91%. The most-run code in the plugin was the least tested.

### Fixed — one typo in `.local.md` silently disabled the hook forever

Found by the new tests. `nudge_every` goes straight into `int()`, and `main` swallows every
exception so an advisory hook can never break an edit. Together those meant `nudge_every: evry`
raised, got swallowed, and the hook went permanently silent for that repo — no nudge, no error, no
way to notice. That is the same invisible-disable the frontmatter comment-strip exists to prevent.

`_as_int` now falls back instead of raising, for both the config value and the on-disk counter. A
typo costs the setting, not the feature. Falsy still means "unset" — the fix is to the crash, not to
the semantics.

### `/codebase-kg:setup`, tested through real git

The exporter had unit tests and still shipped broken for the one use that matters, because nothing
ran it the way git does: git spawns the textconv command itself, with no shell in between, and reads
its stdout as bytes. `test_textconv.py` configures a genuine repo exactly as the command documents,
then asserts on what `git diff`, `git show` and `git log -p` actually print — including under
`PYTHONIOENCODING=cp1252`, which is the reported failure reproduced on any platform.

Two things it pins that are easy to get wrong:

- `git show <rev>:<path>` does **not** go through textconv — it is a blob dump. Asserting on it looks
  like it works, because descriptions are UTF-8 text inside the SQLite file and a substring check
  passes against the raw bytes while proving nothing.
- Without the driver, git says `Binary files … differ`. That baseline is asserted too, so the
  rendering tests cannot pass for the wrong reason.

### Also

- Every MCP tool is now invoked through `mcp.call_tool`, the surface an agent actually reaches.
  `test_server.py` proved the eight tools were *registered* and `test_tools.py` proved the query
  functions were correct; the two-line wrapper joining them was uncovered on all eight, and it is
  the only place a swapped argument or a missing `_open_peer` could live.
- `kg_search` returns `results` while `kg_find_by_kind` returns `nodes`. Pinned as a test rather
  than fixed — renaming either changes what every already-built agent reads.
- `hooks/_config.is_source_file` remains extension-based rather than `covers`-aware, now asserted
  explicitly so it reads as a decision rather than drift.

## [0.2.2] — 2026-08-01 — the declaration outranks the guess

Three defects found by using 0.2.1 on a real repo, all of the same shape: something the plugin
*assumed* quietly overruling something the repo *said*.

### Fixed — `covers` was outranked by a hardcoded directory deny-list

0.2.1 moved coverage from inferred to declared, and then let `IGNORE_DIRS` — `.git`, `.github`,
`.githooks`, `node_modules`, … — veto the declaration. A repo whose `covers` named `.githooks/*`,
with nodes anchored on those files, got no coverage credit for them at all:

- `tools.walk_sources` pruned the directory *before* `classify` ran, so those files were neither
  `covered` nor `gap`. They were absent — the fifth, invisible bucket that `coverage.py` opens by
  promising cannot exist. Measured on the reporting repo: `110 covered`, rising to `112` once the
  declaration was honoured.

  `out_of_scope` does **not** move, and the expectation that it would (`184 → 182`) misread the
  bug. `classify` computes it as `len(files) - len(in_scope)`; a pruned file is missing from both
  terms, so it was never counted as out-of-scope in the first place. Honouring the declaration adds
  it to `files` *and* to `in_scope`, leaving the difference unchanged. A drop there would have meant
  something else moved — the correct signature of this fix is `covered` rising alone.
- `kg_pre_push.is_source` checked `IGNORE_DIRS` one line above a docstring stating that a `covers`
  declaration "wins outright". It did not.

Both now consult the declaration first. `coverage.declared_roots()` extracts the directories a
pattern names literally, and the walk keeps those while still pruning everything else — so a repo
that declares `.githooks/*` gets those files counted without dragging `node_modules` back into
every walk. A pattern that opens with a wildcard (`**/*.py`) lifts no prune, by design.

`hooks/_config.is_source_file` (the post-edit nudge) is **not** covers-aware and still decides by
extension. It is a heuristic for when to suggest a refresh rather than a counted report, so the
stakes are lower — but it remains the one surface with its own notion of "source file".

### Fixed — `codebase-kg-export` crashed on any non-UTF-8 stdout

Descriptions routinely contain `—`, `…` and `→`. On Windows a piped stdout defaults to the ANSI
code page, which encodes none of them, so the exporter died with `UnicodeEncodeError` *after*
doing all its work. Git's textconv driver pipes exactly that stdout, which made
`/codebase-kg:setup` fail on every repo with a committed graph — and the only workaround was
prefixing `PYTHONIOENCODING=utf-8`, which git gives you nowhere to put.

New `cli.py`: `use_utf8()` on every CLI entry point, and `write_out()` for the exporter, which
writes UTF-8 bytes straight to `stdout.buffer` because for textconv the bytes *are* the product.
`build.py` had the same latent crash on its `… and N more` line and is fixed with it.

### Fixed — a schema mismatch gave the same advice in both directions

"Rebuild it with /codebase-kg:build" was correct for a graph *behind* the server and actively
harmful for one *ahead* of it — it sent you to regenerate a good file with a stale plugin, which
reproduces the mismatch and discards whatever the newer schema recorded. Older graphs are now
pointed at `python -m codebase_kg.upgrade`; newer ones at updating the plugin.

### Also

- `tools.IGNORE_DIRS` was a **third** copy of the list, guarded by nothing. `test_hook_parity.py`
  compared the other two and was written precisely because they had drifted; it now covers all
  three.
- Version bumped so a reinstall is observable. `/plugin` reinstalling an identical version reports
  success and changes nothing, which is indistinguishable from a fix that did not land.

## [0.2.1] — 2026-07-31 — coverage is declared, and drift is detectable

**Schema v3.** Existing graphs upgrade in place with `python -m codebase_kg.upgrade` — every node,
anchor and edge is preserved verbatim. A v2 file is refused by the store until it is upgraded,
rather than being read with two of its answers silently missing.

That is a breaking change carrying a patch version, deliberately: the plugin has a single user and
four repos, all of which upgrade with one command. Read the number as bookkeeping, not as a promise
that a v2 graph still loads — it does not. Once anyone else depends on this, a schema bump gets a
minor version.

### Fixed — a file type with no coverage was invisible, not merely uncovered

`uncovered_sources` derived the set of "source extensions" from the extensions the graph *already*
anchored. That is language-agnostic and it is **silent by construction**: a category with zero
coverage contributes zero extensions, so it was never examined and never reported.

Measured on the RPN calculator, where all 142 anchors were `.kt`:

| | files | uncovered | reported before? |
|---|---|---|---|
| `.kt` | 92 | 1 | ✅ |
| `.xml` | 34 | **34** | ❌ |
| `.kts` (Gradle) | 3 | **3** | ❌ |
| `.properties` | 5 | **5** | ❌ |
| `.toml`, `.pro` | 2 | **2** | ❌ |

`kg_validate` reported one missing file and returned otherwise clean, on a graph that described none
of the build configuration. No question you could ask it would have said so.

Coverage is now **declared**, via `meta.covers` / `meta.exempt` (glob patterns, gitignore-flavoured).
Every file under `root` lands in exactly one bucket — `covered`, `gap`, `exempt`, `out_of_scope` —
so there is no invisible state left. `exempt` records a deliberate decision, which previously looked
identical to an oversight.

A graph with no declaration keeps working and keeps reporting what it can, but says
`coverage.declared: false` with an explicit warning that the answer is incomplete. An incomplete
check that admits it is a different thing from one that looks clean.

The pre-push hook reads the same declaration out of the graph, so the three surfaces that had three
different notions of "source file" (inferred extensions, a hardcoded deny-list, and the post-edit
hook's own list) now agree.

### Added — source baselines, so a green check means something

The `source` table records a SHA-256 of each anchored file as it stood when the graph was built.
`kg_validate` reports `changed_since_built` when the working tree no longer matches.

This closes the gap the anchor check cannot: a refactor that keeps a class name and rewrites its
body passes "symbol still found" cleanly while making the description false. 142/142 anchors
resolving never meant the descriptions were accurate — now there is a signal that distinguishes them.

Two decisions keep it honest:

- **Drift does not set `ok: false`.** It means "go look", not "something is broken". Folding it in
  would fail every graph the moment anyone edited a covered file — the false-alarm failure mode of
  the date-based gate 0.2.0 removed.
- **A rebuild does not silently re-bless nodes nobody re-read.** Baselines survive the
  export → edit → build round trip, so untouched nodes keep flagging. `--rebaseline` is the explicit
  way to assert "I have re-checked these", and it shows up in review as a `sources` change.

### Added — readable diffs for the committed database

`.gitattributes` now marks the graph `diff=codegraph`, and `/codebase-kg:setup` configures a
textconv driver so `git diff` / `show` / `log -p` render the graph as its JSON export instead of
`Binary files differ`. What is committed is unchanged; a clone that skips the setup sees the old
behaviour rather than an error. Merge-conflict resolution via export → merge → rebuild is documented
in [`docs/REVIEW.md`](docs/REVIEW.md), and works because the build is byte-deterministic.

### Added

- **`python -m codebase_kg.upgrade`** — in-place v2 → v3, with `--covers` / `--exempt` to declare
  coverage at the same time. Reads the old shape with raw sqlite3 rather than loosening the store's
  version check for every reader.
- **`codebase-kg-export`** console script — git's textconv driver invokes a command, not a module.
- `build --rebaseline`, `build --source-root`, `build --no-hash`.

### Changed

- `kg_validate` replaces `uncovered_sources` with a `coverage` object (`declared`, `covered`,
  `gaps`, `exempt`, `out_of_scope`) and adds `changed_since_built`.
- `tools.uncovered_sources()` → `tools.coverage_report()`.
- `codec.from_dict()` returns `(meta, nodes, sources)`; `codec.to_dict()` takes an optional
  `sources` map. This is what makes the round trip lossless now that baselines exist.

## [0.2.0] — 2026-07-30 — the graph is a committed database

**Breaking.** The per-repo artifact changes from `knowledge/KNOWLEDGE_GRAPH.md` to a committed
`knowledge/code_graph.db` (SQLite). Every repo migrates once —
`python -m codebase_kg.migrate knowledge/KNOWLEDGE_GRAPH.md` — see [`docs/MIGRATION.md`](docs/MIGRATION.md).
The MCP tool names (`kg_*`) and the plugin name (`codebase-kg`) are deliberately **unchanged**.

### Fixed — a wide-table graph loaded as a single node

The pre-0.2 loader only understood the vertical key/value node table. Real graphs also use a wide
one-row-per-node form (`| id | kind | anchors | summary | edges | … |`), and against one of those the
loader read every row as a node called `kind` — collapsing the whole graph to **one** unusable node,
so every `kg_*` tool silently returned nothing for that repo. Measured against a real 93 KB graph:
1 node before, **162** after. The migration parser handles both shapes.

This was not a hypothetical: it had been shipping. The plugin's own fixtures were all vertical, so
the test suite passed throughout.

### Fixed — a rebuild while the MCP server ran could not write (Windows)

The server cached an open handle on the graph. Windows refuses to replace a file anyone holds open,
so `/codebase-kg:refresh` would fail to write its own output whenever the server was running. The
graph is now opened per tool call and closed again — affordable because opening a store is
constant-time, and it removes the cache-invalidation logic entirely. The writer additionally retries
its atomic rename briefly, so an editor or file indexer holding the file is a non-event.

### Changed — the store

- **Committed SQLite** with a versioned schema, opened read-only. Cold open is ~1 ms at any graph
  size, against a Markdown parse that was ~12 ms at 175 nodes and ~820 ms at 10,500 — a change of
  scaling class, not a constant factor.
- **Integrity is enforced at write time, not audited afterwards.** Foreign keys make a dangling edge
  unwritable; the primary key makes a duplicate id unwritable; CHECK constraints encode the three
  legal parity shapes and reject line-number anchors. `kg_validate` reports these as
  `guaranteed_by_schema` instead of searching for them.
- **Transactional and deterministic builds.** A build lands whole or not at all, and rebuilding an
  unchanged graph is byte-identical, so a no-op refresh leaves the git diff empty.
- **Persisted FTS5 index.** An in-memory index had been deferred because building it landed on the
  load path; persisting it removes that objection — built once at write time, free on open. Ranked
  search over 175 nodes runs in ~0.6 ms including hydration.
- Anchors are normalized into their own indexed table, which is what makes the new reverse lookup a
  lookup rather than a scan.
- On-disk size is honestly larger: ~390 KB vs ~115 KB of Markdown for 175 nodes, the cost of
  carrying an index. Git's packfile delta handles it.

### Changed — `summary` → `description`

One short line saying what a component is and does, capped at 240 chars. **Ticket ids, dates and
change narrative are rejected** by the builder and by a CHECK constraint on length.

In the real Android graph, summaries were 62% of the payload and carried 171 ticket refs plus
sentences like "Live-verified: screen-off keeps state=PLAYING" — content that duplicates git and the
tracker, goes stale immediately, and was the sole reason the format needed a maintenance ceremony at
all. Migration scrubs it: 175 nodes, average description 321 → 177 chars, zero ticket refs left,
zero nodes needing a manual rewrite.

Per-node `updated` dates are gone for the same reason; the artifact carries one `generated` stamp.

### Changed — the pre-push hook no longer blocks, and no longer looks at dates

It used to reject a push when source changed and the graph's `refreshed:` header wasn't today. That
contradicted the plugin's own "advisory, never blocking" principle, and a date cannot measure
freshness anyway — it proves someone edited the file, not that the nodes match the code. A real
graph sat at `refreshed: 2026-07-12` with three nodes stale from a later commit, under a gate
designed to prevent exactly that.

It now reports, and exits 0: new source files in the push that no node covers, and deleted files the
graph still anchors on. Both are facts about the changeset. Still stdlib-only and vendorable.

### Added

- **`kg_find_by_path`** — reverse lookup: given a source file, which node(s) own it and what
  connects to them. The inverse of every other tool; accepts a bare filename as a path suffix.
- **`python -m codebase_kg.build`** and **`python -m codebase_kg.export`** — the JSON authoring path,
  since an agent cannot write SQLite with an editor. Refresh is export → edit → build, and the round
  trip is lossless.
- **`python -m codebase_kg.migrate`** — the one-time conversion, with a report of everything it
  changed.
- `kg_validate` now reports **uncovered sources** — files under `root` no node anchors on. Derived
  from the extensions the graph already uses, so it stays language-agnostic.
- `kg_stats` reports **isolated nodes** (no edge in either direction), usually a missed relationship.
- `kg_neighborhood` returns hop counts and reaches 3 hops (was 2).
- Search splits CamelCase identifiers at index and query time, so "video playback" finds
  `VideoPlaybackService`. Tokens under 3 characters match exactly rather than as prefixes — prefix
  matching "to" hit "tonight", "token" and "tools".

### Docs

`SCHEMA.md` and `docs/DESIGN.md` rewritten; `docs/MIGRATION.md` added; all six commands, five skills,
both reference docs, and the templates updated. `templates/KNOWLEDGE_GRAPH.template.md` →
`templates/code_graph.template.json`; `docs/examples/EXAMPLE_KG.md` → `EXAMPLE_GRAPH.json`. Both
build cleanly as-is.

### Tests

222 passing (was 36). New coverage for the schema constraints (proving each bad write actually
fails), writer determinism and atomicity, the description contract, both markdown table shapes, the
JSON round trip, and migration fidelity against the fixtures.

## [0.1.1] — 2026-07-29

### Fixed

- **`kg-audit` skill frontmatter now parses.** Its `description` was an unquoted YAML scalar containing `: ` (`…the deep, SEMANTIC, multi-agent sweep: it partitions the KG…`), which YAML reads as a key/value separator. The frontmatter failed to parse, and Claude Code drops **all** frontmatter fields when that happens — so the skill loaded with no `name`, `description`, or `allowed-tools`, meaning it could not trigger reliably and its tool allowlist was silently lost. Converted to a `>-` block scalar; text unchanged.

## [0.19.1] — 2026-12-02 — File names and dates in code spans are accepted, and the commit check masks unprintable text

### Fixed — 2026-07-03 — code-review findings: live-reloading server, push-accurate gate, loader hardening

- **MCP server reloads the KG (H1).** The KG path was resolved once at startup and the parsed
  graph/peer cached forever — a repo with no KG at session start errored on every tool call even
  after `/codebase-kg:build`, and `kg_validate` after an edit validated the pre-edit snapshot. Now
  the path is re-resolved while unresolved, and both the graph and the peer KG are re-read whenever
  the file's mtime/size changes. Module docstring + `mcp/README.md` reconciled. +2 tests.
- **MCP server honors `.claude/codebase-kg.local.md` `kg_path` (M7).** SCHEMA.md §1/§7 said the
  per-clone override applied to "the tools", but only the hooks and the pre-push gate read it. The
  server's walk-up resolution now checks the `.local.md` frontmatter at each level too. +1 test.
- **Pre-push gate reads git's stdin (M3).** The gate guessed the diff range from the checked-out
  branch (`@{u}..HEAD` → `origin/main..HEAD` → `HEAD`), so pushing a different branch diffed the
  wrong changeset, a repo whose remote default isn't main/master silently passed, and two-dot
  ranges counted upstream-side changes. It now parses the
  `<local_ref> <local_sha> <remote_ref> <remote_sha>` lines git feeds on stdin and gates exactly the
  pushed refs: three-dot `remote_sha...local_sha` per ref, new branches diffed from the merge-base
  with the remote default (else every not-yet-remote commit), ref deletions skipped. A manual run
  without stdin falls back to `@{u}...HEAD` / `origin/main|master...HEAD` and **fails loudly** when
  no base exists instead of silently passing. `git-hooks/README.md`, the `pre-push` wrapper, and
  `/codebase-kg:setup` note the stdin ordering requirement. +8 tests, verified end-to-end
  against a real repo (existing ref / new branch / deletion / manual run).
- **Anchor check understands `Type.method` (M1).** `kg_validate` grepped the anchor symbol as one
  literal word, so the SCHEMA-endorsed `File.kt#Type.method` form was false-flagged ("symbol not
  found"). Dotted symbols are now checked segment-wise. Also caches file contents per validate call
  instead of re-reading a file once per anchor. +1 test.
- **Loader strips inline `# comments` from node rows (M2).** The template showed `  # optional …`
  tails on node-table rows but the loader only stripped comments on header lines, so garbage like
  `matched    # optional — multi-codebase only` escaped into parity values. Non-prose node fields
  (everything except `summary`/`divergence`) now drop a whitespace-preceded `#` tail — anchors and
  counterparts are safe because their `#` is always glued to the path. The template's node rows
  lost their inline comments (explanation moved to an HTML comment above the block). +1 test.
- **Duplicate node ids are reported (M5).** Duplicate ids silently collapsed (last wins) while
  `kg_validate` said ok, violating SCHEMA.md §4. The `Graph` now records collisions
  (`duplicate_ids`) and `kg_validate` reports them (and fails `ok`). +2 tests.
- **Table separator rows no longer truncate nodes (M6).** A `| --- | --- |` row (inserted by
  Prettier/markdownlint) inside a node block flushed the node, cutting it to id-only. Separator
  rows (dashes/colons cells) are now skipped. +1 test.
- **Advisory hook command is portable (M4).** `hooks/hooks.json` hardcoded `python`, which doesn't
  exist on stock macOS/many Linux. Now `python3 <script> || python <script>` — works under both
  POSIX `sh` and Windows `cmd.exe`, and the double-run objection can't apply because the script is
  fail-safe (always exits 0). Choice documented in `hooks/README.md`.
- **Minor:** pre-push `kg_path.lstrip("./")` charset-strip → `removeprefix("./")`; legacy
  `last refreshed` regex gains `(?i)` to match its sibling; the advisory hook's `exclude_ext` now
  matches dotfiles like `.gitignore` (aligned with the pre-push twin); `kg_validate`'s
  `root.strip("/")` no longer mangles roots (trailing slashes only; SCHEMA.md §3 + template now say
  `root` is repo-relative); `/codebase-kg:setup` references the vendored files via
  `${CLAUDE_PLUGIN_ROOT}/git-hooks/…`; `docs/DESIGN.md` stale `/codebase-kg:kg-*` command names
  corrected; dead `_HEADER_KEYS` removed from the loader; `.claude-plugin/plugin.json` gains
  `"version": "0.1.0"` (matching `mcp/pyproject.toml`); `_suggest` sorts by `(-score, id)` so the
  id tiebreak is no longer reversed; the five skills drop the nonstandard `when_to_use` frontmatter
  key (unique bits folded into `description`). 36 → 52 tests, all passing.

### Changed — 2026-06-29 — `knowledge/` is the single KG location (no repo-root fallback)

- The KG **always** lives at `knowledge/KNOWLEDGE_GRAPH.md`. The previous repo-root *fallback* is
  removed everywhere: the `kg-build` skill now unconditionally creates the `knowledge/` folder and
  writes there, and all three resolvers (advisory hook `find_kg`, pre-push gate `find_kg_rel`, MCP
  server `_resolve_graph_path`) resolve a single rule — explicit `kg_path` override → else
  `knowledge/KNOWLEDGE_GRAPH.md` — with no root candidate. `kg_path` now **defaults to**
  `knowledge/KNOWLEDGE_GRAPH.md` (was empty/auto-discover), so everything points to one configurable
  path. A repo without that file simply has no KG yet (hook + gate no-op). `SCHEMA.md` §1/§7, the
  `kg-build` skill, `DESIGN.md`, the config template, and the MCP/server docs updated. 36 tests pass.
  **Migration:** a repo with a root-level `KNOWLEDGE_GRAPH.md` must move it to `knowledge/` (or set
  `kg_path` in `.claude/codebase-kg.local.md`); it is no longer discovered at the root.

### Removed — 2026-06-29 — completed design docs (`docs/BUILD_PLAN.md`, `docs/MCP_SURFACE.md`)

- Deleted the 6-phase build plan and the Phase-2 MCP-surface design spec now that all phases ship.
  Their still-relevant content lives in the authoritative docs: locked decisions + dogfood target in
  `docs/DESIGN.md`, the live tool surface in `mcp/README.md`, and the schema in `SCHEMA.md`. Fixed
  the inbound references in `README.md`, `docs/DESIGN.md`, and `docs/examples/EXAMPLE_KG.md`; the
  earlier dated changelog entry that lists both files is left as the historical record.

### Fixed — 2026-06-14 — `CODEBASE_KG_PATH` is now optional (server auto-discovers the KG)

- `.mcp.json` referenced `${CODEBASE_KG_PATH}` as a **required** env var, so Claude Code refused to
  launch the MCP server whenever it was undefined (`MCP server codebase-kg invalid: Missing
  environment variables: CODEBASE_KG_PATH`). Changed to an empty default (`${CODEBASE_KG_PATH:-}`):
  the var stays an **optional override**, and when unset the server falls through to its `knowledge/`
  walk-up auto-discovery — so the KG is found in any repo with **no per-project config**. The
  documented `CLI arg → $CODEBASE_KG_PATH → walk-up` resolution order is unchanged.

### Changed — 2026-06-09 — project config lives in the committed KG header (not a `.local.md`)

- The shared, project-level config (`codebase`/`root`/`counterpart`) is the **committed KG header**.
  The pre-push gate and the advisory hook now read `root` from the header (auto-discovering the KG),
  so **no committed config file is needed**. `.claude/codebase-kg.local.md` is now correctly an
  **optional, gitignored per-developer override** (by the `.local` convention) — used only to
  override the header for one clone. Resolves the contradiction of committing a `.local` file.
  `SCHEMA.md` §7, the config template, the `install-hooks` command, and the git-hooks/hooks READMEs
  updated. +1 test (36 passing).

### Changed — 2026-06-09 — `knowledge/` is the default KG location

- The default KG location is now **`knowledge/KNOWLEDGE_GRAPH.md`** (a `knowledge/` subdirectory),
  not the repo root — a consistent home for the KG and related committed reference docs.
  Auto-discovery in the MCP server, the pre-push gate, and the advisory hook now prefers
  `knowledge/` and falls back to repo root. `SCHEMA.md`, the `kg-build` skill, `README.md`, and the
  config template updated. (Existing root-level KGs still work via the fallback + explicit `kg_path`.)

### Added — 2026-06-09 — pre-push KG gate (`git-hooks/`)

- A blocking, **stdlib-only, vendorable** git pre-push hook (`git-hooks/kg_pre_push.py` + `pre-push`
  wrapper) that rejects a push when tracked source under the KG's `root` changed but
  `KNOWLEDGE_GRAPH.md` isn't in sync (not in the changeset, or header `refreshed:`/legacy
  `last refreshed` not today). Override: `git push --no-verify`. No dependency on the MCP package, so
  it runs for every clone/CI. The semantic update stays the agent's `/codebase-kg:refresh`.
- `/codebase-kg:setup` command — agent-guided, non-destructive install (vendors the checker,
  wires `core.hooksPath`/`pre-push`, integrates into an existing hook rather than overwriting it).
- +10 tests (35 passing). This is the **enforcement** layer complementing the in-session nudge; the
  two linked repos stay eventually consistent because refresh reconciles parity vs the peer KG.

### Added — 2026-06-08 — per-node `updated` date

- New optional per-node `updated: YYYY-MM-DD` field (finer-grained than the header `refreshed`).
  `kg-build` stamps every node; `kg-refresh` bumps only touched nodes, so a node whose `updated`
  lags `refreshed` is a candidate stale node. Loader parses it (+ `last_updated`/`last-updated`
  aliases); `kg_node` returns it, `kg_search` shows it, `kg_stats` reports
  `updated.{oldest,newest,missing,stale_vs_refreshed}`. Schema/template/skills updated. +3 tests.

### Added — 2026-06-08 — Phases 2–6

- **Phase 2 — MCP query server** (`mcp/`): FastMCP stdio server parsing `KNOWLEDGE_GRAPH.md` into a
  queryable graph; 7 tools (`kg_search` / `kg_node` / `kg_neighborhood` / `kg_find_by_kind` /
  `kg_parity_gaps` / `kg_stats` / `kg_validate`). `loader`+`tools` are stdlib-only with 21 passing
  tests over a cross-linked ios/android fixture pair + source tree. Loader tolerates legacy
  hand-written field names (parses a real 700-line Android KG, 98 nodes). Root `.mcp.json`.
- **Phase 3 — skills + commands**: five advisory skills (`kg-build`, `kg-refresh`, `kg-audit`,
  `kg-link`, `kg-validate`) with references for the multi-agent ones; five thin slash commands.
- **Phase 4 — advisory hook** (`hooks/`): PostToolUse freshness nudge; never blocks, fail-safe,
  state in OS temp; honors `codebase-kg.local.md`.
- **Phase 5 — cross-codebase parity**: counterpart resolution + reciprocity in `kg_validate`,
  `kg_parity_gaps`, and the `kg-link` skill — verified end-to-end on the fixture pair.
- **Phase 6 — dogfood** (`docs/DOGFOOD.md`): read-only validation against a real Android KG;
  live migration of the external repos staged as a go-ahead step.
- `.gitattributes` (LF normalization).

### Reviewed — 2026-06-08 — plugin-dev validator + skill-reviewer

- Ran the `plugin-dev:plugin-validator` and `plugin-dev:skill-reviewer` agents — both PASS.
- **Fixed:** MCP server now loads the graph **lazily**, so it starts cleanly in a repo that has no
  `KNOWLEDGE_GRAPH.md` yet (the `/codebase-kg:build` first-run case) — a missing KG surfaces on first
  tool call, not as a server that refuses to start.
- **Sharpened** the `kg-validate` (structural/deterministic) vs `kg-audit` (semantic/deep) trigger
  descriptions so generic "check my KG" queries route deterministically.
- **Genericized** the kg-audit anecdote (no repo-specific reference) and two micro-wordings.

### Added — 2026-06-08 — Phase 1 scaffold + schema

- Repo skeleton (standalone plugin at root): `.claude-plugin/plugin.json` + thin
  `marketplace.json`, `.gitignore`, MIT `LICENSE`, `README.md`, `CHANGELOG.md`.
- **`SCHEMA.md`** — the canonical KG spec: generic node shape
  (`id / kind / anchors / summary / edges / parity / counterpart / divergence`), symbol-anchor
  rule (`path#Symbol`, never line numbers), document structure, cross-codebase parity model, and
  the no-header-only-refresh update policy.
- **`docs/examples/EXAMPLE_KG.md`** — a hand-built iOS↔Android slice exercising all three parity
  shapes (matched / divergent / android-only) with reciprocal `counterpart` links.
- `docs/DESIGN.md` (locked decisions, resolved open questions, genericity rules, principles),
  `docs/MCP_SURFACE.md` (Phase 2 tool-surface design), `docs/BUILD_PLAN.md` (the full 6-phase plan).
- `templates/KNOWLEDGE_GRAPH.template.md` (empty-KG template) +
  `templates/codebase-kg.local.md.example` (per-repo config).
- Phase placeholders with design notes: `mcp/` (Phase 2), `skills/` (Phase 3), `hooks/` (Phase 4).

### Not yet built

- Phase 2 — MCP query server (`mcp/`) + root `.mcp.json`.
- Phase 3 — skills (`kg-build` / `kg-refresh` / `kg-audit` / `kg-link` / `kg-validate`).
- Phase 4 — advisory post-edit freshness hook.
- Phase 5 — `counterpart` resolution + `kg_parity_gaps`.
- Phase 6 — dogfood on a real iOS↔Android pair.
