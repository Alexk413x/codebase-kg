from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

# Make src/ importable even when pytest's pythonpath config isn't applied.
SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from codebase_kg import migrate
from codebase_kg.models import Anchor, Meta, Node
from codebase_kg.store import CodeGraph
from codebase_kg.writer import build

FIX = Path(__file__).resolve().parent / "fixtures"

# fastmcp, the dev dependency behind these modules, needs Python 3.11+ (pyproject.toml), so on a
# 3.9 interpreter they are not collected. Nothing else in the suite imports it, except
# pydantic (fastmcp's dependency) in test_core_validate.py.
collect_ignore = [] if importlib.util.find_spec("fastmcp") else [
    "test_catalog.py", "test_http_battery.py", "test_http_server.py",
    "test_pool.py", "test_server.py", "test_shared_server.py", "test_sessions.py",
    "test_core_validate.py", "test_server_requirements.py",
]

# Every server a test starts inherits this, so none takes the real HTTP port 47821.
os.environ["CODEBASE_KG_PORT"] = "0"
os.environ.pop("CLAUDE_PLUGIN_OPTION_SERVER_PORT", None)
# Every server a test starts runs on the interpreter under test, not the one uv would pick.
os.environ["CODEBASE_KG_UV_PYTHON"] = "0"
# A hook a test starts would otherwise record the WSL hint in the developer's real cache folder.
os.environ["CODEBASE_KG_PLATFORM_HINT"] = "off"
for _name in ("CODEBASE_KG_MAX_WORKERS", "CLAUDE_PLUGIN_OPTION_MAX_WORKERS", "CODEBASE_KG_CALL_TIMEOUT"):
    os.environ.pop(_name, None)

if sys.platform == "win32":
    # Servers and helpers the tests start would otherwise each open a console window.
    _popen_init = subprocess.Popen.__init__

    def _popen_without_window(self: subprocess.Popen[bytes], *args: object, **kwargs: object) -> None:
        kwargs["creationflags"] = int(kwargs.get("creationflags") or 0) | subprocess.CREATE_NO_WINDOW  # type: ignore[call-overload]
        _popen_init(self, *args, **kwargs)  # type: ignore[arg-type]

    subprocess.Popen.__init__ = _popen_without_window  # type: ignore[method-assign]


@pytest.fixture(scope="session")
def built_fixtures(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The whole fixtures tree copied to tmp, with each graph migrated in place.

    Copied rather than migrated where it sits because the source files, the
    graph, and the peer graph must keep their relative positions — anchor
    resolution and `counterpart` links are both path-relative — and because
    tests must never write into the repo.
    """
    root = tmp_path_factory.mktemp("fixtures")
    dest = root / "fixtures"
    shutil.copytree(FIX, dest)
    for md in sorted(dest.rglob("KNOWLEDGE_GRAPH.md")):
        migrate.convert(md, md.parent / "code_graph.db")
    return dest


@pytest.fixture
def android_graph(built_fixtures: Path) -> Iterator[CodeGraph]:
    g = CodeGraph(built_fixtures / "android" / "code_graph.db")
    yield g
    g.close()


@pytest.fixture
def ios_graph(built_fixtures: Path) -> Iterator[CodeGraph]:
    g = CodeGraph(built_fixtures / "ios" / "code_graph.db")
    yield g
    g.close()


@pytest.fixture
def wide_graph(built_fixtures: Path) -> Iterator[CodeGraph]:
    g = CodeGraph(built_fixtures / "wide" / "code_graph.db")
    yield g
    g.close()


@pytest.fixture
def sample_meta() -> Meta:
    return Meta(codebase="test", root="src", generated="2026-07-30", language="kotlin")


@pytest.fixture
def sample_nodes() -> list[Node]:
    return [
        Node(
            id="feed_ranker",
            kind="Domain (pure)",
            description="Ranks the feed by freshness and per-source weight.",
            anchors=[Anchor("domain/FeedRanker.kt", "FeedRanker")],
            edges=["saved_article"],
            section="DOMAIN",
        ),
        Node(
            id="saved_article",
            kind="Room @Entity",
            description="Persisted bookmark in the saved_articles table.",
            anchors=[Anchor("room/SavedArticleEntity.kt", "SavedArticleEntity")],
            edges=[],
            section="DOMAIN",
        ),
    ]


@pytest.fixture
def sample_db(tmp_path: Path, sample_meta: Meta, sample_nodes: list[Node]) -> Path:
    db = tmp_path / "code_graph.db"
    build(db, sample_meta, sample_nodes)
    return db


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "script_only: the test covers a hook script's own process, not the server")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Drop the server variant of a `script_only` test, so it is not collected instead of skipped."""
    dropped = [
        item for item in items
        if item.get_closest_marker("script_only")
        and getattr(getattr(item, "callspec", None), "params", {}).get("backend") == "server"
    ]
    if dropped:
        items[:] = [item for item in items if item not in dropped]
        config.hook.pytest_deselected(items=dropped)
