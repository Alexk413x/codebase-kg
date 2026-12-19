"""The process a stdio client launches for each session: a pipe to one shared server.

Codex and other stdio clients launch it as `mcp/launch/kg-shim`. The shim is one
small process per session. It connects to one `--serve` server process per
machine and server build (`daemon.py`), starting it on first use, and relays
newline-delimited JSON-RPC between the session's stdio and that server's socket.

Each line passes through unchanged. The shim parses lines only to record the
session's `initialize` request and `notifications/initialized`, and which
requests still await a response. If the connection drops while the session's
stdin is open, the shim answers each request in flight with a JSON-RPC error,
reconnects the way it first connected, starting a new server if none answers,
replays the recorded setup, and then sends whatever the session wrote in the
meantime. If no shared server comes back, the rest of the session runs on a
private server, with the same replay. Stdin EOF ends the shim; it never
reconnects.

The handshake sends the shim's cwd and any explicit graph path (the first CLI
arg, else `$CODEBASE_KG_PATH`). The shared server's own cwd and environment
belong to no session, so every tool call resolves its graph from these.

A build is the package version plus a digest of the path, size and mtime of
every `*.py` in this package. A dev checkout and an installed copy at the same
version, or a working tree edited without a version bump, each get a server of
their own, so a session never talks to a server running other code.

If the shared server cannot be reached within `CODEBASE_KG_SHARED_TIMEOUT`
seconds (default 10), the shim runs a private stdio server as its child, so a
session never loses its tools. A shim that started the server itself waits up
to `CODEBASE_KG_SPAWN_TIMEOUT` seconds (default 25) instead, so a slow first
start does not make it start a second server. `CODEBASE_KG_SHARED=0` goes
straight to the private server. `CODEBASE_KG_CACHE_DIR` moves the state, lock and
log files.

Every server, shared or private, is one interpreter running `daemon.py` from this
checkout's `src` with `-I -S` (`server_command`). That interpreter is the one `uv` runs
`kg_cli.py` on when `uv` is installed, and the shim's base interpreter otherwise
(`server_python`); `CODEBASE_KG_UV_PYTHON=0` always takes the base interpreter. The server imports only the standard library, so there is no venv to
build and nothing to install.

Claude Code does not use the shim: `mcp/claude.mcp.json` points it at the same server over
HTTP (see `http_transport.py`), and so does a Codex configured by `kg_cli.py codex-config`. The HTTP port, the per-user HTTP token, `/health` and the
check that a port's holder is this user's server live here too, because the
SessionStart hook and `mcp/launch/kg_headers.py` load this file by path.

Stdlib only, and no imports from this package: `kg-shim` runs this file with a
bare system `python3`, outside any venv. The server imports it for the paths,
the build, the port, the settings readers and the JSON-RPC id and error shapes, so
the two sides cannot disagree about any of them.
"""

from __future__ import annotations

import os
import sys

if __name__ == "__main__":
    # Run as a file, this package's folder leads sys.path, so a module here that shares
    # a stdlib name (a selectors.py, say) would shadow the stdlib one that socket imports.
    _HERE = os.path.normcase(os.path.realpath(os.path.dirname(os.path.abspath(__file__))))
    sys.path[:] = [
        p for p in sys.path if os.path.normcase(os.path.realpath(p or os.curdir)) != _HERE
    ]

import hashlib
import http.client
import json
import math
import re
import secrets
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast


def env_float(names: str | tuple[str, ...], default: float) -> float:
    """The first of `names` set to a number, else `default`. Junk and nan count as unset; inf is a value."""
    for name in (names,) if isinstance(names, str) else names:
        try:
            value = float(os.environ.get(name, "").strip())
        except ValueError:
            continue
        if not math.isnan(value):
            return value
    return default


def env_int(names: str | tuple[str, ...], default: int) -> int:
    """The first of `names` set to a finite number, truncated to an integer, else `default`."""
    for name in (names,) if isinstance(names, str) else names:
        value = env_float(name, math.nan)
        if math.isfinite(value):
            return int(value)
    return default


PACKAGE_DIR = Path(__file__).resolve().parent
MCP_DIR = PACKAGE_DIR.parents[1]
CONNECT_BUDGET = env_float("CODEBASE_KG_SHARED_TIMEOUT", 10.0)
SPAWN_BUDGET = env_float("CODEBASE_KG_SPAWN_TIMEOUT", 25.0)
HANDSHAKE_TIMEOUT = 3.0
REPLAY_TIMEOUT = 30.0
RETRY_DELAYS = (0.0, 1.0, 2.0)
RESTARTED = "codebase-kg shared server restarted; retry the call"
RESTARTED_CODE = -32000
_POLL = 0.1
_CHUNK = 65536
_CONNECT_TIMEOUT = 0.25
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class Rejected(RuntimeError):
    """The server answered the handshake with an error."""


def cache_dir() -> Path:
    override = os.environ.get("CODEBASE_KG_CACHE_DIR")
    return Path(override) if override else user_cache_dir()


def user_cache_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "codebase-kg"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "codebase-kg"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "codebase-kg"


