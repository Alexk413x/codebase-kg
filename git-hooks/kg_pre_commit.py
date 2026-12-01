#!/usr/bin/env python3
"""codebase-kg staleness check over the STAGED change set. Advisory.

The same questions `kg_pre_push.py` asks, asked one step earlier: does this
change touch source no node covers, delete source the graph still anchors on, or
rewrite a mapped file past the digest its description was written against?
Finding out at commit is worth more than finding out at push, because the commit
that needs the graph update is still the one in front of you.

Digests come from the index (`:path`), not the working tree — the staged bytes
are what the commit will contain, and they are what the comparison has to use.

It does NOT refresh anything, and cannot. `/codebase-kg:refresh` maps changed
files to nodes, hands a JSON diff to a person to read, and decides what to add,
edit or remove -- judgement a shell hook has no way to make. Automating the
CHECK is the honest half; automating the fix would mean writing whatever the
hook guessed into the graph and calling it knowledge.

Everything is imported from `kg_pre_push.py` beside it rather than copied, so
there is one implementation of the coverage rule and only one file to keep in
step with `codebase_kg/coverage.py`.

It also closes a blind spot in the push-time check. That one compares against
the upstream branch, so once you have pushed it reports nothing -- which is
exactly when someone thinks to look. Staged-against-HEAD is always the right
comparison, whatever has been pushed.

On top of the staged report it prints ONE line with the repo-wide staleness
total when that is non-zero. Change-set scoping is correct here and must not
become noisy, so the standing backlog gets a line and nothing more; the push
hook is where it is argued with. Without that line the backlog is invisible at
both hooks, which is how one repo accumulated 47 stale files unnoticed.

After the staged report and that standing line, it lists the requirements whose
linked nodes anchor a staged file, one line per file. It reads the graph's
requirement links through `kg_pre_push`. The list is silent on graphs without
requirement tables and when nothing staged is linked, and it never changes the
exit status.

It stays advisory. Exit status is always 0.

Skip with `SKIP_KG=1`, or `git commit --no-verify` to skip every hook.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# This file runs inside host repos: without it, importing kg_pre_push writes an
# untracked __pycache__/ into their hooks dir.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from kg_pre_push import (
    _emit,
    _git,
    _rel_to_root,
    analyze,
    digests_for,
    drift_candidates,
    find_graph_rel,
    load_config,
    norm_root,
    parse_name_status,
    read_graph,
    read_requirement_links,
    repo_staleness,
    requirements_by_path,
    stale_nodes,
    standing_line,
)


def staged_files() -> list[tuple[str, str]]:
    """`(status, path)` for what is staged, in `changed_files`' own shape.

    `--cached` against HEAD: the change set this commit will actually contain,
    which is not the same as the working tree and not the same as a push range.
    """
    return parse_name_status(_git("diff", "--cached", "--name-status"))


def _emit_requirements(db: Path, root: str, changed: list[tuple[str, str]]) -> None:
    if not changed:
        return
    # `_rel_to_root` returns a path outside `root` unchanged, where it can equal an anchor.
    staged = {
        _rel_to_root(rel, root): rel
        for _, rel in changed
        if not root or rel.startswith(root + "/")
    }
    found = requirements_by_path(read_requirement_links(db), staged)
    if not found:
        return
    msg = ["[codebase-kg] Requirements on staged files (kg_requirement shows each):"]
    for key in sorted(found):
        named = ", ".join(f"{req_id} ({title})" for req_id, title in found[key])
        msg.append(f"[codebase-kg]   {staged[key]}: {named}")
    print("\n".join(msg), file=sys.stderr)


def main() -> int:
    try:
        _run()
    except Exception as exc:  # noqa: BLE001 - never fail a commit over this
        print(f"[codebase-kg] commit check did not finish: {exc}", file=sys.stderr)
    return 0  # advisory, always


def _run() -> None:
    if os.environ.get("SKIP_KG", "").strip():
        return
    repo = Path(_git("rev-parse", "--show-toplevel").strip() or ".").resolve()
    cfg = load_config(repo)
    graph_rel = find_graph_rel(repo, cfg)
    if graph_rel is None:
        return
    graph = read_graph(repo / graph_rel)
    if graph is None:
        return
    root = norm_root(cfg.get("root") or graph.root)

    changed = staged_files()
    if changed:
        candidates = drift_candidates(
            changed, root, graph_rel, graph.anchored, graph.covers, graph.exempt
        )
        # `""` as the rev means the index: `:path` is the staged blob.
        current = digests_for(candidates, [""]) if candidates else {}
        findings = analyze(
            changed, root, graph_rel, graph.anchored, graph.covers, graph.exempt,
            graph.baselines, current,
        )
        if any(findings):
            # `_emit` takes the action, so the header names this change set rather
            # than a push that is not happening. The correcting line that used to be
            # printed here is gone with the thing it corrected.
            _emit(findings, graph_rel, action="commit")
            print("[codebase-kg]   Skip this check with SKIP_KG=1.", file=sys.stderr)

    # One line, whatever the change set held. The staged report above is scoped
    # and stays scoped -- that is what makes it worth reading. This is the
    # standing total it cannot see: a file that drifted in some earlier commit
    # and was never re-derived is in no change set ever again. One line is the
    # whole budget; the push hook is where the backlog gets argued with.
    split = repo_staleness(graph, root, [""])
    if split.stale:
        print(
            standing_line(split.stale, stale_nodes(graph, split.stale), graph_rel),
            file=sys.stderr,
        )
    _emit_requirements(repo / graph_rel, root, changed)


if __name__ == "__main__":
    sys.exit(main())
