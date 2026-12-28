"""Adapt Agent Plugins 1.1 portable hooks to the shared codebase-kg gates.

A client that loads the plugin as an Agent Plugins 1.1 package runs this through
`hooks/kg-agent-plugins` for SessionStart, PreToolUse and PostToolUse. The event
comes from `hook_event_name` on stdin. Where the client sends a `tool_profile`,
the profile decides what the call is (`shell`, `mcp`, `file.read`, `file.modify`);
otherwise the native `tool_name` and `tool_input` are read the way the Cursor
adapter reads them.

Output follows the 1.1 contract: nothing on stdout for no opinion (`{}` is not a
valid no-opinion result), `{"decision": "deny", "reason": ...}` or
`{"decision": "allow"}` on PreToolUse, and `{"additional_context": ...}` on
SessionStart and PostToolUse.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("PLUGIN_ROOT") or HERE.parent).resolve()
sys.path.insert(0, str(HERE))

import kg_copilot as copilot
import kg_cursor as cursor
import kg_push_gate as push

SEARCH_TOOLS = {
    "grep": "Grep",
    "glob": "Glob",
    "glob_file_search": "Glob",
    "grep_search": "Grep",
}
EVENTS = {"SessionStart", "PreToolUse", "PostToolUse"}


def _profile(data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    profile = data.get("tool_profile")
    if not isinstance(profile, dict) or not isinstance(profile.get("name"), str):
        return "", {}
    view = profile.get("input")
    return profile["name"], view if isinstance(view, dict) else {}


def _mcp_query(name: str, native: str) -> bool:
    if name not in copilot.QUERIES and not any(
        name.endswith(("-" + q, "_" + q)) for q in copilot.QUERIES
    ):
        return False
    # The mcp profile does not name the server, so a bare tool name earns credit only
    # when the native name does not point at a different server.
    lowered = native.lower().replace("_", "-")
    return "codebase-kg" in lowered or not lowered.startswith("mcp")


def normalize(data: dict[str, Any]) -> dict[str, Any]:
    payload = cursor.normalize(data)
    native = str(data.get("tool_name") or "")
    profile, view = _profile(data)
    tool_input = dict(payload.get("tool_input") or {})
    if profile == "shell":
        command = view.get("command")
        if isinstance(command, str):
            tool_input["command"] = command
        payload["tool_name"] = "Bash"
    elif profile == "mcp":
        name = str(view.get("name") or "")
        arguments = view.get("arguments")
        if isinstance(arguments, dict):
            tool_input = dict(arguments)
        if _mcp_query(name, native):
            payload["tool_name"] = "mcp__codebase-kg__kg_search"
        elif name:
            payload["tool_name"] = name
    elif profile in {"file.read", "file.modify", "web.fetch", "web.search"}:
        payload["tool_name"] = profile
    elif native.lower() in SEARCH_TOOLS:
        payload["tool_name"] = SEARCH_TOOLS[native.lower()]
    payload["tool_input"] = tool_input
    return payload


def _claude_result(text: str) -> tuple[str, str, str]:
    text = text.strip()
    if not text:
        return "", "", ""
    try:
        result = json.loads(text)
    except ValueError:
        return "", "", ""
    if not isinstance(result, dict):
        return "", "", ""
    specific = result.get("hookSpecificOutput")
    specific = specific if isinstance(specific, dict) else {}
    decision = specific.get("permissionDecision")
    reason = specific.get("permissionDecisionReason")
    context = specific.get("additionalContext") or result.get("systemMessage")
    return (
        decision if isinstance(decision, str) else "",
        reason if isinstance(reason, str) else "",
        context if isinstance(context, str) else "",
    )


def _print(out: dict[str, Any]) -> None:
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
    decision, reason, _context = _claude_result(captured.getvalue())
    # PreToolUse in 1.1 carries a decision only; advisory context has no field there.
    if decision in {"deny", "ask"}:
        _print(
            {"decision": "deny", "reason": reason or "codebase-kg denied this call."}
        )
    elif decision == "allow":
        _print({"decision": "allow"})


def run_post(data: dict[str, Any]) -> None:
    payload = normalize(data)
    if payload.get("tool_name") not in {"Bash", "PowerShell"}:
        return
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    cwd = payload.get("cwd")
    if not isinstance(command, str) or not isinstance(cwd, str):
        return
    if "git" not in command or "commit" not in command:
        return
    _decision, _reason, context = _claude_result(cursor._commit_output(command, cwd))
    if context:
        _print({"additional_context": context})


def run_session(data: dict[str, Any]) -> None:
    payload = cursor.normalize(data)
    messages = [
        cursor._script_message(HERE / "kg_server_start.py", payload),
        cursor._script_message(HERE / "kg_session_start.py", payload),
    ]
    text = "\n".join(m for m in messages if m)
    if text:
        _print({"additional_context": text})


def main() -> None:
    os.environ.pop("CLAUDE_PROJECT_DIR", None)
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return
        event = data.get("hook_event_name")
        if event not in EVENTS:
            return
        if event == "PreToolUse":
            run_pre(data)
        elif event == "PostToolUse":
            run_post(data)
        else:
            run_session(data)
    except Exception:  # noqa: BLE001 - a hook failure must not block the tool call
        return


if __name__ == "__main__":
    main()
