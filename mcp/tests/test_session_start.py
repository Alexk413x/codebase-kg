"""The SessionStart notice — the one thing that sees an unwired clone.

`core.hooksPath` and the `diff.codegraph.*` settings live in `.git/config`,
which git never clones. A repo can commit the checkers, the wrappers and the
`.gitattributes` line and still hand every fresh checkout inert hooks and
"Binary files differ", with no error anywhere. This hook notices, says one line,
and — the property these tests exist for — **wires nothing**. Its one write to
git config moves the release an installed diff driver pins.

The silence cases matter as much as the message: a hook that speaks in a repo
that made a different choice is a nag, and gets turned off.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from codebase_kg.models import Anchor, Meta, Node, Requirement, RequirementLink
from codebase_kg.staleness import fingerprint
from codebase_kg.writer import build, content_sha

PLUGIN = Path(__file__).resolve().parent.parent.parent
HOOKS = PLUGIN / "hooks"
GIT_HOOKS = PLUGIN / "git-hooks"
sys.path.insert(0, str(HOOKS))

import kg_session_start as hook
from _shim_loader import load_checker

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None, reason="git is not installed"
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(repo)},
    )
    return proc.stdout.strip()


def _graph(repo: Path) -> None:
    (repo / "knowledge").mkdir(parents=True, exist_ok=True)
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="t", root="src", generated="2026-08-01"),
        [Node(id="a", kind="Domain", description="A.", anchors=[Anchor("A.py", "A")],
              edges=[], section="S")],
    )


def _vendor(repo: Path, into: str = ".githooks") -> Path:
    d = repo / into
    d.mkdir(parents=True, exist_ok=True)
    for name in ("kg_pre_commit.py", "kg_pre_push.py", "pre-commit", "pre-push",
                 "install.sh"):
        shutil.copy(GIT_HOOKS / name, d / name)
    return d


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # CLAUDE_PROJECT_DIR outranks the payload cwd; a developer's real value would
    # point every test at their own repo.
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv("SKIP_KG", raising=False)
    monkeypatch.setattr(hook, "serves_installs", lambda: True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repo with a graph and the checkers vendored, nothing configured."""
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _graph(r)
    _vendor(r)
    return r


def test_fires_on_an_unwired_clone(repo: Path) -> None:
    msg = hook.advice(repo)
    assert msg is not None
    assert "install.sh" in msg


def test_names_the_command_for_the_configured_hooks_dir(tmp_path: Path) -> None:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _graph(r)
    _vendor(r, into="tools/hooks")
    _git(r, "config", "core.hooksPath", "tools/hooks")
    msg = hook.advice(r)
    assert msg is not None and "sh tools/hooks/install.sh" in msg


def test_falls_back_to_the_command_when_no_installer_is_vendored(repo: Path) -> None:
    (repo / ".githooks" / "install.sh").unlink()
    msg = hook.advice(repo)
    assert msg is not None and "/codebase-kg:setup" in msg


