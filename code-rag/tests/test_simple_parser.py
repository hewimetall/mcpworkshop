from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from code_rag.simple_parser.db_load import load_chunks, load_refs
from code_rag.simple_parser.embed_store import (
    EmbedStore,
    build_call_text,
    build_class_text,
    file_content_hash,
    final_embed_text,
    merge_refs_by_id,
    write_ingest_manifest,
)
from code_rag.simple_parser.embed_text import build_embed_text, build_search_text
from code_rag.simple_parser.index_policy import (
    classify_namespace,
    find_site_packages,
    module_name,
    resolve_package,
    should_index,
)
from code_rag.simple_parser.langs import _grammar
from code_rag.simple_parser.langs.base import FileContext
from code_rag.simple_parser.langs.html import HtmlVisitor
from code_rag.simple_parser.langs.javascript import JavaScriptVisitor
from code_rag.simple_parser.langs.registry import visitor_for
from code_rag.simple_parser.langs.rust import RustVisitor
from code_rag.simple_parser.langs.tsx import TsxVisitor
from code_rag.simple_parser.langs.typescript import TypeScriptVisitor
from code_rag.simple_parser.langs.python_ref import runtime_mro
from code_rag.simple_parser.models import (
    Chunk,
    CodeUnit,
    UnitRefs,
    chunk_as_dict,
    chunk_from_dict,
)
from code_rag.simple_parser.ruvector_store import RuVectorStore
from code_rag.simple_parser.scripts import gen_embeding, load_db
from code_rag.simple_parser.simple_doc import extract_doc
from code_rag.simple_parser.walker import ingest_file, ingest_repo, walk_file, walk_repo


def _unit(**overrides: object) -> CodeUnit:
    values = {
        "qualified_name": "pkg.mod.Service.run",
        "module": "pkg.mod",
        "language": "python",
        "role": "method",
        "symbol": "run",
        "class_chain": ["Service"],
        "path": "pkg/mod.py",
        "start_line": 3,
        "end_line": 5,
        "content": 'def run(self):\n    """Run service."""\n    helper()',
        "calls": ["helper", "print"],
        "embed_text": "base embed",
        "namespace": "code",
        "doc": "Run service.",
        "package": "pkg",
    }
    values.update(overrides)
    return CodeUnit(**values)  # type: ignore[arg-type]


def test_models_embed_text_and_chunk_roundtrip() -> None:
    unit = _unit()
    refs = UnitRefs(
        unit_id=unit.id,
        qualified_name=unit.qualified_name,
        path=unit.path,
        language=unit.language,
        refs={"mro": "Base -> Service", "mro_source": "skip me", "metaclass": "ABCMeta"},
    )

    assert unit.id == "pkg/mod.py::pkg.mod.Service.run"
    assert "Run service." in build_embed_text(unit)
    assert "class:Service" in build_search_text(unit)
    assert "mro_source" not in final_embed_text(unit, refs)
    assert "Base -> Service" in build_class_text(unit, refs)
    assert "helper, print" in build_call_text(unit)
    assert merge_refs_by_id([refs]) == {unit.id: refs}

    store = EmbedStore({unit.id: refs})
    texts = store.texts_for_row(unit)
    assert texts["embed_func_text"].startswith("base embed")
    assert texts["embed_call_text"].startswith("caller `run`")
    assert store.prepare_batch([unit])[0]["qualified_name"] == unit.qualified_name

    chunk = Chunk.from_unit(unit, search_text="qualified_name:pkg.mod.Service.run")
    row = chunk_as_dict(chunk)
    assert row["content_hash"] == chunk.content_hash
    assert chunk_from_dict(row).as_dict() == chunk.as_dict()


