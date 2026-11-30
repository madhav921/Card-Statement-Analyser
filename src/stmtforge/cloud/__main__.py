"""``stmtforge-cloud`` – run the hosted server or generate keys.

  stmtforge-cloud serve [--host 0.0.0.0] [--port 8000] [--workers 2]
  stmtforge-cloud genkey        # prints a value for STMTFORGE_SECRET_KEY / STMTFORGE_DATA_KEY
"""

from __future__ import annotations

import argparse
import base64
import logging
import os
import sys


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="stmtforge-cloud")
    sub = p.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default=os.getenv("HOST", "0.0.0.0"))
    sv.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    sv.add_argument("--workers", type=int, default=int(os.getenv("WEB_CONCURRENCY", "1")))
    sub.add_parser("genkey")
    args = p.parse_args(argv)

    if args.cmd == "genkey":
        print(base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("="))
        return

    logging.basicConfig(stream=sys.stdout, level=os.getenv("LOG_LEVEL", "INFO"),
                        format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}')
    # The package logger has its own (PII-redacting) console handler; don't
    # also propagate to root, and apply the same redaction to root handlers.
    from stmtforge.utils.logging_config import _RedactionFilter, setup_logging
    pkg = setup_logging()
    pkg.propagate = False
    pkg.setLevel(os.getenv("STMTFORGE_PARSER_LOG_LEVEL", "WARNING"))
    root_handlers = logging.getLogger().handlers
    for h in root_handlers:
        h.addFilter(_RedactionFilter())
    cloud = logging.getLogger("stmtforge.cloud")
    cloud.handlers, cloud.propagate = list(root_handlers), False
    cloud.setLevel(os.getenv("LOG_LEVEL", "INFO"))
    import uvicorn

    uvicorn.run("stmtforge.cloud.app:create_app", factory=True, host=args.host, port=args.port,
                workers=args.workers, proxy_headers=True, forwarded_allow_ips="*",
                access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
