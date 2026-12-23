"""Use an installed `stmtforge` the way a person would. Needs nothing but the install.

python tests/smoke.py /path/to/stmtforge
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import anyio
import stmtforge
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

EXE, PORT = sys.argv[1], 8931
SAMPLE = Path(stmtforge.__file__).parent / "web" / "static" / "sample-oct.pdf"


def post(path, body):
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", json.dumps(body).encode(),
                                     {"content-type": "application/json"})
    return json.load(urllib.request.urlopen(request, timeout=60))


def page(folder):
    server = subprocess.Popen([EXE, "--no-browser", "--port", str(PORT)], cwd=folder)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        parsed = post("/api/parse", {"pdf_base64": base64.b64encode(SAMPLE.read_bytes()).decode()})
        assert parsed["reconciliation"]["status"] == "matched"
        assert post("/api/analyse", {"transactions": parsed["transactions"]})["ranking"]["recommendations"]
    finally:
        server.terminate()
        server.wait(10)
    print("page ok")


async def mcp(folder):
    params = StdioServerParameters(command=EXE, args=["mcp"], cwd=folder)
    async with Client(stdio_client(params)) as client:
        for name, args in (("parse_statement", {"pdf_path": str(SAMPLE)}), ("list_cards", {}),
                           ("recommend_cards", {"monthly_category_spend": {"Shopping": 9000}})):
            assert not (await client.call_tool(name, args)).is_error, name
    print("mcp ok")


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    page(folder)
    anyio.run(mcp, folder)
    assert not os.listdir(folder), "left files behind"
print("nothing left behind")