def package_version(mcp_dir: Path = MCP_DIR) -> str:
    try:
        text = (mcp_dir / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        text = ""
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if match:
        return match.group(1)
    from importlib.metadata import version

    return version("codebase-kg")


def server_build(package: Path = PACKAGE_DIR) -> str:
    return build_info(package)["build"]


RELEASE_MARKER = "RELEASE"
TAKEOVER_ENV = "CODEBASE_KG_TAKEOVER"


def released(package: Path = PACKAGE_DIR) -> bool:
    """True for a copy the release workflow built: only that workflow writes the marker file."""
    return (package / RELEASE_MARKER).is_file()


MOVES_A_ROOT = ("CLAUDE_CONFIG_DIR", "CODEX_HOME")


def install_roots() -> list[tuple[Path, int]]:
    """Where each client keeps the plugins it installed, and how many folders below it a plugin's root sits.

    Claude Code and Codex: `<root>/<marketplace>/<plugin>/<version>`. Copilot CLI:
    `<root>/<marketplace>/<plugin>`. Antigravity CLI, for every repository: `<root>/<plugin>`.
    Antigravity's folder inside one repository (`.agents/plugins`) is not here: any copy can sit in a
    repository, so such a copy counts only with the release marker.
    """
    try:
        home: Path | None = Path.home()
    except (RuntimeError, OSError):
        home = None
    claude, codex = os.environ.get("CLAUDE_CONFIG_DIR"), os.environ.get("CODEX_HOME")
    roots: list[tuple[Path, int]] = []
    if claude or home:
        roots.append((Path(claude) if claude else cast(Path, home) / ".claude", 3))
    if codex or home:
        roots.append((Path(codex) if codex else cast(Path, home) / ".codex", 3))
    roots = [(root / "plugins" / "cache", depth) for root, depth in roots]
    if home:
        roots += [(home / ".copilot" / "installed-plugins", 2), (home / ".gemini" / "config" / "plugins", 1)]
    return roots


def _both(path: Path) -> list[Path]:
    """The path as written and with links followed: a cache can be a link, and so can a plugin in it."""
    found = [Path(os.path.abspath(path))]
    try:
        found.append(path.resolve())
    except OSError:
        pass
    return found


def installed(package: Path | None = None) -> bool:
    """True when a client installed this copy: its plugin folder sits in a client's install root, at
    the depth that client puts a plugin. A marketplace install can hold the `main` tree, which has no
    release marker, so the place decides too."""
    packages = [package] if package is not None else [Path(os.path.abspath(__file__)).parent, PACKAGE_DIR]
    for found in packages:
        for plugin in _both(found.parents[2]):
            for root, depth in install_roots():
                for base in _both(root):
                    try:
                        below = Path(os.path.normcase(plugin)).relative_to(os.path.normcase(base))
                    except ValueError:
                        continue
                    if len(below.parts) == depth:
                        return True
    return False


def origin(package: Path = PACKAGE_DIR) -> str:
    """Names the folder this copy runs from, so a server can tell its own edited copy from another copy."""
    try:
        where = package.resolve()
    except OSError:
        where = package
    return hashlib.sha256(os.path.normcase(str(where)).encode()).hexdigest()[:12]


def build_info(package: Path = PACKAGE_DIR) -> dict[str, Any]:
    """The build, its package version, whether it is a release or installed, and the folder it runs from.

    `built`, the newest source mtime, is reported for the log and decides nothing.
    """
    digest = hashlib.sha256()
    built = 0.0
    for path in sorted(package.rglob("*.py")):
        try:
            stat = path.stat()
            content = path.read_bytes()
        except OSError:
            continue
        # Contents, not file times: a client that installs the same files again must not make a
        # new build, or the copy would replace its own running server.
        digest.update(f"{path}|{len(content)}\n".encode())
        digest.update(content)
        built = max(built, stat.st_mtime)
    version = package_version()
    return {"build": f"{version}+{digest.hexdigest()[:12]}", "version": version, "built": built,
            "released": released(package), "installed": installed(None if package == PACKAGE_DIR else package),
            "origin": origin(package)}


def _version_key(version: object) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", str(version))[:3])


def replaces(mine: dict[str, Any], theirs: dict[str, Any], takeover: bool | None = None) -> bool:
    """True when build `mine` may take the HTTP port from `theirs`.

    A release, or a copy a client installed, replaces a lower version. A copy replaces the
    server that runs from its own folder once its files changed. `CODEBASE_KG_TAKEOVER=1` lets
    a development copy replace any other build. Nothing else does: at one version the holder
    stays, so two copies never take the port from each other in turn, and a development copy
    serves nobody who did not ask for it. File times decide nothing.
    """
    if mine.get("build") == theirs.get("build"):
        return False
    if takeover is None:
        takeover = os.environ.get(TAKEOVER_ENV, "").strip() == "1"
    if takeover:
        return True
    if mine.get("origin") and mine.get("origin") == theirs.get("origin"):
        return True
    trusted = bool(mine.get("released") or mine.get("installed"))
    return trusted and _version_key(mine.get("version")) > _version_key(theirs.get("version"))


DEFAULT_HTTP_PORT = 47821


def http_port() -> int:
    """`CODEBASE_KG_PORT`, else the plugin's `server_port` setting, else 47821. 0 lets the OS pick."""
    for name in ("CODEBASE_KG_PORT", "CLAUDE_PLUGIN_OPTION_SERVER_PORT"):
        port = env_int(name, -1)
        if 0 <= port <= 65535:
            return port
    return DEFAULT_HTTP_PORT


_REPLACE_TRIES = 50
_REPLACE_WAIT = 0.02


def _write_temp(path: Path, data: bytes) -> Path:
    """A new file beside `path` that only this user can read, holding `data`.

    On Windows the mode bits are ignored; the per-user cache directory's
    inherited ACL is what keeps the contents private there.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return tmp


def replace_file(tmp: Path, path: Path) -> None:
    for _ in range(_REPLACE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            # Windows refuses to replace a file another process has open, such as a
            # server listing sessions or a shim reading the previous state.
            time.sleep(_REPLACE_WAIT)
    os.replace(tmp, path)


def write_atomic(path: Path, data: bytes) -> None:
    """Replace `path` with a file only this user can read, holding `data`."""
    replace_file(_write_temp(path, data), path)


def http_token_path() -> Path:
    return cache_dir() / "http-token"


def http_token(create: bool = False) -> str | None:
    """The per-user bearer token for the HTTP endpoint.

    One token serves every build and outlives each server: Claude Code keeps the
    headers it got at connect and sends them to a server that restarted since.
    """
    path = http_token_path()
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if token or not create:
        return token or None
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_hex(32)
    tmp = _write_temp(path, token.encode("utf-8"))
    try:
        try:
            os.link(tmp, path)
        except FileExistsError:
            existing = http_token()
            if existing:
                return existing
            replace_file(tmp, path)
        except OSError:
            # A filesystem without hard links.
            replace_file(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return token


FREE, OURS, OTHER, UNRESPONSIVE = "free", "codebase-kg", "other", "unresponsive"


def health(port: int, timeout: float = 1.0) -> tuple[str, dict[str, Any]]:
    """What answers `GET /health` on the port.

    `free`, `codebase-kg` with its reply, `unresponsive` for a listener that accepts the
    connection and then times out, or `other` for anything else.
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        # Windows retries a refused loopback connect for about a second rather than
        # failing at once, so a connect that does not finish quickly means nothing listens.
        conn.sock = socket.create_connection(("127.0.0.1", port), timeout=_CONNECT_TIMEOUT)
        conn.sock.settimeout(timeout)
    except OSError:
        conn.close()
        return FREE, {}
    try:
        conn.request("GET", "/health", headers={"Host": f"127.0.0.1:{port}"})
        response = conn.getresponse()
        body = response.read(_CHUNK)
    except socket.timeout:
        return UNRESPONSIVE, {}
    except (OSError, http.client.HTTPException):
        return OTHER, {}
    finally:
        conn.close()
    try:
        reply = json.loads(body)
    except ValueError:
        return OTHER, {}
    if response.status != 200 or not isinstance(reply, dict) or reply.get("service") != OURS:
        return OTHER, {}
    return OURS, reply


def verified_holder(port: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The `/health` reply and state file of the codebase-kg server on the port, once verified.

    The server's pid and port must match the state file it wrote, which only this
    user can read, and that pid must be alive. A program squatting on the port
    cannot pass, so nothing here sends it a credential.
    """
    kind, reply = health(port)
    if kind != OURS or not isinstance(reply.get("build"), str):
        return None
    state = read_state(reply["build"], port)
    if state is None or state.get("pid") != reply.get("pid") or state.get("http_port") != port:
        return None
    if not pid_alive(state["pid"]):
        return None
    return reply, state


def verified_token(port: int) -> str | None:
    """The HTTP token, only when the port answers as a verified codebase-kg server."""
    return http_token() if verified_holder(port) is not None else None


def request_shutdown(port: int, token: str) -> None:
    """Ask the server on the port to exit. Raises OSError or http.client.HTTPException if it cannot be reached."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
    try:
        conn.request("POST", "/shutdown", headers={
            "Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {token}", "Content-Length": "0",
        })
        conn.getresponse().read()
    finally:
        conn.close()


_BUILD = re.compile(r"[0-9A-Za-z][0-9A-Za-z.\-]{0,63}\+[0-9a-f]{12}")


def _build_file(build: str, suffix: str, port: int | None = None) -> Path:
    """`server-<build><suffix>` in the cache dir, for a build `server_build()` could have made.

    A build can arrive from an untrusted `/health` reply, so anything else, such as
    one with a path separator or `..`, raises ValueError instead of naming a file.
    With `port`, the name also holds the HTTP port, unless it is the default one or 0
    (the OS picks): builds before 0.18 look for the name without a port, and they share
    the default port.
    """
    if not isinstance(build, str) or not _BUILD.fullmatch(build) or ".." in build:
        raise ValueError(f"not a codebase-kg build: {build!r}")
    base = cache_dir()
    tag = "" if port in (None, 0, DEFAULT_HTTP_PORT) else f"-p{int(port)}"
    path = base / f"server-{build}{tag}{suffix}"
    # Compared as written, not resolved: on Windows a folder resolves to another spelling once it
    # exists, so two servers that started together in a new cache folder failed here.
    if path.parent != base or path.name != f"server-{build}{tag}{suffix}":
        raise ValueError(f"not a codebase-kg build: {build!r}")
    return path


def state_path(build: str, port: int | None = None) -> Path:
    """One state file per build and HTTP port, so one build can serve two ports at once."""
    return _build_file(build, ".json", http_port() if port is None else port)


def lock_path(build: str, port: int | None = None) -> Path:
    return _build_file(build, ".lock", http_port() if port is None else port)


def log_path(build: str) -> Path:
    return _build_file(build, ".log")


def read_state(build: str, port: int | None = None) -> dict[str, Any] | None:
    """The state file of `build` on the port, else the one named without a port.

    A build before 0.18 writes only the second name on any port. A caller that needs
    the server of one port checks `http_port` in what it gets (`verified_holder`).
    """
    state = None
    try:
        paths = dict.fromkeys((state_path(build, port), _build_file(build, ".json")))
    except ValueError:
        return None
    for path in paths:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            continue
    if not isinstance(state, dict) or state.get("version") != build:
        return None
    if not all(isinstance(state.get(k), t) for k, t in (("port", int), ("pid", int), ("token", str))):
        return None
    return state


def clear_dead_states() -> None:
    """Remove the state files of servers that no longer run. A killed server leaves its own behind."""
    try:
        found = list(cache_dir().glob("server-*.json"))
    except OSError:
        return
    for path in found:
        try:
            pid = json.loads(path.read_text(encoding="utf-8")).get("pid")
            if isinstance(pid, int) and not pid_alive(pid):
                path.unlink()
        except (OSError, ValueError, AttributeError):
            continue


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    # An exited child stays a zombie until its parent waits for it, and signal 0
    # still reaches a zombie. Without the reap and the state check, the shim that
    # started a server reports it alive after it has exited.
    try:
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return not _is_zombie(pid)


def _is_zombie(pid: int) -> bool:
    """Whether the system reports the process as exited and not yet reaped; False where it will not say."""
    if sys.platform == "darwin":
        try:
            state = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                                   timeout=5, check=False).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return state.lstrip().startswith("Z")
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            return handle.read().rpartition(b")")[2].split()[:1] == [b"Z"]
    except OSError:
        return False


SESSION_TTL = 12 * 3600.0
_NOT_THE_AGENT = frozenset(("py", "pyw", "bash", "sh", "zsh", "dash", "fish", "cmd", "powershell", "pwsh", "env",
                            "uv", "uvx", "conhost", "winpty", "timeout"))


def _process_table() -> dict[int, tuple[int, str]]:
    """Every process as `pid -> (parent pid, lower-case name without .exe)`; empty when the system will not say."""
    rows: list[tuple[int, int, str]] = []
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)
        if snapshot is None or snapshot == ctypes.c_void_p(-1).value:
            return {}
        try:
            entry = Entry()
            entry.dwSize = ctypes.sizeof(Entry)
            more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                rows.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
                more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)
    else:
        try:
            out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True,
                                 timeout=5, check=False).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                rows.append((int(parts[0]), int(parts[1]), parts[2]))
    table = {}
    for pid, parent, name in rows:
        base = re.split(r"[\\/]", name.strip())[-1].lower()
        table[pid] = (parent, base.removesuffix(".exe"))
    return table


