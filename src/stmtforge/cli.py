"""The ``stmtforge`` command.

stmtforge        open the page in your browser and drop in a statement
stmtforge mcp    run the MCP server for Claude, Cursor and other AI apps
"""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> None:
    from importlib.metadata import version

    parser = argparse.ArgumentParser(
        prog="stmtforge",
        description="Read Indian credit card statements on your own computer. "
                    "Run `stmtforge` on its own to open the page.")
    parser.add_argument("command", nargs="?", choices=["mcp"],
                        help="mcp: run the server for Claude, Cursor and other AI apps")
    parser.add_argument("--port", type=int, default=8765, help="port for the page (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser")
    parser.add_argument("--version", action="version", version=version("stmtforge"))
    args = parser.parse_args(argv)

    if args.command == "mcp":
        from stmtforge.mcp.cli import run
        run()
    else:
        from stmtforge.web.run import run
        run(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
