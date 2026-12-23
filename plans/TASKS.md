# Tasks

## In progress



## Planned

## Done

- 2026-12-23 PR #35, branch `fix/graph-merge`: `kg_cli.py merge` merges two graph versions by node. Changes to different nodes merge; a node both sides changed stops the merge and is named, with nothing written. Evidence: `mcp` pytest 4751 passed, 28 skipped, 1 failed (`test_sessions` grace period, also on `main`); `test_graph_merge.py` 19 passed; pyright 0; ruff clean.

- 2026-12-22 PR #34, branch `fix/comment-fingerprint`: a comment-only edit to a `.py` file is not drift; builds upgrade matching raw baselines to the comment-free digest. Evidence: `mcp` pytest 4732 passed, 28 skipped, 1 failed (`test_sessions` grace period, also on `main`); pyright 0 errors; ruff clean; `test_comment_fingerprint.py` 27 tests. Known limit: requirement-link fingerprints still use raw digests; an old git hook copy reads a comment-free baseline as drift until `/codebase-kg:setup` runs.

- 2026-12-18 20:18, release 0.19.4: ship the macOS exited-server fix and the main-only push block, and refresh the code graph for both. Evidence on a Mac: 4704 passed on Python 3.13, 3652 passed on 3.9, pyright and ruff clean, plugin eval 6 of 6 cases at 1.00.
- 2026-12-18 17:12, branch `fix/macos-support`: report an exited server as gone on macOS, and close the fake test server the way macOS accepts. Evidence: 4704 passed, 0 failed on a Mac.