def agent_pid() -> int | None:
    """The pid of the agent that runs this hook: the nearest ancestor that is not an interpreter or shell.

    None when the chain cannot be read, so a caller must not rely on the pid alone.
    """
    table = _process_table()
    pid = os.getppid()
    for _ in range(12):
        found = table.get(pid)
        if found is None:
            return None
        parent, name = found
        if name not in _NOT_THE_AGENT and not name.startswith("python"):
            return pid
        pid = parent
    return None


def agent_name() -> str:
    """The agent's pid as the `X-Codebase-KG-Agent` header value, or `unknown`."""
    pid = agent_pid()
    return str(pid) if pid else "unknown"


def sessions_dir() -> Path:
    return cache_dir() / "sessions"


_SESSION_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z_.\-]{0,63}")


def _session_file(session: str) -> Path | None:
    """The registry file for a session id, or None for an id that is not a plain file name."""
    return sessions_dir() / f"{session}.json" if _SESSION_ID.fullmatch(session) else None


def register_session(session: str, pid: int | None) -> bool:
    """Record that an agent session uses the server. `pid` is the agent's process, or None if unknown."""
    path = _session_file(session)
    if path is None:
        return False
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_atomic(path, json.dumps({"pid": pid, "at": time.time()}).encode("utf-8"))
    return True