def test_silent_outside_a_git_work_tree(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    _graph(plain)
    _vendor(plain)
    assert hook.advice(plain) is None


def test_silent_in_a_repo_with_no_graph(tmp_path: Path) -> None:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _vendor(r)
    assert hook.advice(r) is None


def test_silent_when_the_checkers_are_not_vendored(tmp_path: Path) -> None:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _graph(r)
    assert hook.advice(r) is None


def test_silent_when_fully_wired(repo: Path) -> None:
    _git(repo, "config", "core.hooksPath", ".githooks")
    _git(repo, "config", "diff.codegraph.textconv", "uvx --quiet --from x codebase-kg-export")
    assert hook.advice(repo) is None


def test_fires_when_only_the_textconv_half_is_missing(repo: Path) -> None:
    """The half that setup used to verify in the shell that had just set it."""
    _git(repo, "config", "core.hooksPath", ".githooks")
    msg = hook.advice(repo)
    assert msg is not None and "graph diffs" in msg


def test_never_nags_a_repo_whose_hooks_point_elsewhere(repo: Path) -> None:
    """A deliberate choice. Suggesting a clobber is worse than saying nothing."""
    other = repo / "other-hooks"
    other.mkdir()
    _git(repo, "config", "core.hooksPath", "other-hooks")
    assert hook.advice(repo) is None


def test_mutates_nothing(repo: Path) -> None:
    """The hard constraint. Git leaves .git/config out of a clone so that cloning
    cannot cause code to run; a hook that wired core.hooksPath would undo that."""
    before = (repo / ".git" / "config").read_text(encoding="utf-8")
    assert hook.advice(repo) is not None
    assert (repo / ".git" / "config").read_text(encoding="utf-8") == before
    assert _git(repo, "config", "--get", "core.hooksPath") == ""
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == ""


def test_the_hook_source_runs_no_write_command() -> None:
    """Pins the constraint against the source, not just against one run."""
    src = (HOOKS / "kg_session_start.py").read_text(encoding="utf-8")
    assert "--get" in src
    for banned in ("update-index", "check-ignore --", "config --replace"):
        assert banned not in src
    # Every `_git` call is a read. The one write is `repin`, which sets the
    # textconv of a driver that is already installed and nothing else.
    assert src.count('_git(') >= 3
    assert src.count('"config", "diff.codegraph.textconv", moved') == 1
    assert '"core.hooksPath",' not in src.replace('"--get", "core.hooksPath"', "")


def test_main_is_silent_on_a_malformed_payload(capsys: pytest.CaptureFixture[str]) -> None:
    class _Stdin:
        def read(self) -> str:
            return "not json"

    old = sys.stdin
    sys.stdin = _Stdin()  # type: ignore[assignment]
    try:
        hook.main()
    finally:
        sys.stdin = old
    assert capsys.readouterr().out == ""


def test_skip_kg_silences_it(repo: Path, monkeypatch: pytest.MonkeyPatch,
                             capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SKIP_KG", "1")

    class _Stdin:
        def read(self) -> str:
            return f'{{"cwd": {str(repo)!r}}}'

    old = sys.stdin
    sys.stdin = _Stdin()  # type: ignore[assignment]
    try:
        hook.main()
    finally:
        sys.stdin = old
    assert capsys.readouterr().out == ""


# --- a stale graph-diff pin ---------------------------------------------------
URL = "uvx --quiet --from \"git+https://github.com/Alexk413x/codebase-kg.git@codebase-kg--v{}#subdirectory=mcp\" codebase-kg-export"


def test_a_pin_older_than_the_plugin_is_reported() -> None:
    why = hook.stale_pin(URL.format("0.5.3"), "0.8.2")
    assert why is not None and "0.5.3" in why and "0.8.2" in why


@pytest.mark.parametrize("pinned", ["0.8.2", "0.9.0"])
def test_a_current_or_newer_pin_is_silent(pinned: str) -> None:
    assert hook.stale_pin(URL.format(pinned), "0.8.2") is None


def test_a_pin_to_a_missing_plugin_folder_is_reported(tmp_path: Path) -> None:
    gone = (tmp_path / "cache" / "codebase-kg" / "codebase-kg" / "0.2.3" / "mcp" / "src").as_posix()
    textconv = f"python -c \"import sys; sys.path.insert(0, '{gone}'); from codebase_kg.export import main; main()\""
    why = hook.stale_pin(textconv, "0.8.2")
    assert why is not None and "0.2.3" in why


def test_a_pin_to_an_existing_plugin_folder_is_silent(tmp_path: Path) -> None:
    here = tmp_path / "codebase-kg" / "mcp"
    here.mkdir(parents=True)
    assert hook.stale_pin(f'uvx --from "{here.as_posix()}" codebase-kg-export', "0.8.2") is None


def test_someone_elses_driver_is_not_ours_to_judge() -> None:
    assert hook.stale_pin("my-own-exporter --json", "0.8.2") is None


def _wire(repo: Path, textconv: str) -> None:
    _git(repo, "config", "core.hooksPath", ".githooks")
    _git(repo, "config", "diff.codegraph.textconv", textconv)


def test_a_stale_pin_moves_to_the_installed_release(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(hook, "plugin_version", lambda: "0.8.2")
    monkeypatch.setattr(hook, "tag_published", lambda url, v: asked.append((url, v)) or True)
    _wire(repo, URL.format("0.1.0"))
    msg = hook.advice(repo)
    assert msg is not None and "0.1.0" in msg and "0.8.2" in msg and "setup" not in msg
    assert asked == [("https://github.com/Alexk413x/codebase-kg.git", "0.8.2")]
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == URL.format("0.8.2")
    assert hook.advice(repo) is None  # current now, so the next session is silent


def test_a_development_copy_never_moves_a_pin(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A checkout's version is not a release: a session of it moved a clone's pin to a version it had
    not released."""
    newest = hook.SCHEMA_SINCE[max(hook.SCHEMA_SINCE)]
    monkeypatch.setattr(hook, "serves_installs", lambda: False)
    monkeypatch.setattr(hook, "plugin_version", lambda: "999.0.0")
    monkeypatch.setattr(hook, "tag_published", lambda url, v: pytest.fail("asked for the tag"))
    _wire(repo, URL.format(newest))
    assert hook.advice(repo) is None
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == URL.format(newest)

    schema = int(hook.graph_meta(repo / "knowledge" / "code_graph.db", "schema_version"))
    monkeypatch.setattr(hook, "SCHEMA_SINCE", {schema: "0.7.0"})
    _wire(repo, URL.format("0.6.1"))
    msg = hook.advice(repo)
    assert msg is not None and "0.6.1" in msg and "/codebase-kg:setup" in msg and "moved" not in msg
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == URL.format("0.6.1")


def test_this_checkout_is_a_development_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    assert hook.serves_installs() is False


def test_a_stale_pin_stays_when_the_new_tag_is_not_published(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A driver that names a missing tag makes `git diff` on the graph fail."""
    newest = hook.SCHEMA_SINCE[max(hook.SCHEMA_SINCE)]
    monkeypatch.setattr(hook, "plugin_version", lambda: "999.0.0")
    monkeypatch.setattr(hook, "tag_published", lambda url, v: False)
    _wire(repo, URL.format(newest))
    assert hook.advice(repo) is None
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == URL.format(newest)


def test_an_unmoved_pin_that_cannot_read_the_graph_is_reported(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Silence is right only while the old exporter still reads the graph."""
    monkeypatch.setattr(hook, "plugin_version", lambda: "0.8.2")
    monkeypatch.setattr(hook, "tag_published", lambda url, v: False)
    schema = int(hook.graph_meta(repo / "knowledge" / "code_graph.db", "schema_version"))
    monkeypatch.setattr(hook, "SCHEMA_SINCE", {schema: "0.7.0"})
    _wire(repo, URL.format("0.6.1"))
    msg = hook.advice(repo)
    assert msg is not None and "0.6.1" in msg and "0.7.0" in msg and f"schema v{schema}" in msg
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == URL.format("0.6.1")
    _wire(repo, URL.format("0.7.0"))
    assert hook.advice(repo) is None


def test_the_newest_schema_names_its_first_release() -> None:
    """A schema bump without a row here leaves a broken pin unreported."""
    from codebase_kg.schema import MIN_READABLE_VERSION, SCHEMA_VERSION

    assert set(range(MIN_READABLE_VERSION + 1, SCHEMA_VERSION + 1)) <= set(hook.SCHEMA_SINCE)


def test_a_newer_pin_is_never_moved_back(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook, "tag_published", lambda url, v: True)
    assert hook.repin(repo, URL.format("0.9.0"), "0.8.2") is None
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == ""


def test_the_notice_names_setup_for_a_missing_plugin_folder(repo: Path, tmp_path: Path) -> None:
    gone = (tmp_path / "gone" / "codebase-kg" / "kg_cli.py").as_posix()
    textconv = f'python3 "{gone}" textconv'
    _wire(repo, textconv)
    msg = hook.advice(repo)
    assert msg is not None and "/codebase-kg:setup" in msg
    assert _git(repo, "config", "--get", "diff.codegraph.textconv") == textconv


def test_an_unreachable_remote_is_not_a_published_tag(tmp_path: Path) -> None:
    assert hook.tag_published((tmp_path / "no-such-repo").as_uri(), "0.8.2") is False


def test_a_stale_pin_on_an_offline_machine_stays_inside_the_hook_timeout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """hooks.json allows 10 s. Every git call, however slow, draws on one budget."""
    clock = [1000.0]
    calls: list[float] = []

    def slow(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        limit = float(kwargs["timeout"])  # type: ignore[arg-type]
        calls.append(limit)
        clock[0] += limit
        raise subprocess.TimeoutExpired(command, limit)

    _wire(repo, URL.format("0.1.0"))
    monkeypatch.setattr(hook, "plugin_version", lambda: "0.8.2")
    monkeypatch.setattr(hook.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hook, "_deadline", clock[0] + hook.HOOK_BUDGET)
    monkeypatch.setattr(hook.subprocess, "run", slow)
    assert hook.advice(repo) is None
    assert calls and sum(calls) <= hook.HOOK_BUDGET < 10
    assert clock[0] - 1000.0 < 10


def test_every_git_call_is_skipped_once_the_budget_is_spent(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "_deadline", hook.time.monotonic() - 1)
    monkeypatch.setattr(hook.subprocess, "run", lambda *a, **k: pytest.fail("a git call ran"))
    assert hook._git(repo, "status") == ""
    assert hook.tag_published("https://example.invalid/x.git", "1.0.0") is False
    assert hook.repin(repo, URL.format("0.1.0"), "0.8.2") is None


def test_a_url_that_looks_like_an_option_is_not_read_as_one(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(hook.subprocess, "run", run)
    url = "--upload-pack=touch x"
    assert hook.tag_published(url, "0.8.2") is False
    (command,) = seen
    assert command[command.index(url) - 1] == "--"


@pytest.fixture
def hinting(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The hint switched on, with its record in a cache folder of the test's own."""
    monkeypatch.delenv(hook.PLATFORM_HINT_ENV, raising=False)
    monkeypatch.setenv("CODEBASE_KG_CACHE_DIR", str(tmp_path / "cache"))
    return repo


def _mounts(tmp_path: Path, *rows: str) -> Path:
    table = tmp_path / "mounts"
    table.write_text("".join(f"{row}\n" for row in rows), encoding="utf-8")
    return table


def test_native_windows_gets_the_wsl_hint_once(hinting: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook, "on_windows", lambda: True)
    msg = hook.platform_hint(hinting)
    assert msg is not None and "WSL 2" in msg and hook.WSL_GUIDE in msg
    assert hook.platform_hint(hinting) is None


def test_a_project_on_a_windows_drive_in_wsl_gets_one_hint_per_project(
    hinting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "on_windows", lambda: False)
    monkeypatch.setattr(hook, "in_wsl", lambda: True)
    monkeypatch.setattr(hook, "windows_mount", lambda proj: "/mnt/c")
    msg = hook.platform_hint(hinting)
    assert msg is not None and "/mnt/c" in msg and "Linux home folder" in msg
    assert hook.platform_hint(hinting) is None
    other = tmp_path / "other"
    other.mkdir()
    _graph(other)
    assert hook.platform_hint(other) is not None


def test_a_project_on_the_linux_file_system_gets_no_hint(
    hinting: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "on_windows", lambda: False)
    monkeypatch.setattr(hook, "in_wsl", lambda: True)
    monkeypatch.setattr(hook, "windows_mount", lambda proj: None)
    assert hook.platform_hint(hinting) is None


def test_linux_outside_wsl_and_macos_get_no_hint(hinting: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook, "on_windows", lambda: False)
    monkeypatch.setattr(hook, "in_wsl", lambda: False)
    assert hook.platform_hint(hinting) is None


def test_the_hint_is_silent_without_a_graph(hinting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook, "on_windows", lambda: True)
    bare = tmp_path / "bare"
    bare.mkdir()
    assert hook.platform_hint(bare) is None
    assert hook.platform_hint(hinting) is not None


def test_the_hint_can_be_turned_off_for_a_clone_and_for_the_machine(
    hinting: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "on_windows", lambda: True)
    monkeypatch.setenv(hook.PLATFORM_HINT_ENV, "off")
    assert hook.platform_hint(hinting) is None
    monkeypatch.delenv(hook.PLATFORM_HINT_ENV)
    local = hinting / ".claude" / "codebase-kg.local.md"
    local.parent.mkdir()
    local.write_text("---\nplatform_hint: off\n---\n", encoding="utf-8")
    assert hook.platform_hint(hinting) is None
    local.unlink()
    assert hook.platform_hint(hinting) is not None


def test_a_cache_folder_that_cannot_be_written_gives_no_hint(
    hinting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a record the hint would repeat in every session."""
    monkeypatch.setattr(hook, "on_windows", lambda: True)
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv("CODEBASE_KG_CACHE_DIR", str(blocker / "cache"))
    assert hook.platform_hint(hinting) is None


def test_the_mount_table_names_the_windows_drive_that_holds_a_project(tmp_path: Path) -> None:
    table = _mounts(
        tmp_path,
        "/dev/sdc / ext4 rw 0 0",
        r"C:\134 /mnt/c 9p rw 0 0",
        r"D:\134 /mnt/my\040drive drvfs rw 0 0",
        "tmpfs /mnt/c/linux tmpfs rw 0 0",
    )
    assert hook.windows_mount(Path("/mnt/c/Users/a/repo"), table) == "/mnt/c"
    assert hook.windows_mount(Path("/mnt/c"), table) == "/mnt/c"
    assert hook.windows_mount(Path("/mnt/my drive/repo"), table) == "/mnt/my drive"
    assert hook.windows_mount(Path("/home/a/repo"), table) is None
    assert hook.windows_mount(Path("/mnt/cache/repo"), table) is None
    assert hook.windows_mount(Path("/mnt/c/linux/repo"), table) is None
    assert hook.windows_mount(Path("/mnt/c/repo"), tmp_path / "absent") is None


RULE = "The app keeps its data."
PROOF = "A restart reads the same data."
ONE_SUSPECT = "1 requirement links are suspect; kg_requirement shows them"
TWO_SUSPECT = "2 requirement links are suspect; kg_requirement shows them"


def _code(name: str) -> bytes:
    return f"{name} = 1\n".encode()


def _link(
    node: str, *, kind: str = "implemented-by", rule: str = RULE, proof: str = PROOF
) -> RequirementLink:
    digests = {f"{node}.py": content_sha(_code(node))}
    return RequirementLink(
        kind, node_id=node, fingerprint=fingerprint(rule, proof, digests), cleared_reason="read"
    )


def _rule(links: list[RequirementLink], ident: str = "R-1", text: str = RULE) -> Requirement:
    return Requirement(
        id=ident, title="Data is kept", requirement=text, acceptance=PROOF, origin="stated",
        links=links,
    )


def _requirements(
    repo: Path,
    requirements: list[Requirement],
    *,
    version: int | None = None,
    root: str = "src",
) -> Path:
    source = repo / root
    source.mkdir(parents=True, exist_ok=True)
    for name in "abc":
        (source / f"{name}.py").write_bytes(_code(name))
    (repo / "knowledge").mkdir(parents=True, exist_ok=True)
    build(
        repo / "knowledge" / "code_graph.db",
        Meta(codebase="t", root=root, generated="2026-08-01"),
        [Node(id=n, kind="Domain", description="A node.", anchors=[Anchor(f"{n}.py", n)],
              edges=[], section="S") for n in "abc"],
        requirements=requirements,
        version=version,
    )
    return source


def _change(source: Path, *names: str) -> None:
    for name in names:
        (source / f"{name}.py").write_bytes(b"changed = 2\n")


def _run_main(repo: Path, monkeypatch: pytest.MonkeyPatch,
              capsys: pytest.CaptureFixture[str]) -> str:
    monkeypatch.setenv(hook.PLATFORM_HINT_ENV, "off")
    monkeypatch.setattr(sys, "argv", ["kg_session_start.py"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(repo)})))
    hook.main()
    out = capsys.readouterr().out
    return json.loads(out)["systemMessage"] if out else ""


def test_a_changed_file_is_counted_for_every_link_to_it(repo: Path) -> None:
    source = _requirements(repo, [
        _rule([_link("a"), _link("b", kind="tested-by")]),
        _rule([_link("a")], "R-2"),
    ])
    _change(source, "a")
    assert hook.requirement_line(repo) == TWO_SUSPECT


def test_a_changed_requirement_text_makes_the_link_suspect(repo: Path) -> None:
    _requirements(repo, [_rule([_link("a", rule="The old text.")])])
    assert hook.requirement_line(repo) == ONE_SUSPECT


def test_a_wired_clone_still_gets_the_requirement_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _change(_requirements(repo, [_rule([_link("a")])]), "a")
    _wire(repo, "uvx --quiet --from x codebase-kg-export")
    assert hook.advice(repo) is None
    assert _run_main(repo, monkeypatch, capsys) == ONE_SUSPECT


def test_the_requirement_line_follows_the_wiring_advice(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _change(_requirements(repo, [_rule([_link("a"), _link("b")])]), "a", "b")
    wiring = hook.advice(repo)
    assert wiring is not None
    assert _run_main(repo, monkeypatch, capsys) == f"{wiring}\n{TWO_SUSPECT}"


def test_the_line_needs_no_git_work_tree(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    _change(_requirements(plain, [_rule([_link("a")])]), "a")
    assert hook.requirement_line(plain) == ONE_SUSPECT


@pytest.mark.parametrize(
    ("requirements", "version"),
    [
        ([_rule([_link("a"), RequirementLink("tested-by", node_id="b")])], None),
        ([_rule([RequirementLink("implemented-by", target="../x/code_graph.db#n")])], None),
        ([_rule([])], None),
        ([], None),
        ([], 4),
        ([], 3),
    ],
    ids=["confirmed-and-unconfirmed", "target-only", "unlinked", "no-requirements", "v4", "v3"],
)
def test_a_graph_without_suspect_links_adds_nothing(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    requirements: list[Requirement],
    version: int | None,
) -> None:
    _requirements(repo, requirements, version=version)
    wiring = hook.advice(repo)
    assert wiring is not None
    assert hook.requirement_line(repo) is None
    assert _run_main(repo, monkeypatch, capsys) == wiring


def test_a_checkout_with_other_line_endings_stays_confirmed(repo: Path) -> None:
    source = _requirements(repo, [_rule([_link("a")])])
    (source / "a.py").write_bytes(_code("a").replace(b"\n", b"\r\n"))
    assert hook.requirement_line(repo) is None


def test_a_missing_source_file_is_not_suspect(repo: Path) -> None:
    source = _requirements(repo, [_rule([_link("a"), _link("b")])])
    (source / "a.py").unlink()
    assert hook.requirement_line(repo) is None
    _change(source, "b")
    assert hook.requirement_line(repo) == ONE_SUSPECT


def test_a_file_that_cannot_be_read_is_left_out_of_the_count(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _requirements(repo, [_rule([_link("a"), _link("b")])])
    _change(source, "a", "b")
    read = Path.read_bytes

    def refuse(path: Path) -> bytes:
        if path.name == "a.py":
            raise PermissionError(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    assert hook.requirement_line(repo) == ONE_SUSPECT


@pytest.mark.parametrize("root", ["", "app/src"])
def test_anchors_resolve_from_the_graph_root(repo: Path, root: str) -> None:
    source = _requirements(repo, [_rule([_link("a")])], root=root)
    assert hook.requirement_line(repo) is None
    _change(source, "a")
    assert hook.requirement_line(repo) == ONE_SUSPECT


def test_a_configured_root_wins_over_the_graph_root(repo: Path) -> None:
    _requirements(repo, [_rule([_link("a")])])
    (repo / "lib").mkdir()
    (repo / "lib" / "a.py").write_bytes(b"changed = 2\n")
    local = repo / ".claude" / "codebase-kg.local.md"
    local.parent.mkdir()
    local.write_text("---\nroot: lib\n---\n", encoding="utf-8")
    assert hook.requirement_line(repo) == ONE_SUSPECT


def test_only_the_files_of_linked_nodes_are_digested(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _requirements(repo, [_rule([_link("a"), _link("b")]), _rule([_link("a")], "R-2")])
    seen: list[bytes] = []
    checker = load_checker()
    digest = checker.content_sha
    monkeypatch.setattr(checker, "content_sha", lambda data: seen.append(data) or digest(data))
    monkeypatch.setattr(hook, "load_checker", lambda: checker)
    assert hook.requirement_line(repo) is None
    assert sorted(seen) == [_code("a"), _code("b")]


@pytest.mark.parametrize(
    "requirements",
    [
        [_rule([RequirementLink("implemented-by", node_id="a")])],
        [_rule([])],
        [],
    ],
    ids=["unconfirmed-only", "unlinked", "no-requirements"],
)
def test_the_checker_is_not_loaded_without_a_fingerprinted_link(
    repo: Path, monkeypatch: pytest.MonkeyPatch, requirements: list[Requirement]
) -> None:
    _requirements(repo, requirements)
    monkeypatch.setattr(hook, "load_checker", lambda: pytest.fail("the checker was loaded"))
    assert hook.requirement_line(repo) is None


def test_only_fingerprinted_links_are_digested(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _requirements(repo, [_rule([_link("a"), RequirementLink("tested-by", node_id="b")])])
    seen: list[bytes] = []
    checker = load_checker()
    digest = checker.content_sha
    monkeypatch.setattr(checker, "content_sha", lambda data: seen.append(data) or digest(data))
    monkeypatch.setattr(hook, "load_checker", lambda: checker)
    assert hook.requirement_line(repo) is None
    assert seen == [_code("a")]


def test_no_graph_gives_no_requirement_line(tmp_path: Path) -> None:
    assert hook.requirement_line(tmp_path) is None


def test_a_graph_that_is_not_a_database_gives_no_requirement_line(repo: Path) -> None:
    (repo / "knowledge" / "code_graph.db").write_bytes(b"not a database")
    assert hook.requirement_line(repo) is None


def test_a_spent_budget_skips_the_requirement_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _change(_requirements(repo, [_rule([_link("a")])]), "a")
    monkeypatch.setattr(hook, "_deadline", hook.time.monotonic() - 1)
    monkeypatch.setattr(hook, "load_checker", lambda: pytest.fail("the checker was loaded"))
    assert hook.requirement_line(repo) is None


def test_a_deadline_that_passes_while_digesting_gives_no_partial_count(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _change(_requirements(repo, [_rule([_link("a"), _link("b")])]), "a", "b")
    clock = [1000.0]
    digested: list[bytes] = []
    checker = load_checker()
    digest = checker.content_sha

    def slow(data: bytes) -> str:
        digested.append(data)
        clock[0] += hook.HOOK_BUDGET
        return digest(data)

    monkeypatch.setattr(checker, "content_sha", slow)
    monkeypatch.setattr(hook, "load_checker", lambda: checker)
    monkeypatch.setattr(hook.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hook, "_deadline", clock[0] + hook.HOOK_BUDGET)
    assert hook.requirement_line(repo) is None
    assert len(digested) == 1


@pytest.mark.parametrize(
    "error", [OSError("gone"), SyntaxError("bad"), AttributeError("missing"), RuntimeError("x")]
)
def test_a_checker_failure_keeps_the_other_lines(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    _change(_requirements(repo, [_rule([_link("a")])]), "a")

    def broken() -> ModuleType:
        raise error

    monkeypatch.setattr(hook, "load_checker", broken)
    wiring = hook.advice(repo)
    assert wiring is not None
    assert hook.requirement_line(repo) is None
    assert _run_main(repo, monkeypatch, capsys) == wiring


def test_skip_kg_silences_the_requirement_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _change(_requirements(repo, [_rule([_link("a")])]), "a")
    monkeypatch.setenv("SKIP_KG", "1")
    assert _run_main(repo, monkeypatch, capsys) == ""


def test_running_the_hook_writes_no_bytecode_beside_the_checker(
    repo: Path, tmp_path: Path
) -> None:
    _change(_requirements(repo, [_rule([_link("a")])]), "a")
    plugin = tmp_path / "plugin"
    for folder in ("hooks", "git-hooks"):
        shutil.copytree(PLUGIN / folder, plugin / folder,
                        ignore=shutil.ignore_patterns("__pycache__"))
    unset = ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "CLAUDE_PROJECT_DIR", "SKIP_KG")
    env = {k: v for k, v in os.environ.items() if k not in unset}
    proc = subprocess.run(
        [sys.executable, str(plugin / "hooks" / "kg_session_start.py")],
        input=json.dumps({"cwd": str(repo)}),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={**env, hook.PLATFORM_HINT_ENV: "off"},
    )
    assert ONE_SUSPECT in json.loads(proc.stdout)["systemMessage"].splitlines()
    assert not (plugin / "git-hooks" / "__pycache__").exists()


def test_schema_5_names_its_first_release() -> None:
    assert hook.SCHEMA_SINCE[5] == "0.19.0"
