"""Fail the release if the wheel holds anything a user does not need."""

import re
import sys
import zipfile

ALLOWED = re.compile(
    r"stmtforge/(__init__|cli)\.py"
    r"|stmtforge/(mcp|parsers|pdf_processing|suggestor|web)/\w+\.py"
    r"|stmtforge/data/cards/\w+\.yaml"
    r"|stmtforge/web/index\.html"
    r"|stmtforge/web/static/(app\.(css|js)|icon\.svg|bricolage(\.woff2|-OFL\.txt)|sample-\w{3}\.pdf)"
    r"|stmtforge-[\d.]+\.dist-info/(licenses/LICENSE|METADATA|WHEEL|RECORD|entry_points\.txt|top_level\.txt)")
PRIVATE = re.compile(
    rb"GOCSPX|AIza[\w-]{30}|gh[pousr]_\w{30}|BEGIN [A-Z ]*PRIVATE KEY|postgres(ql)?://|vercel_|supabase"
    rb"|[\w.+-]+@gmail\.com|(?<!\d)[1-9]\d{15}(?!\d)")

wheel = zipfile.ZipFile(sys.argv[1])
names = [n for n in wheel.namelist() if not n.endswith("/")]
extra = [n for n in names if not ALLOWED.fullmatch(n)]
private = [n for n in names if n.endswith((".py", ".js", ".html", ".yaml", "METADATA")) and PRIVATE.search(wheel.read(n))]
if extra or private:
    sys.exit(f"Not for release.\nUnexpected files: {extra}\nPrivate-looking content: {private}")
print(f"{len(names)} files, all expected")
