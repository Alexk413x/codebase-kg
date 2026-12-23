# Tasks

## In progress

- 2026-12-22, branch `fix/known-bugs`: PR 1, one push rule on every branch, read from the pushed commit; the known reader and export defects. Check: `mcp` pytest, 4726 passed and 1 failed (`test_sessions` grace period, also failing on `main`).

## Planned

## Done

- 2026-12-18 20:18, release 0.19.4: ship the macOS exited-server fix and the main-only push block, and refresh the code graph for both. Evidence on a Mac: 4704 passed on Python 3.13, 3652 passed on 3.9, pyright and ruff clean, plugin eval 6 of 6 cases at 1.00.
- 2026-12-18 17:12, branch `fix/macos-support`: report an exited server as gone on macOS, and close the fake test server the way macOS accepts. Evidence: 4704 passed, 0 failed on a Mac.
