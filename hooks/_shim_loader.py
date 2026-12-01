"""Load plugin files by path, without importing the package. Python 3.9 stdlib only."""

from __future__ import annotations

import importlib.util
import types
from pathlib import Path
from typing import Any

SHIM = Path(__file__).resolve().parents[1] / "mcp" / "src" / "codebase_kg" / "shim.py"
CHECKER = Path(__file__).resolve().parents[1] / "git-hooks" / "kg_pre_push.py"


def load_shim() -> Any:
    spec = importlib.util.spec_from_file_location("codebase_kg_shim", SHIM)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_checker() -> types.ModuleType:
    """`git-hooks/kg_pre_push.py`, compiled in memory so no `__pycache__` lands in the plugin folder."""
    module = types.ModuleType("kg_pre_push")
    module.__file__ = str(CHECKER)
    exec(compile(CHECKER.read_text(encoding="utf-8"), str(CHECKER), "exec"), module.__dict__)  # noqa: S102
    return module
