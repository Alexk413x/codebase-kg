"""`hooks/kg_push_gate.py` — the PreToolUse gate on an agent's `git push`.

The pre-push git hook blocks a push over stale mapped files, but an agent can
retry past it with `--no-verify`. This hook denies earlier, in the agent's own
turn, on the same rule. These tests pin command detection, the allow paths, the
deny message, and that any error lets the call through.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest
from codebase_kg import push_gate
from codebase_kg.models import Anchor, Meta, Node
from codebase_kg.writer import build

HOOKS = Path(__file__).resolve().parent.parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))

import kg_push_gate as gate

KNOWN = "ui/Known.kt"
RANKER = "domain/Ranker.kt"


# --- command detection -------------------------------------------------------
@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push origin main",
        "git push --force-with-lease --no-verify",
        "git -C /srv/app push",
        "git -c core.editor=true push",
        "git --no-pager push",
        "git status && git push",
        "git add . ; git push origin HEAD",
        "git fetch || git push",
        "make test | tee log && git push",
        "cd /srv/app && git push",
        "(cd /srv/app && git push)",
        "SKIP_KG=1 git push",
        "env FOO=1 git push",
        "command git push",
        "/usr/bin/git push",
        "git.exe push",
        "bash -c 'git push origin main'",
        "sh -c \"git add . && git push\"",
        "git push 2>&1 | tail",
        "git push\ngit status",
        "git status\ngit push",
    ],
)
def test_a_git_push_is_detected(command: str) -> None:
    assert len(gate.find_pushes(command, Path("/repo"))) == 1


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git pull",
        "git commit -m 'push the button'",
        "git commit -m \"git push\"",
        "git stash push",
        "git log --grep=push",
        "git remote set-url origin x && git fetch",
        "echo git push",
        "echo 'git push'",
        "grep -rn push src",
        "ls",
        "bash -c 'git status'",
        "pushd /tmp",
        "",
    ],
)
def test_other_commands_are_not_a_push(command: str) -> None:
    assert gate.find_pushes(command, Path("/repo")) == []


def test_each_push_in_a_chain_is_found() -> None:
    pushes = gate.find_pushes("git push && git push origin v1", Path("/repo"))
    assert len(pushes) == 2


def test_dash_c_dir_moves_the_push_directory(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("git -C sub/app push", tmp_path)
    assert push.cwd == tmp_path / "sub" / "app"


def test_an_absolute_dash_c_dir_replaces_the_base(tmp_path: Path) -> None:
    other = tmp_path / "other"
    (push,) = gate.find_pushes(f"git -C {other.as_posix()} push", tmp_path / "base")
    assert push.cwd == other


def test_cd_moves_later_pushes_only(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("git status && cd pkg && git push", tmp_path)
    assert push.cwd == tmp_path / "pkg"


def test_the_env_prefix_travels_with_the_push(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("SKIP_KG=1 KG_STALE_ACK=3 git push", tmp_path)
    assert push.env == {"SKIP_KG": "1", "KG_STALE_ACK": "3"}
    (push,) = gate.find_pushes("env KG_STALE_ACK=4 git push", tmp_path)
    assert push.env == {"KG_STALE_ACK": "4"}


def test_an_export_applies_to_later_pushes_only(tmp_path: Path) -> None:
    before, after = (
        gate.find_pushes("git push; export SKIP_KG=1; git push", tmp_path)[i] for i in (0, 1)
    )
    assert before.env == {} and after.env == {"SKIP_KG": "1"}


def test_unbalanced_quotes_raise_so_the_caller_can_fail_open() -> None:
    with pytest.raises(ValueError):
        gate.find_pushes("git push 'oops", Path("/repo"))


# --- a real repo -------------------------------------------------------------
def _git(repo: Path, *args: str) -> str:
    cmd = [
        "git", "-c", "user.name=t", "-c", "user.email=t@example.com",
        "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args,
    ]
    return subprocess.run(
        cmd, cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def _make_repo(tmp_path: Path, drift: tuple[str, ...] = ()) -> Path:
    """A committed repo whose graph baselines match the source, then `drift`
    files are rewritten and committed so HEAD no longer matches the graph."""
    repo = tmp_path / "repo"
    src = repo / "src"
    (src / "ui").mkdir(parents=True)
    (src / "domain").mkdir(parents=True)
    (src / KNOWN).write_text("class Known { fun a() {} }", encoding="utf-8")
    (src / RANKER).write_text("class Ranker { fun b() {} }", encoding="utf-8")
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [
            Node(id="known", kind="K", anchors=[Anchor(KNOWN, "Known")]),
            Node(id="ranker", kind="K", anchors=[Anchor(RANKER, "Ranker")]),
        ],
        source_root=src,
    )
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    for rel in drift:
        (src / rel).write_text("class Rewritten { fun changed() {} }", encoding="utf-8")
    if drift:
        _git(repo, "commit", "-q", "-am", "drift")
    return repo


@pytest.fixture(autouse=True)
def _clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKIP_KG", raising=False)
    monkeypatch.delenv("KG_STALE_ACK", raising=False)
    monkeypatch.chdir(tmp_path)  # the gate changes directory into the repo


BACKEND = "script"
script_only = pytest.mark.script_only


@pytest.fixture(autouse=True, params=["script", "server"])
def backend(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Every test runs against the hook script and against the server's hook endpoint. A test marked
    `script_only` covers what differs on purpose: the script lets a skip in the command or in its
    environment through, and the server asks the user."""
    monkeypatch.setattr(sys.modules[__name__], "BACKEND", request.param)
    return request.param