def test_manifest_hash_and_jsonl_loaders(tmp_path: Path) -> None:
    unit = _unit()
    chunk = Chunk.from_unit(unit, search_text="search")
    chunks_path = tmp_path / "chunks.jsonl"
    refs_path = tmp_path / "refs.jsonl"
    chunks_path.write_text(json.dumps(chunk_as_dict(chunk)) + "\n\n", encoding="utf-8")
    refs_path.write_text(
        json.dumps(
            {
                "unit_id": unit.id,
                "qualified_name": unit.qualified_name,
                "path": unit.path,
                "language": unit.language,
                "refs": {"mro": "object"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert load_chunks(chunks_path)[0].qualified_name == unit.qualified_name
    assert load_refs(refs_path)[unit.id].refs == {"mro": "object"}
    assert load_refs(tmp_path / "missing.jsonl") == {}
    assert file_content_hash(b"source") == file_content_hash(b"source")

    manifest = tmp_path / "manifest.json"
    write_ingest_manifest(manifest, job_id="job", file_hashes={"pkg/mod.py": "abc"})
    assert json.loads(manifest.read_text(encoding="utf-8")) == {
        "job_id": "job",
        "files": {"pkg/mod.py": "abc"},
    }


def test_index_policy_and_file_context_helpers(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    module_path = root / "mod.py"
    module_path.write_text("def fn():\n    return 1\n", encoding="utf-8")
    tests_path = root / "tests" / "test_mod.py"
    tests_path.parent.mkdir()
    tests_path.write_text("def test_fn():\n    pass\n", encoding="utf-8")
    site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    package_file = site / "demo_pkg" / "__init__.py"
    package_file.parent.mkdir(parents=True)
    package_file.write_text("", encoding="utf-8")

    assert find_site_packages(package_file.parent) == site
    assert resolve_package(root, module_path, None) == "pkg"
    assert resolve_package(root, package_file, site) == "demo_pkg"
    assert module_name("pkg", "mod.py") == "pkg.mod"
    assert module_name(None, "__init__.py") == "module"
    assert classify_namespace(Path("/repo/pkg/tests/test_mod.py"), "pkg", root=root, site_packages=None) == "tests"
    assert classify_namespace(Path("/repo/pkg/docs/guide.py"), None, root=root, site_packages=None) == "docs"
    pure_site = Path("/venv/lib/python3.12/site-packages")
    pure_package_file = pure_site / "demo_pkg" / "__init__.py"
    assert classify_namespace(pure_package_file, "demo_pkg", root=Path("/repo/pkg"), site_packages=pure_site) == "pip"
    assert classify_namespace(Path("/repo/pkg/mod.py"), None, root=Path("/repo/pkg"), site_packages=None) == "code"

    assert should_index(module_path, root=root, site_packages=None, only_packages={"pkg"})
    assert not should_index(root / "dist" / "generated.py", root=root, site_packages=None, only_packages=None)
    assert not should_index(package_file, root=root, site_packages=site, only_packages={"other"})
    assert not should_index(root / "README.md", root=root, site_packages=None, only_packages=None)
    assert not should_index(root / "mod.pyc", root=root, site_packages=None, only_packages=None)
    assert not should_index(root / "lib64" / "mod.py", root=root, site_packages=None, only_packages=None)
    assert not should_index(site / "pip" / "__init__.py", root=root, site_packages=site, only_packages=None)
    assert visitor_for(module_path) is not None
    assert visitor_for(root / "README.md") is None


def test_ingest_repo_parses_supported_languages(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "mod.py").write_text(
        'def decorator(fn):\n'
        '    return fn\n'
        '@decorator\n'
        'class Decorated:\n'
        '    pass\n'
        'class Meta(type):\n'
        '    pass\n'
        'class Base:\n'
        '    pass\n'
        'class Service(Base, metaclass=Meta):\n'
        '    @decorator\n'
        '    def run(self):\n'
        '        """Run service."""\n'
        '        print(helper())\n'
        "def helper():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "app.js").write_text(
        "class App { start() { console.log(render()); } }\nfunction boot() { console.log(render()); }\nconst render = () => boot();\n",
        encoding="utf-8",
    )
    (tmp_path / "app.ts").write_text(
        "function typed(value: string) { return value.trim(); }\n",
        encoding="utf-8",
    )
    (tmp_path / "view.tsx").write_text(
        "export function View() { return <button onClick={() => save()}>Save</button>; }\n",
        encoding="utf-8",
    )
    (tmp_path / "lib.rs").write_text(
        "struct Service;\nimpl Service {\n/// Start the app\nfn start(&self) { helper(); }\n}\nfn helper() {}\n",
        encoding="utf-8",
    )
    (tmp_path / "index.html").write_text(
        "<html><body><script>function inlineBoot(){ start(); }</script><style>.x{color:red}</style></body></html>",
        encoding="utf-8",
    )

    results = list(ingest_repo(tmp_path))
    units = [unit for result in results for unit in result.units]
    by_language = {unit.language for unit in units}

    assert {"python", "javascript", "typescript", "tsx", "rust", "html"} <= by_language
    assert any(unit.qualified_name.endswith("Service.run") and "print" in unit.calls for unit in units)
    assert any(unit.language == "rust" and unit.doc == "Start the app" for unit in units)
    assert any(unit.language == "html" and unit.role in {"script", "markup"} for unit in units)
    assert any(unit.symbol.startswith("script:inline:") for unit in units)
    assert any(ref.refs["metaclass"] == "Meta" for result in results for ref in result.refs)
    assert list(walk_repo(tmp_path))

    py_path = tmp_path / "pkg" / "mod.py"
    visitor = visitor_for(py_path)
    assert visitor is not None
    ctx = FileContext.build(py_path, tmp_path)
    assert ingest_file(py_path, visitor, ctx).units
    assert walk_file(py_path, visitor, ctx)


def test_ruvector_store_builds_upsert_and_edge_params(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_conn = MagicMock()
    fake_context = MagicMock()
    fake_context.__enter__.return_value = fake_conn
    fake_engine = MagicMock()
    fake_engine.begin.return_value = fake_context
    monkeypatch.setattr(
        "code_rag.simple_parser.ruvector_store.create_engine",
        MagicMock(return_value=fake_engine),
    )

    store = RuVectorStore("postgresql://u:p@localhost/db", embed_model="model")
    assert store.upsert_batch([], refs_by_id={}, job_id="job") == (0, 0)

    chunk = Chunk.from_unit(_unit(calls=["pkg.other", ""]), search_text="search")
    refs = UnitRefs(
        unit_id=chunk.id,
        qualified_name=chunk.qualified_name,
        path=chunk.path,
        language=chunk.language,
        refs={"mro": "Base, Service, object"},
    )

    assert store.upsert_batch([chunk], refs_by_id={chunk.id: refs}, job_id="job") == (1, 1)
    assert fake_conn.execute.call_count == 3
    upsert_params = fake_conn.execute.call_args_list[1].args[1]
    assert upsert_params["model"] == "model"
    assert upsert_params["content_hash"] == chunk.content_hash
    edge_params = fake_conn.execute.call_args_list[2].args[1]
    assert edge_params == {
        "caller_id": chunk.id,
        "callee_qname": "pkg.other",
        "callee_raw": "pkg.other",
    }


def test_cli_scripts_generate_and_load_jsonl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "mod.py").write_text("def fn():\n    return 1\n", encoding="utf-8")
    out_dir = tmp_path / "dist"
    monkeypatch.setattr(sys, "argv", ["gen-embedding", "--root", str(source), "-o", str(out_dir)])

    gen_embeding.main()

    assert (out_dir / "chunks.jsonl").is_file()
    assert (out_dir / "refs.jsonl").is_file()
    assert "chunks:" in capsys.readouterr().err

    fake_store = MagicMock()
    fake_store.upsert_batch.return_value = (1, 0)
    monkeypatch.setattr(load_db, "RuVectorStore", MagicMock(return_value=fake_store))
    monkeypatch.setattr(load_db.uuid, "uuid4", MagicMock(return_value=type("Uuid", (), {"hex": "abc123456789zzz"})()))
    monkeypatch.setattr(
        sys,
        "argv",
        ["load-db", "-i", str(out_dir), "--db-url", "postgresql://u:p@localhost/db"],
    )

    load_db.main()

    fake_store.upsert_batch.assert_called_once()
    assert "db: 1 units, 0 edges" in capsys.readouterr().err
    assert load_db.resolve_input(out_dir) == (out_dir / "chunks.jsonl", out_dir / "refs.jsonl")
    with pytest.raises(SystemExit, match="chunks.jsonl not found"):
        monkeypatch.setattr(
            sys,
            "argv",
            ["load-db", "-i", str(tmp_path / "missing"), "--db-url", "postgresql://u:p@localhost/db"],
        )
        load_db.main()


def test_documentation_and_runtime_refs() -> None:
    assert extract_doc("python", [], 0, "def bad(:\n    pass") == ""
    assert extract_doc("rust", ["/// line 1", "#[allow(dead_code)]", "fn f() {}"], 2, "") == "line 1"
    assert extract_doc("javascript", ["/**", " * block doc", " */", "function f() {}"], 3, "") == "block doc"
    assert extract_doc("typescript", ["// line doc", "function f() {}"], 1, "") == "line doc"
    assert extract_doc("html", [], 0, "") == ""

    assert runtime_mro("builtins", "str") == {
        "mro": "str, object",
        "metaclass": "type",
        "mro_source": "runtime",
    }
    assert runtime_mro("missing.module", "Nope") is None


def test_grammar_loader_and_parser_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _grammar.make_parser("python", module_name="tree_sitter_python") is not None
    with pytest.raises(ValueError, match="unknown language"):
        _grammar.make_parser("unknown")

    def fail_make_parser(_lang: str):
        raise RuntimeError("force fallback")

    import code_rag.simple_parser.langs.javascript as js_mod
    import code_rag.simple_parser.langs.rust as rust_mod
    import code_rag.simple_parser.langs.html as html_mod

    monkeypatch.setattr(js_mod, "make_parser", fail_make_parser)
    monkeypatch.setattr(rust_mod, "make_parser", fail_make_parser)
    monkeypatch.setattr(html_mod, "make_parser", fail_make_parser)
    monkeypatch.setattr(_grammar, "make_parser", fail_make_parser)

    assert JavaScriptVisitor()._make_parser() is not None
    assert RustVisitor()._make_parser() is not None
    assert HtmlVisitor()._make_parser() is not None
    assert TypeScriptVisitor()._make_parser() is not None
    assert TsxVisitor()._make_parser() is not None
