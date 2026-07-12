from __future__ import annotations

from unittest.mock import MagicMock

from code_rag_py_mcp.format import format_context_result
from code_rag_py_mcp.search import SearchWithContextResult, search_with_context
from code_rag_py_mcp.store import SearchHit


def _hit(unit_id: str, qname: str) -> SearchHit:
    return SearchHit(
        id=unit_id,
        qualified_name=qname,
        path=f"{qname.replace('.', '/')}.py",
        role="function",
        namespace="code",
        content="def fn():\n    return helper()",
        score=0.1,
        d_func=0.1,
        d_call=0.2,
        d_class=0.3,
        ts_score=0.0,
    )


def _store() -> MagicMock:
    mock = MagicMock()
    session = MagicMock()
    mock.session.return_value.__enter__ = MagicMock(return_value=session)
    mock.session.return_value.__exit__ = MagicMock(return_value=False)
    return mock


def test_single_hit_depth_one_infers_missing_group_keys() -> None:
    store = _store()
    store.search_units.return_value = [_hit("u1", "pkg.fn")]
    store.expand_callees_batch.return_value = [
        {
            "callee_qname": "pkg.helper",
            "callee_raw": "helper",
            "id": "u2",
            "qualified_name": "pkg.helper",
            "path": "pkg/helper.py",
        }
    ]
    store.expand_callers_batch.return_value = [
        {"caller_id": "u3", "qualified_name": "pkg.main", "path": "pkg/main.py"}
    ]

    result = search_with_context(store, "fn", expand_depth=1)

    assert result.hits[0].callees[0].qualified_name == "pkg.helper"
    assert result.hits[0].callers[0].qualified_name == "pkg.main"
    assert result.to_dict()["hits"][0]["hit"]["qualified_name"] == "pkg.fn"


def test_depth_two_walks_callees_and_callers_without_duplicates() -> None:
    store = _store()
    store.search_units.return_value = [_hit("u1", "pkg.fn")]

    def callees(_session, caller_ids):
        if caller_ids == ["u1"]:
            return [
                {
                    "caller_id": "u1",
                    "callee_qname": "pkg.helper",
                    "callee_raw": "helper",
                    "id": "u2",
                    "qualified_name": "pkg.helper",
                    "path": "pkg/helper.py",
                }
            ]
        return [
            {
                "caller_id": "u2",
                "callee_qname": "pkg.leaf",
                "callee_raw": "leaf",
                "id": None,
                "qualified_name": None,
                "path": None,
            },
            {
                "caller_id": "u2",
                "callee_qname": "pkg.helper",
                "callee_raw": "helper",
                "id": "u2",
                "qualified_name": "pkg.helper",
                "path": "pkg/helper.py",
            },
        ]

    def callers(_session, qnames):
        if qnames == ["pkg.fn"]:
            return [{"caller_id": "u3", "qualified_name": "pkg.main", "path": "pkg/main.py"}]
        return [{"caller_id": "u4", "qualified_name": "pkg.app", "path": "pkg/app.py"}]

    store.expand_callees_batch.side_effect = callees
    store.expand_callers_batch.side_effect = callers

    result = search_with_context(store, "fn", expand_depth=2)

    assert [node.qualified_name for node in result.hits[0].callees] == [
        "pkg.helper",
        "pkg.leaf",
    ]
    assert [node.qualified_name for node in result.hits[0].callers] == [
        "pkg.main",
        "pkg.app",
    ]


def test_format_context_result_with_neighbors() -> None:
    store = _store()
    store.search_units.return_value = [_hit("u1", "pkg.fn")]
    store.expand_callees_batch.return_value = []
    store.expand_callers_batch.return_value = []
    result = search_with_context(store, "fn", expand_depth=1)

    rendered = format_context_result(result)

    assert "pkg.fn" in rendered
    assert format_context_result(SearchWithContextResult(query="none", hits=[])) == "no results"