def _call(command: str, cwd: Path, capsys: pytest.CaptureFixture, tool: str = "Bash") -> str:
    if BACKEND == "server":
        result = push_gate.call({"tool_name": tool, "command": command, "cwd": str(cwd)})
        text = result["content"][0]["text"]
        return "" if text == "{}" else text
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(cwd)}
    gate._run(payload)
    return capsys.readouterr().out


def test_a_stale_repo_denies_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = json.loads(_call("git push origin main", repo, capsys))
    decision = out["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    reason = decision["permissionDecisionReason"]
    assert f"src/{KNOWN}" in reason
    assert "1 mapped file(s)" in reason
    assert "/codebase-kg:refresh" in reason
    assert "knowledge/code_graph.db" in reason
    assert "git push again" in reason
    assert "KG_STALE_ACK=1" in reason


def test_the_deny_lists_every_stale_file(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN, RANKER))
    reason = json.loads(_call("git push", repo, capsys))["hookSpecificOutput"][
        "permissionDecisionReason"
    ]
    assert f"src/{KNOWN}" in reason and f"src/{RANKER}" in reason
    assert "2 mapped file(s)" in reason and "KG_STALE_ACK=2" in reason


def test_a_clean_repo_allows_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path)
    assert _call("git push", repo, capsys) == ""


