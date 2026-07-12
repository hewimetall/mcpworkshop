from __future__ import annotations

import sys

from code_rag_py_mcp import main as cli


def test_build_parser_accepts_http_options() -> None:
    args = cli.build_parser().parse_args(
        [
            "--db-url",
            "postgresql://u:p@localhost/db",
            "--transport",
            "http",
            "--host",
            "0.0.0.0",
            "--port",
            "5555",
            "--path",
            "/custom",
        ]
    )

    assert args.db_url == "postgresql://u:p@localhost/db"
    assert args.transport == "http"
    assert args.host == "0.0.0.0"
    assert args.port == 5555
    assert args.path == "/custom"


def test_main_builds_settings_and_runs_server(monkeypatch) -> None:
    seen = {}

    def fake_run_server(settings):
        seen["settings"] = settings

    monkeypatch.setattr(cli, "run_server", fake_run_server)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "code-rag-py-mcp",
            "--db-url",
            "postgresql://u:p@localhost/db",
            "--transport",
            "http",
        ],
    )

    cli.main()

    assert seen["settings"].db_url == "postgresql://u:p@localhost/db"
    assert seen["settings"].transport == "http"
