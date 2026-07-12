from __future__ import annotations

import json
from pathlib import Path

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
from code_rag.simple_parser.langs.registry import visitor_for
from code_rag.simple_parser.models import (
    Chunk,
    CodeUnit,
    UnitRefs,
    chunk_as_dict,
    chunk_from_dict,
)
from code_rag.simple_parser.walker import ingest_repo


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
    assert classify_namespace(tests_path, "pkg", root=root, site_packages=None) == "tests"
    assert classify_namespace(root / "docs" / "guide.py", None, root=root, site_packages=None) == "docs"
    assert classify_namespace(package_file, "demo_pkg", root=root, site_packages=site) == "pip"

    assert should_index(module_path, root=root, site_packages=None, only_packages={"pkg"})
    assert not should_index(root / "dist" / "generated.py", root=root, site_packages=None, only_packages=None)
    assert not should_index(package_file, root=root, site_packages=site, only_packages={"other"})
    assert visitor_for(module_path) is not None
    assert visitor_for(root / "README.md") is None


def test_ingest_repo_parses_supported_languages(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "mod.py").write_text(
        'class Service:\n'
        '    def run(self):\n'
        '        """Run service."""\n'
        '        print(helper())\n'
        "def helper():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "app.js").write_text(
        "function boot() { console.log(render()); }\nconst render = () => boot();\n",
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
        "/// Start the app\nfn start() { helper(); }\nfn helper() {}\n",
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
    assert any(unit.path.startswith("index.html:inline:") for unit in units)
