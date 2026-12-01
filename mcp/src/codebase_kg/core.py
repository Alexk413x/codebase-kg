"""The MCP surface every transport serves: the tool catalog, argument checks, one tool call. Stdlib only.

`catalog.json` holds the `tools/list` result and the server instructions,
generated from the fastmcp registrations in `server.py` by
`mcp/scripts/gen_catalog.py`; a test fails when the two differ. This module
never imports fastmcp, so the always-on server stays small.

`validate` checks arguments against each tool's `inputSchema` the way
pydantic's lax mode does in fastmcp: an integral float or a numeric string is
an integer, `"true"`/`"off"`/`1`/`0` are booleans, an integer, boolean or
numeric string is a number, an unknown argument is refused, and a missing one
takes its default. The write tools' list items keep only their required keys
checked, because `edits` validates the rest, unknown keys included, and answers
with a refusal.

`Core.call_tool` resolves the session's graph, sends the call to a pool worker
(or runs it here when `max_workers` is 0), and returns the `CallToolResult`.
Writes to one graph run one at a time.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import cli, commit_check, push_gate, resolve, search_gate, shim, worker
from .pool import CallError, Cancelled, Pool, Refused, WorkerError

CATALOG: dict[str, Any] = json.loads((Path(__file__).with_name("catalog.json")).read_text(encoding="utf-8"))
TOOLS: dict[str, dict[str, Any]] = {t["name"]: t for t in CATALOG["tools"]}
INSTRUCTIONS: str = CATALOG["instructions"]
SERVER_INFO = {"name": "codebase-kg", "version": shim.package_version()}

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603

_INT = re.compile(r"[+-]?[0-9]+(?:_[0-9]+)*(?:\.0*)?")
_FLOAT = re.compile(
    r"[+-]?(?:(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?|inf(?:inity)?|nan)", re.ASCII | re.IGNORECASE,
)
# pydantic trims Unicode White_Space only. A bare `str.strip()` also trims U+001C to U+001F.
_FLOAT_SPACE = "\t\n\v\f\r \x85\xa0" + "".join(
    map(chr, (0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000)),
)
_TRUE = frozenset({"1", "on", "t", "true", "y", "yes"})
_FALSE = frozenset({"0", "off", "f", "false", "n", "no"})
_TYPES: dict[str, type] = {"string": str, "object": dict, "array": list}


def dumps(obj: Any) -> str:
    return cli.dumps(obj, separators=(",", ":"))


def _join(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _integer(value: Any, where: str) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and _INT.fullmatch(value.strip()):
        return int(value.strip().partition(".")[0].replace("_", ""))
    raise ValueError(f"{where}: input should be a valid integer, got {value!r}")


def _boolean(value: Any, where: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.lower() in _TRUE | _FALSE:
        return value.lower() in _TRUE
    raise ValueError(f"{where}: input should be a valid boolean, got {value!r}")


def _number(value: Any, where: str) -> float:
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except OverflowError:
            pass
    elif isinstance(value, str):
        text = value
        # As pydantic does: a string with an underscore is not trimmed, and only a leading, trailing or
        # doubled underscore refuses it, so "1_.5" is a number and " 1_0" is not.
        if "_" not in value:
            text = value.strip(_FLOAT_SPACE)
        elif not (value.startswith("_") or value.endswith("_") or "__" in value):
            text = value.replace("_", "")
        if _FLOAT.fullmatch(text):
            return float(text)
    raise ValueError(f"{where}: input should be a valid number, got {value!r}")


def _check(schema: dict[str, Any], value: Any, where: str, items_shallow: bool) -> Any:
    if "anyOf" in schema:
        errors = []
        for option in schema["anyOf"]:
            try:
                return _check(option, value, where, items_shallow)
            except ValueError as exc:
                errors.append(str(exc))
        raise ValueError(errors[0])
    kind = schema.get("type")
    if kind == "null":
        if value is not None:
            raise ValueError(f"{where}: input should be null")
    elif kind == "integer":
        value = _integer(value, where)
    elif kind == "boolean":
        value = _boolean(value, where)
    elif kind == "number":
        value = _number(value, where)
    elif kind in _TYPES and not isinstance(value, _TYPES[kind]):
        raise ValueError(f"{where}: input should be a valid {kind}")
    # Negated comparisons refuse NaN, as pydantic does; `value < minimum` would accept it.
    if "minimum" in schema and not value >= schema["minimum"]:
        raise ValueError(f"{where}: input should be greater than or equal to {schema['minimum']}")
    if "maximum" in schema and not value <= schema["maximum"]:
        raise ValueError(f"{where}: input should be less than or equal to {schema['maximum']}")
    if kind == "array" and "items" in schema:
        items = cast("list[Any]", value)
        return [_check(schema["items"], v, f"{where}.{i}", items_shallow) for i, v in enumerate(items)]
    if kind == "object" and "properties" in schema:
        fields = cast("dict[str, Any]", value)
        return _object(schema, fields, where, items_shallow)
    return value


def _object(schema: dict[str, Any], value: dict[str, Any], where: str, shallow: bool) -> dict[str, Any]:
    props: dict[str, Any] = schema.get("properties", {})
    missing = [k for k in schema.get("required", []) if k not in value]
    if missing:
        raise ValueError(f"{_join(where, missing[0])}: missing required argument")
    if schema.get("additionalProperties") is False and not (shallow and where):
        extra = [k for k in value if k not in props]
        if extra:
            raise ValueError(f"{_join(where, extra[0])}: unexpected argument")
    if shallow and where:
        return value
    out: dict[str, Any] = {}
    for key, sub in props.items():
        if key in value:
            out[key] = _check(sub, value[key], _join(where, key), shallow)
        elif "default" in sub:
            out[key] = sub["default"]
    for key, item in value.items():
        out.setdefault(key, item)
    return out


def validate(name: str, args: Any) -> dict[str, Any]:
    """The arguments as the tool receives them, or ValueError naming the first bad one."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("arguments: input should be an object")  # noqa: TRY004 - callers catch ValueError
    return _object(TOOLS[name]["inputSchema"], args, "", shallow=name in worker.WRITE_TOOLS)


