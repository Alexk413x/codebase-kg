"""Windows and WSL share drives, a repo's `.git/config` and a loopback port.

The hooks run on one side and read paths and settings the other side wrote. Each test injects the
platform, so every case runs on Linux, macOS and Windows alike.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import _config as cfg_mod
import kg_search_gate as search_gate
import kg_server_start as server_start
import kg_session_start as session_start

not_windows = pytest.mark.skipif(sys.platform == "win32", reason="simulates WSL on a POSIX host")


@pytest.mark.parametrize(("system", "env", "release", "expected"), [
    ("linux", {"WSL_DISTRO_NAME": "Ubuntu"}, "6.1.0", True),
    ("linux", {}, "5.15.153.1-microsoft-standard-WSL2", True),
    ("linux", {}, "6.8.0-45-generic", False),
    ("darwin", {"WSL_DISTRO_NAME": "Ubuntu"}, "23.0.0", False),
    ("win32", {"WSL_DISTRO_NAME": "Ubuntu"}, "10", False),
])
def test_in_wsl_reads_the_distro_name_and_the_kernel_release(
    system: str, env: dict[str, str], release: str, expected: bool
) -> None:
    assert cfg_mod.in_wsl(system, env, release) is expected


@pytest.mark.parametrize(("raw", "expected"), [
    ("C:\\Users\\me\\repo", "/mnt/c/Users/me/repo"),
    ("C:/Users/me/repo", "/mnt/c/Users/me/repo"),
    ("d:\\work\\src", "/mnt/d/work/src"),
    ("X:\\", "/mnt/x"),
    ("/home/me/repo", "/home/me/repo"),
    ("/c/Users/me", "/c/Users/me"),
    ("src\\ui", "src\\ui"),
    ("C:", "C:"),
])
def test_wsl_maps_a_windows_drive_path_to_its_mount(raw: str, expected: str) -> None:
    assert cfg_mod.as_local_path(raw, "linux", True) == Path(expected)


@pytest.mark.parametrize(("raw", "expected"), [
    ("/mnt/c/Users/me/repo", "C:/Users/me/repo"),
    ("/mnt/d", "D:/"),
    ("/c/Users/me/repo", "c:/Users/me/repo"),
    ("C:/Users/me/repo", "C:/Users/me/repo"),
    ("/mnt/cache/x", "/mnt/cache/x"),
    ("/home/me/repo", "/home/me/repo"),
])
def test_windows_maps_a_wsl_mount_and_a_git_bash_path_to_a_drive(raw: str, expected: str) -> None:
    assert cfg_mod.as_local_path(raw, "win32", False) == Path(expected)


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_plain_linux_and_macos_keep_every_path_as_written(system: str) -> None:
    for raw in ("C:\\Users\\me", "C:/Users/me", "/mnt/c/Users/me", "/c/Users/me"):
        assert cfg_mod.as_local_path(raw, system, False) == Path(raw)


@pytest.mark.parametrize(("raw", "system", "wsl", "expected"), [
    ("C:/Users/me/codebase-kg", "linux", True, True),
    ("C:\\Users\\me\\codebase-kg", "linux", True, True),
    ("/home/me/codebase-kg", "linux", True, False),
    ("/mnt/c/Users/me/codebase-kg", "linux", True, False),
    ("/home/me/.claude/plugins/codebase-kg", "win32", False, True),
    ("/c/Users/me/codebase-kg", "win32", False, False),
    ("/mnt/c/Users/me/codebase-kg", "win32", False, False),
    ("//server/share/codebase-kg", "win32", False, False),
    ("C:/Users/me/codebase-kg", "win32", False, False),
    ("C:/Users/me/codebase-kg", "linux", False, False),
    ("/home/me/codebase-kg", "darwin", False, False),
])
def test_on_other_side_names_the_paths_the_other_system_wrote(
    raw: str, system: str, wsl: bool, expected: bool
) -> None:
    assert cfg_mod.on_other_side(raw, system, wsl) is expected


@not_windows
def test_the_search_gate_resolves_a_windows_drive_path_in_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfg_mod, "in_wsl", lambda *args, **kwargs: True)
    assert search_gate._resolve("C:\\Users\\me\\repo\\src", Path("/home/me")) == Path("/mnt/c/Users/me/repo/src")
    assert search_gate._resolve("src", Path("/mnt/c/repo")) == Path("/mnt/c/repo/src")
    assert search_gate.glob_pattern_root("C:\\Users\\me\\repo\\**\\*.py") == Path("/mnt/c/Users/me/repo")


@not_windows
def test_the_push_gate_follows_a_windows_drive_path_in_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    import kg_push_gate as push_gate

    monkeypatch.setattr(cfg_mod, "in_wsl", lambda *args, **kwargs: True)
    (push,) = push_gate.find_pushes("git -C C:/Users/me/repo push", Path("/home/me"))
    assert push.cwd == Path("/mnt/c/Users/me/repo")


@not_windows
def test_the_project_folder_follows_a_windows_drive_cwd_in_wsl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setattr(cfg_mod, "in_wsl", lambda *args, **kwargs: True)
    seen: list[str] = []
    real = cfg_mod.as_local_path
    monkeypatch.setattr(cfg_mod, "as_local_path", lambda raw, *a, **k: seen.append(raw) or real(raw, *a, **k))
    cfg_mod.project_dir("C:\\Users\\me\\repo")
    assert seen == ["C:\\Users\\me\\repo"]


# --- a textconv path the other system wrote ------------------------------------
def _on(monkeypatch: pytest.MonkeyPatch, system: str, wsl: bool) -> None:
    monkeypatch.setattr(session_start, "as_local_path", lambda raw: cfg_mod.as_local_path(raw, system, wsl))
    monkeypatch.setattr(session_start, "on_other_side", lambda raw: cfg_mod.on_other_side(raw, system, wsl))


GONE = 'uvx --from "{}/codebase-kg/mcp" codebase-kg-export'


def test_wsl_does_not_report_a_windows_plugin_path_that_it_cannot_open(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch, "linux", True)
    textconv = GONE.format("C:/gone/plugins/cache/codebase-kg")
    assert session_start.stale_pin(textconv, "0.18.1") is None


def test_wsl_still_reports_its_own_missing_plugin_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch, "linux", True)
    why = session_start.stale_pin(GONE.format("/gone/plugins/cache/codebase-kg"), "0.18.1")
    assert why is not None and "no longer exists" in why


def test_windows_does_not_report_a_linux_plugin_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch, "win32", False)
    textconv = GONE.format("/home/me/.claude/plugins/cache/codebase-kg")
    assert session_start.stale_pin(textconv, "0.18.1") is None


def test_windows_still_reports_its_own_missing_plugin_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch, "win32", False)
    why = session_start.stale_pin(GONE.format("C:/gone/plugins/cache/codebase-kg"), "0.18.1")
    assert why is not None and "no longer exists" in why


def test_plain_linux_reports_a_missing_drive_path_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch, "linux", False)
    why = session_start.stale_pin(GONE.format("C:/gone/plugins/cache/codebase-kg"), "0.18.1")
    assert why is not None and "no longer exists" in why


def test_a_drive_path_that_resolves_in_wsl_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = tmp_path / "codebase-kg" / "mcp"
    plugin.mkdir(parents=True)
    monkeypatch.setattr(session_start, "as_local_path", lambda raw: plugin)
    monkeypatch.setattr(session_start, "on_other_side", lambda raw: False)
    assert session_start.stale_pin(GONE.format("C:/Users/me/plugins/cache/codebase-kg"), "0.18.1") is None


# --- the line for a server on the port that this session cannot use ------------
def test_wsl_is_told_about_a_windows_server_and_mirrored_networking() -> None:
    line = server_start.unverified_message(47821, "linux", True)
    assert "\n" not in line and "47821" in line
    assert "Windows" in line and "networkingMode=mirrored" in line


def test_windows_is_told_about_a_server_in_wsl() -> None:
    line = server_start.unverified_message(47821, "win32", False)
    assert "\n" not in line
    assert "WSL 2" in line and "NAT" in line and "mirrored" in line


@pytest.mark.parametrize(("system", "wsl"), [("linux", True), ("win32", False), ("darwin", False)])
def test_every_variant_names_both_ways_to_fix_it(system: str, wsl: bool) -> None:
    line = server_start.unverified_message(47821, system, wsl)
    assert "server_port" in line and "CODEBASE_KG_PORT" in line
    assert "kg_cli.py server stop" in line and "cannot use" in line and "WSL" in line
