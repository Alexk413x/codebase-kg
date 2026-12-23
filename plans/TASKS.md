# Tasks

## In progress

- 2026-12-23, branch `fix/push-split` (PR 1 split): git hook checks the refs on stdin on every branch, each commit's graph from that commit, and returns without checking when git has nothing to publish; agent gate reads the committed `HEAD` graph; KG_STALE_ACK digit fix in the hook; glob parsing one per line; `--stdin-first` in the shipped wrapper; absolute `graph_path`; commit warning from the parsed command. Check: `mcp/tests/test_pre_push.py::test_a_git_push_that_publishes_nothing_is_not_checked_when_head_is_stale` and `mcp/tests/test_push_regressions.py` pass, full suite passes except the pre-existing `test_sessions` grace-period test.

## Planned

- Export and build lost write (own PR): a build from an export overwrites a graph that changed after the export was read. A fix must still let one edited export be built twice. Check: export, change the graph, build is refused; and `test_requirement_roundtrip.py::test_a_second_build_from_one_edited_export_writes` passes.
- Push gate, command reader (branch `fix/known-bugs`, PR #33): a `(cd X && …)` subshell scope ends early after `<( )`, `>( )` or a `case` pattern, so the gate checks the wrong repo. Check: `(cd STALE && diff <(echo a) b; git push)` from a clean repo is denied.
- Push gate, command reader: a stored value that contains a backtick (`MSG='… `git push` …'; git commit -m "$MSG"`) is read as a command substitution and denied. Check: that command is allowed when `HEAD` is clean and not denied when `HEAD` is stale only because of the value.
- Push gate, command reader: a prefix assignment (`D=$STALE git status`) and `for`, `read`, `unset` set the wrong value for later `git -C $D`. Check: `D=$CLEAN; D=$STALE git status; git -C $D push` is decided by `$CLEAN`.
- Push gate, command reader: `)>` and `)&>` do not close a `( )` subshell, so `(cd X && make)>log; git push` checks the wrong repo. Check: the same command with a space, `) > log`, is decided the same way.
- Push gate, command reader: a bash -c or eval inner command with a quote in an expanded value raises, and the whole command is allowed. Check: `T="don't"; bash -c "echo $T"; git push` is decided as the stale case.
- Push gate, command reader: a variable set on the same line as a `git -C` or `cd` path (`A=/r B=$A/x; git -C $B push`) is not resolved. Check: that push is decided by `/r/x`.
- Push gate, environment variables: a variable set only in the environment is not resolved in `git -C` or `cd`. Check: a test with `git -C $UNSET push` where the variable is set in the gate's environment.
- Push gate, agent gate: a clean tag push while `HEAD` is stale is denied by the gate and allowed by the hook. This is the deliberate difference in CHANGELOG; the check is the test in `mcp/tests/test_push_regressions.py`.

## Done

- 2026-12-23 PR #35, branch `fix/graph-merge`: `kg_cli.py merge` merges two graph versions by node. Changes to different nodes merge; a node both sides changed stops the merge and is named, with nothing written. Evidence: `mcp` pytest 4751 passed, 28 skipped, 1 failed (`test_sessions` grace period, also on `main`); `test_graph_merge.py` 19 passed; pyright 0; ruff clean.

- 2026-12-22 PR #34, branch `fix/comment-fingerprint`: a comment-only edit to a `.py` file is not drift; builds upgrade matching raw baselines to the comment-free digest. Evidence: `mcp` pytest 4732 passed, 28 skipped, 1 failed (`test_sessions` grace period, also on `main`); pyright 0 errors; ruff clean; `test_comment_fingerprint.py` 27 tests. Known limit: requirement-link fingerprints still use raw digests; an old git hook copy reads a comment-free baseline as drift until `/codebase-kg:setup` runs.

- 2026-12-18 20:18, release 0.19.4: ship the macOS exited-server fix and the main-only push block, and refresh the code graph for both. Evidence on a Mac: 4704 passed on Python 3.13, 3652 passed on 3.9, pyright and ruff clean, plugin eval 6 of 6 cases at 1.00.
- 2026-12-18 17:12, branch `fix/macos-support`: report an exited server as gone on macOS, and close the fake test server the way macOS accepts. Evidence: 4704 passed, 0 failed on a Mac.
