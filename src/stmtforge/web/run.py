"""``stmtforge``: open the page on this computer."""

from __future__ import annotations

import socket
import sys
import threading
import webbrowser


def _port(preferred: int) -> int:
    """The preferred port, or any free one if it is taken."""
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise SystemExit("No free port found.")


def run(port: int = 8765, open_browser: bool = True) -> None:
    import uvicorn

    from stmtforge.web.app import create_app

    port = _port(port)
    url = f"http://127.0.0.1:{port}"
    print(f"StmtForge is running at {url}\nOnly this computer can open it. Nothing is saved. "
          "Press Ctrl+C to stop.", file=sys.stderr)
    if open_browser:
        timer = threading.Timer(0.8, webbrowser.open, [url])
        timer.daemon = True
        timer.start()
    # Always loopback: there is no option to expose this to a network.
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning",
                access_log=False, server_header=False)
