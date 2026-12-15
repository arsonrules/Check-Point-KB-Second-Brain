#!/usr/bin/env python3
"""Incremental scan behaviour (no docker). Run: python3 -I tests/test_indexer.py"""
import os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "api"))
from app import indexer as ix

MD = "# {sk} — {t}\n\n|  |  |\n| --- | --- |\n| SK ID | {sk} |\n| Products | Security Gateway |\n| Versions | R82 |\n| Status | Approved |\n| Last Modified | 2026-12-01 |\n\n## Symptoms\n\n{body}\n"
d = tempfile.mkdtemp()
os.makedirs(f"{d}/Markdown"); os.makedirs(f"{d}/PDF")


def put(sk, t, body, age=60):
    p = f"{d}/Markdown/{sk} - {t}.md"
    open(p, "w").write(MD.format(sk=sk, t=t, body=body))
    os.utime(p, (time.time() - age,) * 2)
    return p


db = ix.connect(f"{d}/i.db"); ix.init(db)
a = put("sk1", "alpha firewall", "zebra crossing text"); put("sk2", "beta", "other words")
assert ix.scan(db, d)["added"] == 2
assert [r["sk_id"] for r in ix.search(db, "zebra")] == ["sk1"]
assert ix.scan(db, d)["added"] == 0                                    # unchanged -> nothing to do
os.remove(a); put("sk1", "alpha renamed", "giraffe now")               # retitle = new file name, same id
r = ix.scan(db, d)
assert r["updated"] == 1 and not ix.search(db, "zebra") and ix.search(db, "giraffe")[0]["title"] == "alpha renamed"
put("sk3", "fresh", "just written", age=1)                             # <10s old: archiver may still be writing
assert ix.scan(db, d)["unsettled"] == 1 and not ix.search(db, "just written")
os.utime(f"{d}/Markdown/sk3 - fresh.md", (time.time() - 60,) * 2)
assert ix.scan(db, d)["added"] == 1 and ix.search(db, "just written")
os.remove(f"{d}/Markdown/sk2 - beta.md")
assert ix.scan(db, d)["removed"] == 1 and not ix.search(db, "other")
open(f"{d}/PDF/sk3 - fresh.pdf", "wb").write(b"%PDF" + b"x" * 2000)    # pdf arriving later attaches to the doc
ix.scan(db, d)
assert db.execute("SELECT pdf_file FROM docs WHERE sk_id='sk3'").fetchone()[0] == "sk3 - fresh.pdf"
assert ix.search(db, "R82 Security Gateway", product="Security Gateway", version="R82") and not ix.search(db, "giraffe", product="Endpoint")
assert ix.fts_query('R81.20 "quoted" high-availability') == '"R81.20" OR "quoted" OR "high-availability"'
print("PASS indexer")
