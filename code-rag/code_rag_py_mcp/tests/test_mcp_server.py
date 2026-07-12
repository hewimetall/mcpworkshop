from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from code_rag_py_mcp import mcp_server
from code_rag_py_mcp.config import McpSettings
from code_rag_py_mcp.search import HitContext, SearchWithContextResult
from code_rag_py_mcp.store import SearchHit


def _settings(**overrides) -> McpSettings:
    values = {
        "transport": "stdio",
        "host": "127.0.0.1",
        "port": 4444,
        "path": "/mcp",
        "db_url": "postgresql://u:p@localhost/db",
        "embed_model": "model",
        "default_namespace": "default-ns",
    }
    values.update(overrides)
    return McpSettings(**values)


def _hit(unit_id: str = "u1", path: str = "pkg/mod.py") -> SearchHit:
    return SearchHit(
        id=unit_id,
        qualified_name="pkg.fn",
        path=path,
        role="function",
        namespace="code",
        content="def fn(): pass",
        score=0.1,
        d_func=0.1,
        d_call=0.2,
        d_class=0.3,
        ts_score=0.0,
    )


@pytest.fixture(autouse=True)
def reset_server_state() -> None:
    mcp_server._store = None
    mcp_server._settings = None
    yield
    mcp_server._store = None
    mcp_server._settings = None


def test_configure_get_store_and_namespace(monkeypatch) -> None:
    fake_store_cls = MagicMock(return_value="store")
    monkeypatch.setattr(mcp_server, "Store", fake_store_cls)

    mcp_server.configure(_settings())

    assert mcp_server._get_store() == "store"
    assert mcp_server._resolve_namespace(None) == "default-ns"
    assert mcp_server._resolve_namespace("explicit") == "explicit"
    fake_store_cls.assert_called_once_with("postgresql://u:p@localhost/db", embed_model="model")


def test_get_store_requires_configure() -> None:
    with pytest.raises(RuntimeError, match="not configured"):
        mcp_server._get_store()


def test_search_tool_uses_lane_and_filters(monkeypatch) -> None:
    store = MagicMock()
    session = MagicMock()
    store.session.return_value.__enter__ = MagicMock(return_value=session)
    store.session.return_value.__exit__ = MagicMock(return_value=False)
    store.search_units.return_value = [_hit("test", "pkg/tests/test_mod.py"), _hit("code")]
    mcp_server._store = store
    mcp_server._settings = _settings()

    output = mcp_server.search("query", k=1, namespace=None, deprioritize_tests=True)

    assert "pkg.fn" in output
    store.search_units.assert_called_once()
    args, kwargs = store.search_units.call_args
    assert args == (session, "query")
    assert kwargs["k"] == 3
    assert kwargs["namespace"] == "default-ns"
    assert kwargs["lanes"] == mcp_server.LANE_PRESETS["func"]


def test_other_lane_tools_delegate_to_run_lane_search(monkeypatch) -> None:
    calls = []

    def fake_run(query, lane, k, namespace, deprioritize_tests, exclude_tests):
        calls.append((query, lane, k, namespace, deprioritize_tests, exclude_tests))
        return lane

    monkeypatch.setattr(mcp_server, "_run_lane_search", fake_run)

    assert mcp_server.call_search("q", k=2, namespace="ns") == "call"
    assert mcp_server.class_search("q", exclude_tests=True) == "class"
    assert calls[0][1] == "call"
    assert calls[1][1] == "class"


def test_search_with_context_filters_result(monkeypatch) -> None:
    test_hit = _hit("test", "pkg/tests/test_mod.py")
    code_hit = _hit("code", "pkg/mod.py")
    store = MagicMock()
    mcp_server._store = store
    mcp_server._settings = _settings(default_namespace=None)

    monkeypatch.setattr(
        mcp_server,
        "graph_search",
        MagicMock(
            return_value=SearchWithContextResult(
                query="query",
                hits=[
                    HitContext(hit=test_hit, callees=[], callers=[]),
                    HitContext(hit=code_hit, callees=[], callers=[]),
                ],
            )
        ),
    )

    output = mcp_server.search_with_context("query", k=1, exclude_tests=True)

    assert "pkg/mod.py" in output
    assert "pkg/tests" not in output


def test_run_server_dispatches_transport(monkeypatch) -> None:
    configure = MagicMock()
    run = MagicMock()
    monkeypatch.setattr(mcp_server, "configure", configure)
    monkeypatch.setattr(mcp_server.mcp, "run", run)

    mcp_server.run_server(_settings(transport="http", host="0.0.0.0", port=5555, path="/custom"))
    run.assert_called_with(transport="http", host="0.0.0.0", port=5555, path="/custom")

    mcp_server.run_server(_settings(transport="stdio"))
    run.assert_called_with(transport="stdio")
