# Tasks

## In progress

- 2026-12-22, branch `fix/known-bugs`: PR 1, one push rule on every branch, read from the pushed commit; the known reader and export defects. Check: `mcp` pytest, 4745 passed, 28 skipped, 1 failed (`test_sessions` grace period, also failing on `main`); pyright 0 errors; ruff clean.

## Planned

- Push gate (PR #33, branch `fix/known-bugs`, left open): needs a new design. Open regressions: a commit followed by `git push --no-verify` is allowed by the agent gate; the gate reads a different remote from the one the push uses; clean tags are denied by `--tags`; outdated remote-tracking refs can clear a stale push. Check: a test that runs real pushes against bare remotes with the hook installed, for every form, gives the same answer from both gates.

## Done

- 2026-12-18 20:18, release 0.19.4: ship the macOS exited-server fix and the main-only push block, and refresh the code graph for both. Evidence on a Mac: 4704 passed on Python 3.13, 3652 passed on 3.9, pyright and ruff clean, plugin eval 6 of 6 cases at 1.00.
- 2026-12-18 17:12, branch `fix/macos-support`: report an exited server as gone on macOS, and close the fake test server the way macOS accepts. Evidence: 4704 passed, 0 failed on a Mac.