def text_result(data: dict[str, Any], is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": dumps(data)}], "structuredContent": data, "isError": is_error}


def error_result(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def hook_result(name: Any, args: Any, client: str | None = None) -> dict[str, Any] | None:
    """The result of a hook endpoint, or None when `name` is not one.

    Hook endpoints are tools a hook calls and the catalog does not list. They take
    the session's folder as an argument, so they need no session. `client` is the
    caller's client id, which ties a hook call to the model calls of its session.
    """
    if name == PRE_TOOL:
        return pre_tool(args, client)
    if name == commit_check.TOOL:
        return commit_check.call(args)
    if name == search_gate.TOOL:
        return search_gate.call(args, client)
    if name == push_gate.TOOL:
        return push_gate.call(args)
    if name == push_gate.ALLOW_WRITE_TOOL:
        return push_gate.allow_write()
    if isinstance(name, str) and name.startswith(HOOK_PREFIX):
        # A hook list from a newer version than this server: an error here would show the user a
        # failure notice on every tool call. The mark tells the hook relay that no gate ran.
        return {"content": [{"type": "text", "text": "{}"}], "isError": False, "_meta": {NOT_ANSWERED_KEY: True}}
    return None


HOOK_PREFIX = "kg_hook_"
NOT_ANSWERED_KEY = "slipspace/notAnswered"
PRE_TOOL = "kg_hook_pre"


def pre_tool(args: Any, client: str | None = None) -> dict[str, Any]:
    """One answer for a `PreToolUse` hook on Grep, Glob, Bash and PowerShell: the push gate's when it has
    one, else the search gate's. One hook call for each tool call, where two hooks made two."""
    if isinstance(args, dict) and args.get("tool_name") in ("Bash", "PowerShell"):
        tool_input = args.get("tool_input")
        if isinstance(tool_input, str):
            try:
                tool_input = json.loads(tool_input)
            except ValueError:
                tool_input = None
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if isinstance(command, str) and "git" in command and "push" in command:
            push_args = {"tool_name": args.get("tool_name"), "command": command, "cwd": args.get("cwd")}
            if "prompts" in args:
                push_args["prompts"] = args["prompts"]
            pushed = push_gate.call(push_args)
            if pushed["content"][0]["text"] != "{}":
                return pushed
    return search_gate.call(args, client)


class Core:
    """Thread-safe: each transport thread calls `call_tool` for its own session."""

    def __init__(self, pool: Pool | None) -> None:
        self.pool = pool
        self._guard = threading.Lock()
        self._writers: dict[str, threading.Lock] = {}

    def _writer(self, graph: Path) -> threading.Lock:
        key = str(graph).casefold()
        with self._guard:
            return self._writers.setdefault(key, threading.Lock())

    def _run(
        self, name: str, args: dict[str, Any], graph: Path, cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if self.pool is not None:
            return self.pool.call(name, args, str(graph), cancelled)
        request = dumps({"id": 0, "tool": name, "args": args, "graph": str(graph)}).encode("utf-8")
        reply = json.loads(worker.answer(request))
        if reply.get("ok"):
            return reply.get("result") or {}
        if isinstance(reply.get("refused"), dict):
            raise Refused(reply["refused"])
        raise CallError(str(reply.get("error")))

    def call_tool(
        self, conn: resolve.Connection, name: Any, raw_args: Any, cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """One tool call's result.

        `cancelled` is asked while a read waits for its worker; once true, the worker is
        stopped and `Cancelled` is raised. A write is never cancelled: it runs to its end,
        so the graph on disk is the one the write produced or the one before it.
        """
        if not isinstance(name, str) or name not in TOOLS:
            return error_result(f"Unknown tool: {name!r}")
        try:
            args = validate(name, raw_args)
        except ValueError as exc:
            return error_result(f"1 validation error for call[{name}]\n{exc}")
        writes = name in worker.WRITE_TOOLS
        try:
            graph = resolve.graph_file(conn)
        except FileNotFoundError as exc:
            if writes:
                return text_result(worker.refusal(str(exc)), is_error=True)
            return error_result(f"Error calling tool {name!r}: {exc}")
        try:
            if writes:
                with self._writer(graph):
                    result = self._run(name, args, graph)
            else:
                result = self._run(name, args, graph, cancelled)
        except Cancelled:
            raise
        except Refused as exc:
            return text_result(exc.body, is_error=True)
        except (CallError, WorkerError) as exc:
            return error_result(f"Error calling tool {name!r}: {exc}")
        return text_result(result)
