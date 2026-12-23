# Tasks

## In progress

- 2026-12-23, branch `fix/known-bugs`: PR 1 after the option-1 decision: git hook checks exact refs on every branch, graph read from the pushed commit; agent gate checks `HEAD` as on `main`. Four regressions are tests in `mcp/tests/test_push_regressions.py`; three pass. Regression 4 (a clean tag push while `HEAD` is stale: gate denies, hook allows) fails, so the PR is not merged.



## Planned

- Push gate: a `git -C` or `cd` path that uses a variable set outside the command (from the environment) is not resolved, so the agent gate skips that push. Check: a test with `git -C $UNSET_VAR push` where the variable is set in the shell env the gate reads, or a decision to deny when a path cannot be resolved.
- Push gate, regression 4: a push of a clean tag while `HEAD` is stale is denied by the agent gate and allowed by the git hook. Check: `test_push_regressions.py::test_a_clean_tag_push_is_treated_the_same_by_the_hook_and_the_gate` passes.

## Done

- 2026-12-23 PR #35, branch `fix/graph-merge`: `kg_cli.py merge` merges two graph versions by node. Changes to different nodes merge; a node both sides changed stops the merge and is named, with nothing written. Evidence: `mcp` pytest 4751 passed, 28 skipped, 1 failed (`test_sessions` grace period, also on `main`); `test_graph_merge.py` 19 passed; pyright 0; ruff clean.

- 2026-12-22 PR #34, branch `fix/comment-fingerprint`: a comment-only edit to a `.py` file is not drift; builds upgrade matching raw baselines to the comment-free digest. Evidence: `mcp` pytest 4732 passed, 28 skipped, 1 failed (`test_sessions` grace period, also on `main`); pyright 0 errors; ruff clean; `test_comment_fingerprint.py` 27 tests. Known limit: requirement-link fingerprints still use raw digests; an old git hook copy reads a comment-free baseline as drift until `/codebase-kg:setup` runs.

- 2026-12-18 20:18, release 0.19.4: ship the macOS exited-server fix and the main-only push block, and refresh the code graph for both. Evidence on a Mac: 4704 passed on Python 3.13, 3652 passed on 3.9, pyright and ruff clean, plugin eval 6 of 6 cases at 1.00.
- 2026-12-18 17:12, branch `fix/macos-support`: report an exited server as gone on macOS, and close the fake test server the way macOS accepts. Evidence: 4704 passed, 0 failed on a Mac.
