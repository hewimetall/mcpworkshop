from __future__ import annotations

from unittest.mock import MagicMock

from code_rag_py_mcp.models import CodeEdge, CodeUnit
from code_rag_py_mcp.store import Store


def test_models_table_metadata_and_relationships() -> None:
    unit = CodeUnit(id="u1", qualified_name="pkg.fn", content="def fn(): pass")
    edge = CodeEdge(caller_id="u1", callee_qname="pkg.other", callee_raw="other")
    unit.outgoing_edges.append(edge)

    assert CodeUnit.__tablename__ == "code_units"
    assert CodeEdge.__tablename__ == "code_edges"
    assert unit.outgoing_edges[0].callee_raw == "other"
    assert edge.caller is unit


def test_store_executes_search_and_expansion_branches(monkeypatch) -> None:
    fake_engine = MagicMock()
    fake_session = MagicMock()
    fake_factory = MagicMock(return_value=fake_session)

    def fake_execute(sql, params):
        fake_result = MagicMock()
        if "query" in params:
            fake_result.mappings.return_value.all.return_value = [
                {
                    "id": "u1",
                    "qualified_name": "pkg.fn",
                    "path": "pkg/mod.py",
                    "role": "function",
                    "namespace": None,
                    "content": "def fn(): pass",
                    "score": "0.25",
                    "d_func": "0.1",
                    "d_call": "0.2",
                    "d_class": "0.3",
                    "ts_score": None,
                }
            ]
        else:
            fake_result.mappings.return_value.all.return_value = [
                {
                    "caller_id": "u1",
                    "callee_qname": "pkg.other",
                    "callee_raw": "other",
                    "id": "u2",
                    "qualified_name": "pkg.other",
                    "path": "pkg/other.py",
                }
            ]
        return fake_result

    fake_session.execute.side_effect = fake_execute
    monkeypatch.setattr("code_rag_py_mcp.store.create_engine", MagicMock(return_value=fake_engine))
    monkeypatch.setattr("code_rag_py_mcp.store.sessionmaker", MagicMock(return_value=fake_factory))

    store = Store("postgresql://u:p@localhost/db", embed_model="model")

    assert store.engine is fake_engine
    with store.session() as session:
        assert session is fake_session
    fake_session.close.assert_called_once()

    store.load_model(fake_session)
    hits = store.search_units(fake_session, "query", k=2, namespace="ns", lanes={"w_func": 1.0})
    assert hits[0].namespace == ""
    assert hits[0].score == 0.25

    assert store.expand_callees_batch(fake_session, []) == []
    assert store.expand_callers_batch(fake_session, []) == []
    assert store.expand_callees_batch(fake_session, ["u1"])[0]["callee_qname"] == "pkg.other"
    assert store.expand_callees_batch(fake_session, ["u1", "u2"])[0]["caller_id"] == "u1"
    assert store.expand_callers_batch(fake_session, ["pkg.fn"])[0]["qualified_name"] == "pkg.other"
    assert store.expand_callers_batch(fake_session, ["pkg.fn", "pkg.other"])[0]["callee_qname"] == "pkg.other"
