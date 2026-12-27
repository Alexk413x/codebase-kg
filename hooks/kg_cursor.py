"""Adapt Cursor hooks to the shared codebase-kg gates without changing other clients."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import kg_copilot as copilot
import kg_push_gate as push

QUERIES = copilot.QUERIES
SHELL_TOOLS = {"Shell", "Bash", "PowerShell"}


def _cwd(data: dict[str, Any]) -> str | None:
    cwd = data.get("cwd")
    if isinstance(cwd, str) and cwd:
        return cwd
    tool_input = data.get("tool_input")
    if isinstance(tool_input, dict):
        working = tool_input.get("working_directory")
        if isinstance(working, str) and working:
            return working
    roots = data.get("workspace_roots")
    if isinstance(roots, list) and roots and isinstance(roots[0], str) and roots[0]:
        return roots[0]
    return None


def _tool_input(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get("tool_input", {})
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    return dict(raw) if isinstance(raw, dict) else {}


def _query_name(tool: str) -> str:
    name = tool.removeprefix("MCP:")
    name = name.rsplit("/", 1)[-1]
    return name


def graph_query(tool: str) -> bool:
    if not tool.startswith("MCP:"):
        return False
    name = _query_name(tool)
    return any(name == query or name.endswith(("-" + query, "_" + query)) for query in QUERIES)


def normalize(data: dict[str, Any]) -> dict[str, Any]:
    tool = str(data.get("tool_name") or "")
    mapped = tool
    if tool == "Shell":
        mapped = "Bash"
    elif graph_query(tool):
        mapped = "mcp__codebase-kg__kg_search"
    session = data.get("session_id") or data.get("conversation_id") or "-"
    payload = {
        **data,
        "tool_name": mapped,
        "tool_input": _tool_input(data),
        "session_id": session if isinstance(session, str) else "-",
    }
    cwd = _cwd(data)
    if cwd is not None:
        payload["cwd"] = cwd
    return payload


def _translate(text: str, event: str) -> dict[str, Any]:
    text = text.strip()
    if not text:
        return {}
    try:
        result = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(result, dict):
        return {}
    specific = result.get("hookSpecificOutput")
    specific = specific if isinstance(specific, dict) else {}
    decision = specific.get("permissionDecision")
    reason = specific.get("permissionDecisionReason")
    reason = reason if isinstance(reason, str) else ""
    context = specific.get("additionalContext") or result.get("systemMessage")
    context = context if isinstance(context, str) else ""
    if context and copilot.gate.SERVER_DOWN_MESSAGE.split("{port}")[0] in context:
        context = (
            "codebase-kg: the authenticated stdio server is unavailable. "
            "This search is allowed. Reconnect codebase-kg from /mcp or restart the session."
        )
    out: dict[str, Any] = {}
    if decision in {"deny", "ask"}:
        # Cursor accepts "ask" on preToolUse but does not enforce it.
        out["permission"] = "deny"
        if reason:
            out["agent_message"] = reason
            out["user_message"] = reason
    elif decision == "allow":
        out["permission"] = "allow"
    if context and event != "pre":
        out["additional_context"] = context
    elif context and decision not in {"deny", "ask"} and event == "pre":
        # preToolUse has no documented additional_context field. Keep the warning
        # only when it can be shown without inventing a permission decision.
        out["agent_message"] = context
    return out


def _emit(out: dict[str, Any]) -> None:
    if out:
        print(json.dumps(out))


def run_pre(data: dict[str, Any]) -> None:
    payload = normalize(data)
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        tool = str(payload.get("tool_name") or "")
        if tool == "mcp__codebase-kg__kg_search":
            copilot.search_gate(payload)
        elif not copilot.gate._KG_TOOL.match(tool):
            copilot.search_gate(payload)
            if not captured.getvalue():
                push._run(payload)
    _emit(_translate(captured.getvalue(), "pre"))


def _commit_output(command: str, cwd: str) -> str:
    src = str(ROOT / "mcp" / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from codebase_kg import commit_check

    result = commit_check.call({"command": command, "cwd": cwd})
    try:
        text = result["content"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return ""
    return text if isinstance(text, str) else ""


def run_post(data: dict[str, Any]) -> None:
    payload = normalize(data)
    tool = str(data.get("tool_name") or "")
    if tool not in SHELL_TOOLS and payload.get("tool_name") not in {"Bash", "PowerShell"}:
        return
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    cwd = payload.get("cwd")
    if not isinstance(command, str) or not isinstance(cwd, str):
        return
    if "git" not in command or "commit" not in command:
        return
    _emit(_translate(_commit_output(command, cwd), "post"))


def _script_message(script: Path, payload: dict[str, Any]) -> str:
    try:
        proc = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = (proc.stdout or "").strip()
    if not text:
        return ""
    try:
        result = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(result, dict):
        return ""
    message = result.get("systemMessage")
    return message if isinstance(message, str) else ""


def run_session(data: dict[str, Any]) -> None:
    payload = normalize(data)
    messages = [
        _script_message(HERE / "kg_server_start.py", payload),
        _script_message(HERE / "kg_session_start.py", payload),
    ]
    text = "\n".join(m for m in messages if m)
    if text:
        print(json.dumps({"additional_context": text}))


def main() -> None:
    os.environ.pop("CLAUDE_PROJECT_DIR", None)
    mode = sys.argv[1] if len(sys.argv) == 2 else ""
    if mode not in {"pre", "post", "session"}:
        return
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return
        if mode == "pre":
            run_pre(data)
        elif mode == "post":
            run_post(data)
        elif data:
            run_session(data)
    except Exception:  # noqa: BLE001 - a hook failure must not block the tool call
        return


if __name__ == "__main__":
    main()