def test_dash_c_checks_the_named_repo_not_the_cwd(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = _call(f"git -C {repo.as_posix()} push", elsewhere, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_chained_push_is_denied(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = _call("git add -A && git commit -m x && git push", repo, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_no_verify_does_not_open_the_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = _call("git push --no-verify", repo, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


@script_only
def test_skip_kg_in_the_command_allows_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    assert _call("SKIP_KG=1 git push", repo, capsys) == ""
    assert _call("export SKIP_KG=1 && git push", repo, capsys) == ""


@script_only
def test_skip_kg_in_the_process_env_allows_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    monkeypatch.setenv("SKIP_KG", "1")
    assert _call("git push", repo, capsys) == ""


@script_only
def test_a_matching_ack_allows_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    assert _call("KG_STALE_ACK=1 git push", repo, capsys) == ""
    monkeypatch.setenv("KG_STALE_ACK", "1")
    assert _call("git push", repo, capsys) == ""


def test_a_wrong_ack_does_not_allow_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = _call("KG_STALE_ACK=7 git push", repo, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    monkeypatch.setenv("KG_STALE_ACK", "7")
    out = _call("git push", repo, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("ack", ["\u00b2", "\u0662", "1\u00b2"])
def test_an_ack_of_non_ascii_digits_does_not_open_the_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture, ack: str,
) -> None:
    """`str.isdigit` accepts these and `int` rejects them. The error used to end the hook, which allows."""
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = _call(f"KG_STALE_ACK={ack} git push", repo, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_an_ack_in_one_command_does_not_cover_another_push(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = _call("KG_STALE_ACK=1 git push; git push", repo, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_repo_without_a_graph_is_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = tmp_path / "plain"
    repo.mkdir()
    _git(tmp_path, "init", "-q", str(repo))
    assert _call("git push", repo, capsys) == ""


def test_a_directory_that_is_not_a_repo_is_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    assert _call("git push", tmp_path, capsys) == ""


@pytest.mark.parametrize("command", ["git status", "git commit -m 'git push'", "ls"])
def test_other_commands_never_reach_the_check(
    command: str, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_repo: Path) -> None:
        raise AssertionError("the check ran")

    monkeypatch.setattr(gate, "stale_files", boom)
    assert _call(command, Path("."), capsys) == ""


def test_other_tools_are_ignored(capsys: pytest.CaptureFixture) -> None:
    gate._run({"tool_name": "Edit", "tool_input": {"command": "git push"}})
    assert capsys.readouterr().out == ""


# --- the message -------------------------------------------------------------
def test_the_list_is_capped_with_a_count() -> None:
    stale = [f"src/f{i}.kt" for i in range(gate.LIST_CAP + 5)]
    reason = gate.deny_reason(stale, "knowledge/code_graph.db")
    assert f"{len(stale)} mapped file(s)" in reason
    assert "src/f0.kt" in reason and f"src/f{gate.LIST_CAP - 1}.kt" in reason
    assert f"src/f{gate.LIST_CAP}.kt" not in reason
    assert "... and 5 more" in reason
    assert f"KG_STALE_ACK={len(stale)}" in reason


def test_a_short_list_has_no_more_line() -> None:
    assert "more" not in gate.deny_reason(["src/a.kt"], "knowledge/code_graph.db")


def test_the_message_names_the_configured_graph_path() -> None:
    assert "docs/graph.db" in gate.deny_reason(["a.kt"], "docs/graph.db")


# --- fail open ---------------------------------------------------------------
def _run_main(monkeypatch: pytest.MonkeyPatch, stdin_text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    gate.main()


def test_an_error_in_the_check_allows_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))

    def boom(_repo: Path) -> None:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(gate, "stale_files", boom)
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": str(repo)}
    _run_main(monkeypatch, json.dumps(payload))
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "stdin_text",
    [
        "",
        "not json",
        "[]",
        json.dumps({"tool_name": "Bash"}),
        json.dumps({"tool_name": "Bash", "tool_input": "git push"}),
        json.dumps({"tool_name": "Bash", "tool_input": {"command": 7}}),
        json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push 'oops"}}),
    ],
)
def test_a_malformed_payload_allows_the_call(
    stdin_text: str, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_main(monkeypatch, stdin_text)
    assert capsys.readouterr().out == ""


def test_an_unreadable_graph_allows_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    (repo / "knowledge" / "code_graph.db").write_text("junk", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "junk graph")
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": str(repo)}
    _run_main(monkeypatch, json.dumps(payload))
    assert capsys.readouterr().out == ""


def _ps(command: str, cwd: Path, capsys: pytest.CaptureFixture) -> str:
    payload = {"tool_name": "PowerShell", "tool_input": {"command": command}, "cwd": str(cwd)}
    gate._run(payload)
    return capsys.readouterr().out


def test_a_powershell_push_is_denied_when_stale(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = json.loads(_ps("git push origin main", repo, capsys))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_powershell_env_assignments_travel_with_the_push(tmp_path: Path) -> None:
    command = gate.powershell_to_shell("$env:KG_STALE_ACK = 3; git push")
    (push,) = gate.find_pushes(command, tmp_path)
    assert push.env == {"KG_STALE_ACK": "3"}


def test_powershell_set_location_moves_the_push_directory(tmp_path: Path) -> None:
    command = gate.powershell_to_shell(r"Set-Location pkg\sub; git push")
    (push,) = gate.find_pushes(command, tmp_path)
    assert push.cwd == tmp_path / "pkg" / "sub"


def test_powershell_backtick_continuation_and_ack(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    assert _ps("$env:KG_STALE_ACK = 1\ngit `\n  push origin main", repo, capsys) == ""


def test_hooks_json_routes_bash_and_powershell_commands_to_the_push_gate() -> None:
    """The push gate shares the `PreToolUse` hook of the search gate (`core.pre_tool`), which hands it a push."""
    config = json.loads((Path(gate.__file__).parent / "hooks.json").read_text(encoding="utf-8"))
    (handler,) = [
        h for m in config["hooks"]["PreToolUse"] if "Bash" in m["matcher"].split("|") and "PowerShell" in m["matcher"].split("|")
        for h in m["hooks"]
    ]
    assert handler["type"] == "mcp_tool" and handler["tool"] == "kg_hook_pre"
    assert handler["input"]["tool_name"] == "${tool_name}" and handler["input"]["tool_input"] == "${tool_input}"
    # With `onFailure: "block"` an unreachable server would block every command, not only a push.
    assert "onFailure" not in handler


# --- review fixes: comments, wrappers, dry runs ---------------------------------
@pytest.mark.parametrize(
    "command",
    [
        "git commit -m fix#12 && git push",
        "echo a#b; git push",
        "# publish\ngit push",
        "git status # now push\ngit push",
        "git commit -m \"it's # fine\" && git push",
    ],
)
def test_a_hash_inside_a_word_does_not_hide_a_push(command: str) -> None:
    assert len(gate.find_pushes(command, Path("/repo"))) == 1


@pytest.mark.parametrize(
    "command",
    ["git status # git push", "# git push", "git status\n# git push\ngit log"],
)
def test_a_push_inside_a_comment_is_not_a_push(command: str) -> None:
    assert gate.find_pushes(command, Path("/repo")) == []


@pytest.mark.parametrize(
    "command",
    [
        "timeout 60 git push",
        "timeout -s KILL 60 git push origin main",
        "nice git push",
        "nice -n 5 git push",
        "stdbuf -oL git push",
        "xargs git push",
        "xargs -n 1 git push",
        "eval 'git push'",
        "eval git push origin main",
        "echo `git push`",
        "echo $(git push)",
        "cmd /c git push",
        "cmd.exe /c \"git push origin main\"",
        "pwsh -c 'git push'",
        "pwsh -NoProfile -Command \"git add . ; git push\"",
        "powershell -Command git push",
        "git \\\npush",
        "sudo --user me git push",
        "sudo -u me git push",
        "git subtree push --prefix=lib origin main",
        "env -u HOME git push",
    ],
)
def test_a_wrapped_push_is_detected(command: str) -> None:
    assert len(gate.find_pushes(command, Path("/repo"))) == 1


@pytest.mark.parametrize(
    "command",
    [
        "timeout 60 git status",
        "nice ls",
        "xargs echo push",
        "eval 'git status'",
        "echo `date`",
        "cmd /c dir",
        "pwsh -c 'git status'",
        "git subtree split --prefix=lib",
        "echo timeout git push",
    ],
)
def test_wrapped_commands_that_do_not_push_are_not_a_push(command: str) -> None:
    assert gate.find_pushes(command, Path("/repo")) == []


@pytest.mark.parametrize(
    "command",
    [
        "git push --dry-run",
        "git push -n",
        "git push -n origin main",
        "git push --dry-run origin main",
        "git push -fn",
        "git push --help",
        "git push -h",
    ],
)
def test_a_push_that_sends_nothing_is_not_gated(command: str) -> None:
    assert gate.find_pushes(command, Path("/repo")) == []


def test_a_push_option_value_that_looks_like_dry_run_is_still_a_push() -> None:
    assert len(gate.find_pushes("git push -o -n origin main", Path("/repo"))) == 1


def test_powershell_here_strings_and_escaped_quotes_still_find_the_push() -> None:
    here = "git commit -m @'\nit's \"quoted\"\n'@\ngit push"
    assert len(gate.find_pushes(gate.powershell_to_shell(here), Path("/repo"))) == 1
    escaped = 'git commit -m "say `"hi`"" ; git push'
    assert len(gate.find_pushes(gate.powershell_to_shell(escaped), Path("/repo"))) == 1
    both = 'Write-Output "a `"b`""; git push origin main'
    assert len(gate.find_pushes(gate.powershell_to_shell(both), Path("/repo"))) == 1


def test_a_hidden_push_is_denied_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = _call("git commit -m fix#12 --allow-empty && timeout 60 git push", repo, capsys)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _call("git push --dry-run", repo, capsys) == ""


# --- known-bug regressions: command reader -----------------------------------
def test_a_cd_inside_a_subshell_does_not_move_later_pushes(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("(cd sub && true); git push origin main", tmp_path)
    assert push.cwd == tmp_path


def test_a_push_inside_a_double_quoted_substitution_is_found(tmp_path: Path) -> None:
    assert len(gate.find_pushes('echo "$(git push origin main)"', tmp_path)) == 1


def test_a_shift_in_arithmetic_does_not_hide_a_later_push(tmp_path: Path) -> None:
    assert len(gate.find_pushes("x=$((1 << n))\ngit push origin main", tmp_path)) == 1


def test_a_redirected_delete_is_still_a_delete(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("git push origin :feature > /dev/null 2>&1", tmp_path)
    assert push.deletes_only is True


# --- known-bug regressions: gate behaviour ------------------------------------
def test_a_refreshed_graph_left_uncommitted_still_denies_the_push(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    (repo / "knowledge" / "code_graph.db").unlink()
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="x", root="src", generated="2026-07-30"),
        [
            Node(id="known", kind="K", anchors=[Anchor(KNOWN, "Known")]),
            Node(id="ranker", kind="K", anchors=[Anchor(RANKER, "Ranker")]),
        ],
        source_root=repo / "src",
    )
    out = json.loads(_call("git push origin main", repo, capsys))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_redirected_delete_is_allowed_on_a_stale_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    assert _call("git push origin :feature > out.log", repo, capsys) == ""


def test_a_push_of_a_clean_commit_is_not_blocked_by_a_stale_head(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    _git(repo, "branch", "clean", "HEAD~1")
    assert _call("git push origin clean", repo, capsys) == ""


def test_a_command_that_also_commits_says_the_commit_does_not_count(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = json.loads(_call("git commit -q --allow-empty -m refresh && git push origin main", repo, capsys))
    assert "does not count" in out["hookSpecificOutput"]["permissionDecisionReason"]


# --- review regressions: quoting, substitutions, redirects, matching pushes --
def test_quoted_punctuation_is_a_word_not_an_operator(tmp_path: Path) -> None:
    assert len(gate.find_pushes('echo ">" && git push origin main', tmp_path)) == 1
    assert len(gate.find_pushes("echo x | tr -d '>' && git push origin main", tmp_path)) == 1


def test_a_quoted_bracket_does_not_end_a_subshell(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("(cd sub && echo ')' && git push origin main)", tmp_path)
    assert push.cwd == tmp_path / "sub"
    (push,) = gate.find_pushes("(cd sub && echo ')'); git push origin main", tmp_path)
    assert push.cwd == tmp_path


def test_a_substitution_with_a_quoted_bracket_keeps_the_outer_push(tmp_path: Path) -> None:
    assert len(gate.find_pushes("MSG=\"$(sed 's/)//' f)\" && git push origin main", tmp_path)) == 1


def test_a_push_in_a_substitution_runs_in_the_folder_of_its_segment(tmp_path: Path) -> None:
    (push,) = gate.find_pushes('(cd sub && out="$(git push origin main)")', tmp_path)
    assert push.cwd == tmp_path / "sub"
    (push,) = gate.find_pushes('out="$(git push origin main)"; cd elsewhere', tmp_path)
    assert push.cwd == tmp_path


def test_a_fd_redirect_does_not_swallow_the_refspec(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("git push origin 2>&1 feature", tmp_path)
    assert push.args == ("origin", "feature")


def test_a_bare_colon_is_a_matching_push_not_a_delete(tmp_path: Path) -> None:
    (push,) = gate.find_pushes("git push origin +:", tmp_path)
    assert push.deletes_only is False


def test_a_force_matching_push_on_a_stale_repo_is_denied(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    out = json.loads(_call("git push origin +:", repo, capsys))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_refs_the_remote_already_has_are_not_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    repo = _make_repo(tmp_path, drift=(KNOWN,))
    bare = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")

    assert _call("git push --all origin", repo, capsys) == ""

    _git(repo, "branch", "fresh")
    out = json.loads(_call("git push --all origin", repo, capsys))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
