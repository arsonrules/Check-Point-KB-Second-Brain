#!/usr/bin/env python3
"""Stand-in for cpsk_archive.py. Outcome per id comes from $FAKE_PLAN (json file: id -> outcome).
outcomes: ok | ok_retitled | not_found | login | e403 | e500 | pdf_failed | md_failed | skip (no row)
An id mapped to a list is consumed one entry per call (to simulate fail-then-recover)."""
import argparse
import json
import os

ap = argparse.ArgumentParser()
ap.add_argument("--out")
ap.add_argument("--ids-from")
ap.parse_known_args()
a, _ = ap.parse_known_args()
plan_path = os.environ["FAKE_PLAN"]
plan = json.load(open(plan_path))
ids = [l.strip() for l in open(a.ids_from) if l.strip()]
META = "# {sk} — {t}\n\n|  |  |\n| --- | --- |\n| SK ID | {sk} |\n| Last Modified | {d} |\n\n## Symptoms\n\n" + "body text " * 30 + "\n"


def write(sk, title, row):
    md, pdf = f"{sk} - {title}.md", f"{sk} - {title}.pdf"
    open(os.path.join(a.out, "Markdown", md), "w").write(META.format(sk=sk, t=title, d="2026-12-15"))
    open(os.path.join(a.out, "PDF", pdf), "wb").write(b"%PDF" + b"x" * 2000)
    row.update(result="ok", title=title, md=md, pdf=pdf)


with open(os.path.join(a.out, ".run", "results.jsonl"), "a") as fh:
    for sk in ids:
        o = plan.get(sk, "ok")
        if isinstance(o, list):
            o = o.pop(0) if len(o) > 1 else o[0]
        row = {"id": sk, "url": "", "title": "", "products": "", "versions": "", "result": "", "md": "", "pdf": "", "note": ""}
        if o == "skip":
            continue
        if o == "ok":
            write(sk, "title " + sk, row)
        elif o == "ok_recased":
            write(sk, "Title " + sk, row)                       # differs from "title <sk>" only by case
        elif o == "ok_retitled":
            write(sk, "NEW title " + sk, row)
        elif o == "not_found":
            row["result"] = "not_found"
        elif o == "login":
            row.update(result="login_required", note="anonymous")
        elif o == "e403":
            row.update(result="error", note="http 403")
        elif o == "e500":
            row.update(result="error", note="http 502")
        elif o == "pdf_failed":
            row.update(result="pdf_failed", note="chrome produced no pdf")
        elif o == "md_failed":
            row.update(result="error", note="md: markdown too short")
        fh.write(json.dumps(row) + "\n")
json.dump(plan, open(plan_path, "w"))
