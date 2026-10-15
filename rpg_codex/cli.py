from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rpg-codex")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="servir l'API REST et le MCP HTTP")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    sub.add_parser("mcp", help="servir les outils MCP en stdio")
    sub.add_parser("migrate", help="appliquer explicitement les migrations codex")
    sub.add_parser("db-status", help="afficher la version de schéma codex")
    reindex = sub.add_parser("reindex", help="planifier la reconstruction des index")
    reindex.add_argument("--universe", default=None)
    worker = sub.add_parser("index-worker", help="traiter explicitement les jobs d'index")
    worker.add_argument("--limit", type=int, default=100)
    worker.add_argument("--retry-errors", action="store_true")
    args = parser.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn
        from rpg_codex.api.app import create_app
        from rpg_codex.core.observability import LOG_CONFIG
        uvicorn.run(create_app(), host=args.host, port=args.port, log_config=LOG_CONFIG, access_log=False)
    elif args.cmd == "mcp":
        from rpg_codex.mcp.server import create_mcp
        from rpg_codex.core.observability import configure_logging
        configure_logging()
        server = create_mcp()
        try:
            server.run("stdio")
        finally:
            if server.domain_runtime is not None:
                server.domain_runtime.close()
    elif args.cmd in {"migrate", "db-status", "reindex", "index-worker"}:
        from rpg_codex.config import Settings
        from rpg_codex.domain.database import make_engine, migrate, current_version
        engine = None
        try:
            settings = Settings.from_env()
            engine = make_engine(settings)
            if args.cmd in {"reindex", "index-worker"}:
                from rpg_codex.domain.repository import Repository
                from rpg_codex.domain.search import IndexWorker
                from rpg_codex.core.embeddings import from_settings
                indexing = IndexWorker(Repository(engine), from_settings(settings))
                result = indexing.reindex(args.universe) if args.cmd == "reindex" else indexing.run(limit=args.limit, retry_errors=args.retry_errors)
                print(result)
            else:
                version = migrate(engine) if args.cmd == "migrate" else current_version(engine)
                print(f"codex schema version: {version}")
        except Exception:
            # Connection strings and provider exception text can contain credentials.
            parser.exit(1, "Codex database operation failed; check configuration and availability.\n")
        finally:
            if engine is not None:
                engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
