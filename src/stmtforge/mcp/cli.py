"""Command-line entry for the MCP server (``stmtforge mcp`` / ``stmtforge-mcp``)."""

from __future__ import annotations

import argparse
import logging
import os
import sys


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--transport", choices=["stdio", "http"], default="stdio",
        help="stdio for desktop MCP clients (default); http to serve /mcp on a port",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8765")))


def run(args: argparse.Namespace) -> None:
    # stdout carries the MCP protocol on stdio; keep every log on stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    from stmtforge.mcp.server import build_server

    if args.transport == "stdio":
        build_server("local").run("stdio")
        return

    import uvicorn

    server = build_server("local")
    app = server.streamable_http_app(host=args.host)
    print(f"StmtForge MCP (local) on http://{args.host}:{args.port}/mcp", file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="stmtforge-mcp",
                                     description="StmtForge MCP server (free, local)")
    add_arguments(parser)
    run(parser.parse_args(argv))


if __name__ == "__main__":
    main()
