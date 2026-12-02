"""Vercel entrypoint: exposes the StmtForge Cloud ASGI app as ``app``."""

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # the build step copies the stmtforge package here
os.environ.setdefault("STMTFORGE_CARDS_DIR", str(HERE / "cards"))
# Vercel Functions accept request bodies up to 4.5 MB; base64 adds a third.
os.environ.setdefault("STMTFORGE_MAX_PDF_BYTES", str(3 * 1024 * 1024))

from stmtforge.cloud.app import create_app  # noqa: E402

app = create_app()
