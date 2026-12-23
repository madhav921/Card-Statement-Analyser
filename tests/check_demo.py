"""Send the sample statements to the public demo and check what comes back."""

import base64
import json
import sys
import urllib.request
from pathlib import Path

SITE = sys.argv[1]
STATIC = Path(__file__).resolve().parents[1] / "src/stmtforge/web/static"


def post(path: str, body: dict) -> dict:
    request = urllib.request.Request(SITE + path, json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as reply:
        assert "set-cookie" not in reply.headers, "the demo must not set cookies"
        return json.load(reply)


transactions = []
for month in ("sep", "oct", "nov"):
    pdf = base64.b64encode((STATIC / f"sample-{month}.pdf").read_bytes()).decode()
    result = post("/api/parse", {"pdf_base64": pdf})
    assert result["reconciliation"]["status"] == "matched", result["reconciliation"]
    transactions += result["transactions"]
report = post("/api/analyse", {"transactions": transactions})
assert len(transactions) == 45 and report["ranking"]["recommendations"]
print(f"The demo read {len(transactions)} transactions, and every total matched.")