def unregister_session(session: str) -> bool:
    path = _session_file(session)
    if path is None:
        return False
    for _ in range(_REPLACE_TRIES):
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except PermissionError:
            time.sleep(_REPLACE_WAIT)
    return False


def live_sessions() -> list[str]:
    """The registered sessions that are still running; a session whose agent exited, or whose record is stale, is dropped.

    A session with no known pid stays until `SESSION_TTL` after it registered.
    """
    found: list[str] = []
    try:
        names = sorted(os.listdir(sessions_dir()))
    except OSError:
        return found
    for name in names:
        if not name.endswith(".json"):
            continue
        path = sessions_dir() / name
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            pid, at = record.get("pid"), float(record.get("at") or 0.0)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        alive = pid_alive(pid) if isinstance(pid, int) else time.time() - at < SESSION_TTL
        if alive:
            found.append(name[:-5])
        else:
            try:
                path.unlink()
            except OSError:
                pass
    return found


Connected =tuple[socket.socket, bytes, dict[str, Any]]


def handshake(state: dict[str, Any], hello: dict[str, Any]) -> Connected:
    """Connect and handshake: the socket, any bytes read past the reply, and the reply."""
    sock = socket.create_connection(("127.0.0.1", state["port"]), timeout=HANDSHAKE_TIMEOUT)
    try:
        sock.sendall(json.dumps({**hello, "token": state["token"]}).encode("utf-8") + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("server closed the connection during the handshake")
            buf += chunk
            if len(buf) > _CHUNK:
                raise ConnectionError("handshake reply too long")
        line, _, rest = buf.partition(b"\n")
        reply = json.loads(line)
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            error = reply.get("error") if isinstance(reply, dict) else reply
            raise Rejected(str(error))
        sock.settimeout(None)
        return sock, rest, reply
    except BaseException:
        sock.close()
        raise


def _try_connect(build: str, hello: dict[str, Any]) -> Connected | None:
    state = read_state(build)
    if state is None or not pid_alive(state["pid"]):
        return None
    try:
        return handshake(state, hello)
    except (OSError, ValueError, Rejected):
        return None


def _lock_abandoned(lock: Path) -> bool:
    """True when the lock is old, or its holder is a process that no longer exists."""
    if time.time() - lock.stat().st_mtime > max(CONNECT_BUDGET, SPAWN_BUDGET) * 2:
        return True
    holder = lock.read_text(encoding="utf-8").strip()
    return holder.isdigit() and not pid_alive(int(holder))


_REAP_STALE = 10.0  # a reaper that left its marker behind this long ago has died


def _clear_abandoned(lock: Path) -> bool:
    """Remove `lock` if it is still abandoned, one process at a time.

    Two processes that both judged the lock abandoned must not both remove it: the
    second would delete the first's fresh lock, and both would then hold it. So the
    removal runs under a second exclusive-create marker, and the lock is judged
    again inside it. Returns False when another process is clearing it.
    """
    marker = lock.with_name(lock.name + ".reap")
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            if time.time() - marker.stat().st_mtime > _REAP_STALE:
                marker.unlink()
        except OSError:
            pass
        return False
    except OSError:
        return False
    os.close(fd)
    try:
        if _lock_abandoned(lock):
            lock.unlink()
        return True
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    finally:
        try:
            marker.unlink()
        except OSError:
            pass


def take_lock(build: str) -> bool:
    lock = lock_path(build)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            abandoned = _lock_abandoned(lock)
        except (OSError, ValueError):
            return False
        if abandoned and _clear_abandoned(lock):
            return take_lock(build)
        return False
    with os.fdopen(fd, "w") as f:
        f.write(str(os.getpid()))
    return True


def release_lock(build: str) -> None:
    """Remove the spawn lock, but only if this process still holds it: a lock cleared
    as abandoned and taken by another process is not ours to delete."""
    lock = lock_path(build)
    try:
        if lock.read_text(encoding="utf-8").strip() == str(os.getpid()):
            lock.unlink()
    except OSError:
        pass


@contextmanager
def spawn_lock(build: str) -> Iterator[bool]:
    """Yield whether this process took the spawn lock, and release it on exit if it did."""
    locked = take_lock(build)
    try:
        yield locked
    finally:
        if locked:
            release_lock(build)


_SERVER_ENTRY = "import sys; sys.path.insert(0, sys.argv.pop(1)); from codebase_kg.daemon import main; main()"


def base_python() -> str:
    # A Windows venv's python.exe is a launcher that runs the base interpreter as a
    # second process; the server and its workers need nothing from a venv, so skip the launcher.
    return getattr(sys, "_base_executable", None) or sys.executable


def find_program(name: str) -> str | None:
    """The program `name` on PATH, never one in the working folder.

    `shutil.which` looks in the working folder first on Windows, and this code runs inside a
    repository, which may hold a program of that name. Only absolute PATH entries other than
    the working folder count.
    """
    here = Path.cwd().resolve()
    names = [f"{name}{ext}" for ext in (".exe", ".cmd", ".bat")] if sys.platform == "win32" else [name]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = Path(entry.strip('"'))
        if not entry or not folder.is_absolute():
            continue
        try:
            if folder.resolve() == here:
                continue
        except OSError:
            continue
        for candidate in (folder / each for each in names):
            if candidate.is_file() and (sys.platform == "win32" or os.access(candidate, os.X_OK)):
                return str(candidate)
    return None


_UV_PYTHON: list[str] = []


def _ask_uv() -> str:
    if os.environ.get("CODEBASE_KG_UV_PYTHON", "").strip() == "0":
        return ""
    uv = find_program("uv")
    if not uv:
        return ""
    try:
        # Run outside the repository and with --no-config: a repository's uv settings must not
        # choose the interpreter the shared server runs on.
        cache_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        out = subprocess.run(
            [uv, "python", "find", "--system", "--no-project", "--no-config", ">=3.9"],
            check=False, cwd=str(cache_dir()), stdin=subprocess.DEVNULL, capture_output=True,
            timeout=10, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    path = Path(out.stdout.decode("utf-8", "replace").strip() or ".")
    return str(path) if out.returncode == 0 and path.is_absolute() and path.is_file() else ""


def uv_python() -> str | None:
    if not _UV_PYTHON:
        _UV_PYTHON.append(_ask_uv())
    return _UV_PYTHON[0] or None


def server_python() -> str:
    # SQLite lays a database file out differently from one version to the next. The server
    # and the CLI both write the committed graph, so they run on one interpreter where they can.
    return uv_python() or base_python()


def server_command(*extra: str) -> list[str]:
    return [server_python(), "-I", "-S", "-c", _SERVER_ENTRY, str(MCP_DIR / "src"), *extra]


def spawn_server(build: str) -> subprocess.Popen[bytes]:
    env = dict(os.environ)
    env.pop("CODEBASE_KG_PATH", None)
    if sys.platform == "win32":
        # CREATE_NO_WINDOW rather than DETACHED_PROCESS: a detached process gives each
        # console child it starts a new, visible console window.
        flags = NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        # The host may run this shim in a job that kills its children when the
        # session closes, taking the shared server with it. Breaking away keeps it
        # alive; a job that forbids breakaway refuses the flag, so retry without.
        attempts = [flags | _CREATE_BREAKAWAY_FROM_JOB, flags]
    else:
        attempts = [0]
    with open(log_path(build), "ab") as log:
        def start(flags: int) -> subprocess.Popen[bytes]:
            return subprocess.Popen(
                server_command("--serve"), cwd=str(cache_dir()), env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
                creationflags=flags, start_new_session=sys.platform != "win32",
            )

        for flags in attempts[:-1]:
            try:
                return start(flags)
            except OSError:
                pass
        return start(attempts[-1])


def spawn_server_outside_job(build: str) -> None:
    """Start the server as a WMI child, which is outside the caller's Windows job object.

    Codex runs an HTTP headers helper in a job object that refuses breakaway and
    kills every descendant when the helper exits, so `spawn_server` leaves no server behind there.
    """
    # The WMI child inherits nothing from this process, so forward every setting the
    # server reads: the CODEBASE_KG_* overrides, the plugin's CLAUDE_PLUGIN_OPTION_* settings
    # (`server_port`, `max_workers`), and the two variables that move a client's plugin folder,
    # or the server would not find itself installed (`install_roots`) and leave the port.
    env = {
        k: v for k, v in os.environ.items()
        if (k.startswith(("CODEBASE_KG_", "CLAUDE_PLUGIN_OPTION_")) and k != "CODEBASE_KG_PATH") or k in MOVES_A_ROOT
    }
    code = (
        f"import os,sys;sys.stderr=open({str(log_path(build))!r},'a',encoding='utf-8',buffering=1);"
        f"os.environ.update({env!r});{_SERVER_ENTRY}"
    )
    command = subprocess.list2cmdline([server_python(), "-I", "-S", "-c", code, str(MCP_DIR / "src"), "--serve"])
    # Without ShowWindow=0 the new python.exe gets a console of its own, and with Windows
    # Terminal as the default terminal that console opens a blank terminal window.
    create = (
        "$si = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0}; "
        "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{CommandLine=$env:KG_COMMAND; CurrentDirectory=$env:KG_CWD; ProcessStartupInformation=$si}; "
        "exit [int]$r.ReturnValue"
    )
    powershell = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    done = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", create],
        env={**os.environ, "KG_COMMAND": command, "KG_CWD": str(cache_dir())},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW, timeout=SPAWN_BUDGET, check=False,
    )
    if done.returncode != 0:
        raise OSError(f"WMI could not start the server (Win32_Process.Create returned {done.returncode})")


def spawn_server_detached(build: str) -> subprocess.Popen[bytes] | None:
    """Start the server where no host job can end it, or fall back to `spawn_server`.

    On Windows the WMI start is tried first: a plain child of a host that closes its job
    with the session leaves no server behind, and the job may refuse breakaway.
    Returns None when WMI started it, because there is no process handle to poll.
    """
    if sys.platform == "win32":
        try:
            spawn_server_outside_job(build)
            return None
        except (OSError, subprocess.SubprocessError):
            pass
    return spawn_server(build)


def shared_connection(
    build: str, hello: dict[str, Any], budget: float = CONNECT_BUDGET,
    cancel: threading.Event | None = None,
) -> Connected | None:
    """Connect to the shared server, starting it if no live one answers."""
    deadline = time.monotonic() + budget
    try:
        cache_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return None
    locked = False
    server: subprocess.Popen[bytes] | None = None
    try:
        while time.monotonic() < deadline and not (cancel and cancel.is_set()):
            conn = _try_connect(build, hello)
            if conn is not None:
                return conn
            if server is not None and server.poll() is not None:
                return None
            if not locked and take_lock(build):
                locked = True
                conn = _try_connect(build, hello)
                if conn is not None:
                    return conn
                if cancel and cancel.is_set():
                    return None
                try:
                    server = spawn_server_detached(build)
                except OSError:
                    return None
                deadline = max(deadline, time.monotonic() + SPAWN_BUDGET)
            time.sleep(_POLL)
        return None
    finally:
        if locked:
            release_lock(build)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


class _Lines:
    def __init__(self, data: bytes = b"") -> None:
        self._buf = bytearray(data)
        self._scanned = 0

    def feed(self, data: bytes) -> None:
        self._buf += data

    def pop(self) -> bytes | None:
        end = self._buf.find(b"\n", self._scanned)
        if end < 0:
            self._scanned = len(self._buf)
            return None
        line = bytes(self._buf[:end + 1])
        del self._buf[:end + 1]
        self._scanned = 0
        return line

    def rest(self) -> bytes:
        return bytes(self._buf)


class _Link:
    def __init__(self, pending: bytes = b"") -> None:
        self._lines = _Lines(pending)

    def line(self) -> bytes | None:
        while (line := self._lines.pop()) is None:
            try:
                data = self._recv()
            except OSError:
                return None
            if not data:
                return None
            self._lines.feed(data)
        return line

    def _recv(self) -> bytes:
        raise NotImplementedError

    def send(self, data: bytes) -> None:
        raise NotImplementedError

    def set_timeout(self, seconds: float | None) -> None:
        pass

    def close_write(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def exit_code(self) -> int:
        return 0


class _SharedLink(_Link):
    def __init__(self, sock: socket.socket, pending: bytes = b"") -> None:
        super().__init__(pending)
        self._sock = sock

    def _recv(self) -> bytes:
        return self._sock.recv(_CHUNK)

    def send(self, data: bytes) -> None:
        self._sock.sendall(data)

    def set_timeout(self, seconds: float | None) -> None:
        self._sock.settimeout(seconds)

    def close_write(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def close(self) -> None:
        self._sock.close()


class _PrivateLink(_Link):
    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        super().__init__()
        self._proc = proc
        assert proc.stdin is not None and proc.stdout is not None
        self._stdin = proc.stdin
        self._stdout = proc.stdout

    def _recv(self) -> bytes:
        return os.read(self._stdout.fileno(), _CHUNK)

    def send(self, data: bytes) -> None:
        self._stdin.write(data)
        self._stdin.flush()

    def close_write(self) -> None:
        try:
            self._stdin.close()
        except OSError:
            pass

    def close(self) -> None:
        self.close_write()
        self._stdout.close()

    def exit_code(self) -> int:
        return self._proc.wait()


def _messages(line: bytes) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(line)
    except ValueError:
        return []
    items = parsed if isinstance(parsed, list) else [parsed]
    return [m for m in items if isinstance(m, dict)]


def valid_id(message: dict[str, Any]) -> str | int | None:
    """The message's JSON-RPC id, or None when it has none or one that is not a string or integer."""
    value = message.get("id")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    return value


def rpc_error(request_id: object, code: int, message: str, data: object = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _is_response(message: dict[str, Any]) -> bool:
    return "method" not in message and ("result" in message or "error" in message)


class Relay:
    def __init__(self, hello: dict[str, Any], args: list[str]) -> None:
        self._hello = hello
        self._args = args
        self._lock = threading.Lock()
        self._stdout = threading.Lock()
        self._link: _Link | None = None
        self._queue: list[tuple[bytes, list[dict[str, Any]]]] = []
        self._inflight: dict[str | int, None] = {}
        self._init: bytes | None = None
        self._init_id: str | int | None = None
        self._init_answered = False
        self._initialized: bytes | None = None
        self._eof = threading.Event()

    def run(self, link: _Link) -> int:
        self._link = link
        threading.Thread(target=self._read_client, daemon=True).start()
        while True:
            while (line := link.line()) is not None:
                self._to_client(line)
            link.close()
            if self._eof.is_set():
                return link.exit_code()
            recovered = self._recover()
            if recovered is None:
                return 0 if self._eof.is_set() else 1
            link = recovered

    def _read_client(self) -> None:
        lines = _Lines()
        try:
            while data := os.read(0, _CHUNK):
                lines.feed(data)
                while (line := lines.pop()) is not None:
                    self._from_client(line)
        except OSError:
            pass
        rest = lines.rest()
        if rest:
            self._from_client(rest)
        with self._lock:
            self._eof.set()
            link = self._link
        if link is not None:
            link.close_write()

    def _from_client(self, line: bytes) -> None:
        messages = _messages(line)
        with self._lock:
            link = self._link
            if link is None:
                self._queue.append((line, messages))
                return
            self._record(line, messages)
        try:
            link.send(line)
        except (OSError, ValueError):
            # A private link's pipe raises ValueError, not OSError, once it is closed.
            pass

    def _record(self, line: bytes, messages: list[dict[str, Any]]) -> None:
        for message in messages:
            method, request_id = message.get("method"), valid_id(message)
            if method == "notifications/initialized" and self._initialized is None:
                self._initialized = line
            if method is None or request_id is None:
                continue
            self._inflight[request_id] = None
            if method == "initialize" and self._init is None:
                self._init, self._init_id = line, request_id

    def _to_client(self, line: bytes) -> None:
        if self._inflight:
            for message in _messages(line):
                response_id = valid_id(message)
                if response_id is None or not _is_response(message):
                    continue
                with self._lock:
                    self._inflight.pop(response_id, None)
                    if response_id == self._init_id:
                        self._init_answered = True
        self._write(line)

    def _write(self, data: bytes) -> None:
        with self._stdout:
            try:
                _write_all(1, data)
            except OSError:
                pass

    def _recover(self) -> _Link | None:
        with self._lock:
            self._link = None
            # An unanswered initialize stays in flight: the replay resends it, and the
            # new server's answer is the one the client is waiting for.
            lost = [request_id for request_id in self._inflight
                    if request_id != self._init_id or self._init_answered]
            for request_id in lost:
                del self._inflight[request_id]
        for request_id in lost:
            self._write(json.dumps(rpc_error(request_id, RESTARTED_CODE, RESTARTED)).encode("utf-8") + b"\n")
        print("codebase-kg: lost the server; reconnecting", file=sys.stderr)
        for delay in RETRY_DELAYS:
            if self._eof.wait(delay):
                return None
            build = server_build()
            conn = shared_connection(build, {**self._hello, "version": build}, cancel=self._eof)
            if conn is None:
                continue
            sock, pending, reply = conn
            link = _SharedLink(sock, pending)
            if self._resume(link):
                print(f"codebase-kg: reconnected to the shared server (pid {reply.get('pid')})",
                      file=sys.stderr)
                return link
            link.close()
        if self._eof.is_set():
            return None
        print("codebase-kg: shared server unavailable; running a private one", file=sys.stderr)
        try:
            proc = subprocess.Popen(server_command(*self._args), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE)
        except OSError as exc:
            print(f"codebase-kg: cannot start the server: {exc}", file=sys.stderr)
            return None
        private = _PrivateLink(proc)
        if self._resume(private):
            return private
        private.close()
        proc.kill()
        return None

    def _resume(self, link: _Link) -> bool:
        with self._lock:
            init, answered, initialized = self._init, self._init_answered, self._initialized
        try:
            link.set_timeout(REPLAY_TIMEOUT)
            if init is not None:
                link.send(init)
            if init is not None and answered:
                # The client already has an initialize result and must never see a
                # second one, so the new server's answer to the replay is dropped.
                while True:
                    line = link.line()
                    if line is None:
                        return False
                    if any(valid_id(m) == self._init_id and _is_response(m) for m in _messages(line)):
                        break
                    self._to_client(line)
            if initialized is not None:
                link.send(initialized)
            link.set_timeout(None)
        except OSError:
            return False
        while True:
            with self._lock:
                queued, self._queue = self._queue, []
                for line, messages in queued:
                    self._record(line, messages)
                if not queued:
                    self._link = link
                    closing = self._eof.is_set()
                    break
            try:
                for line, _ in queued:
                    link.send(line)
            except (OSError, ValueError):
                # A dead link ends the read loop, which answers every recorded request with an error.
                pass
        if closing:
            link.close_write()
        return True


def run_private(args: list[str]) -> int:
    """A per-session stdio server, sharing this process's stdin and stdout."""
    try:
        return subprocess.call(server_command(*args))
    except OSError as exc:
        print(f"codebase-kg: cannot start the server: {exc}", file=sys.stderr)
        return 1


BRIDGE_START_WAIT = 10.0
CLIENT_HEADER, CWD_HEADER, GRAPH_HEADER = "X-Codebase-KG-Client", "X-Codebase-KG-Cwd", "X-Codebase-KG-Graph"
AGENT_HEADER = "X-Codebase-KG-Agent"


def ensure_http_server(wait: float = BRIDGE_START_WAIT) -> bool:
    """True once the HTTP port holds this build or one it may not replace, starting this build when it does not."""
    port = http_port()
    mine = build_info()

    def serving() -> bool:
        kind, theirs = health(port, timeout=0.5)
        return kind == OURS and not replaces(mine, theirs)

    if serving():
        return True
    if health(port, timeout=0.5)[0] == OTHER:
        return False
    cache_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    with spawn_lock(mine["build"]) as locked:
        if locked:
            spawn_server_detached(mine["build"])
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if serving():
                return True
            time.sleep(_POLL)
    return False


def _load_bridge() -> Any:
    """`slipspace/bridge.py`, loaded by path: this file runs outside the package when a launcher starts it."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("codebase_kg_bridge", PACKAGE_DIR / "slipspace" / "bridge.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load the bridge")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bridge_headers(port: int, fixed: dict[str, str]) -> Any:
    """The function the bridge calls for each new connection's headers: `fixed`, plus the token for a verified holder."""

    def headers(refresh: bool) -> dict[str, str]:
        # The bridge calls this once for each new connection. Verify the holder every time and cache
        # nothing: after the server exits, another program can bind the port, and a cached token would
        # be sent to it.
        token = verified_token(port)
        return {**fixed, "Authorization": f"Bearer {token}"} if token else dict(fixed)

    return headers


def run_bridge(args: list[str]) -> int:
    """Serve this session's stdio from the shared server's HTTP endpoint.

    The session's folder and explicit graph path travel as request headers on every
    call, so the server keeps nothing for the session and a restart loses nothing.
    """
    from urllib.parse import quote

    explicit = args[0] if args and args[0].strip() else os.environ.get("CODEBASE_KG_PATH")
    if not ensure_http_server():
        print("codebase-kg: shared server unavailable; running a private one", file=sys.stderr)
        return run_private(args)
    port = http_port()
    fixed = {CLIENT_HEADER: f"bridge-{secrets.token_hex(8)}", CWD_HEADER: quote(os.getcwd(), safe="/\\:")}
    if explicit:
        fixed[GRAPH_HEADER] = quote(str(Path(explicit).resolve()), safe="/\\:")

    session = f"bridge-{os.getpid()}"

    def register() -> None:
        try:
            register_session(session, agent_pid() or os.getpid())
        except OSError:
            pass

    # On its own thread: reading the process table for the agent's pid takes longer than the first request.
    threading.Thread(target=register, daemon=True).start()
    print(f"codebase-kg: bridging to the shared server on port {port}", file=sys.stderr)
    try:
        return _load_bridge().Bridge(port, bridge_headers(port, fixed), ensure_http_server, name="the codebase-kg server").run()
    finally:
        try:
            unregister_session(session)
        except OSError:
            pass


HOOK_PREFIX = "kg_hook_"
SEARCH_BUDGET, GIT_BUDGET = 1.5, 20.0


def hook_is_push(name: str, arguments: Any) -> bool:
    """True for the gate call of a command that may hold a `git push`.

    The relay sends these while it leaves the server alone after a failure: a search that got no
    answer in time must not let the next push through unchecked.
    """
    if name != "kg_hook_pre":
        return False
    tool_input = arguments.get("tool_input") if isinstance(arguments, dict) else None
    text = tool_input if isinstance(tool_input, str) else json.dumps(tool_input or "")
    return "git" in text and "push" in text


def hook_budget(name: str, arguments: Any) -> float:
    """Seconds the server gets for one hook call. A search decision takes milliseconds; a push or a
    commit runs git in the repository."""
    if name == "kg_hook_commit_check" or hook_is_push(name, arguments):
        return GIT_BUDGET
    return SEARCH_BUDGET


def run_hooks() -> int:
    """Serve this session's hook calls on stdio, from the shared server when it answers."""
    port = http_port()
    fixed = {CLIENT_HEADER: f"hooks-{secrets.token_hex(8)}"}
    agent: list[str] = []

    def headers(refresh: bool) -> dict[str, str]:
        if not agent:
            agent.append(agent_name())
        token = verified_token(port)
        own = {**fixed, AGENT_HEADER: agent[0]}
        return {**own, "Authorization": f"Bearer {token}"} if token else own

    off = (f"codebase-kg: the server on port {port} does not answer its hooks, so the search gate, the commit "
           f"check and the push gate are off. They return when it does.")
    on = "codebase-kg: the server answers its hooks again. The search gate, the commit check and the push gate are back on."
    info = {"name": "codebase-kg-hooks", "version": package_version()}
    return _load_bridge().HookRelay(
        port, headers, ensure_http_server, off, on, hook_budget, HOOK_PREFIX, info, always=hook_is_push,
    ).run()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--hooks"]:
        return run_hooks()
    if os.environ.get("CODEBASE_KG_SHARED", "").strip() == "0":
        return run_private(args)
    if os.environ.get("CODEBASE_KG_BRIDGE", "").strip() == "1":
        return run_bridge(args)
    explicit = args[0] if args and args[0].strip() else os.environ.get("CODEBASE_KG_PATH")
    build = server_build()
    hello = {
        "version": build,
        "cwd": os.getcwd(),
        "graph_path": str(Path(explicit).resolve()) if explicit else None,
    }
    conn = shared_connection(build, hello)
    if conn is None:
        print("codebase-kg: shared server unavailable; running a private one", file=sys.stderr)
        return run_private(args)
    sock, pending, reply = conn
    print(f"codebase-kg: connected to the shared server (pid {reply.get('pid')})", file=sys.stderr)
    return Relay(hello, args).run(_SharedLink(sock, pending))


if __name__ == "__main__":
    sys.exit(main())
