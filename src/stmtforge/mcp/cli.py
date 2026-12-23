"""Command-line entry for the MCP server (``stmtforge mcp`` / ``stmtforge-mcp``)."""

from __future__ import annotations

import logging
import sys


def run() -> None:
    # stdout carries the MCP protocol; keep every log on stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    from stmtforge.mcp.server import build_server

    build_server().run("stdio")


main = run


if __name__ == "__main__":
    run()
