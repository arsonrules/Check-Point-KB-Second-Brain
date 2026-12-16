#!/usr/bin/env python3
"""Rebuild _index.csv + TODO.md from .run/results.jsonl (last row wins per SK)."""
import csv
import json
import os
import time

OUT = os.environ["SK_DATA_DIR"]
STATE = os.path.join(OUT, ".run", "results.jsonl")

rows = {}
for line in open(STATE, encoding="utf-8"):
    line = line.strip()
    if not line:
        continue
    try:
        r = json.loads(line)
    except Exception:
        continue
    rows[r["id"]] = r

ok = [r for r in rows.values() if r.get("result") == "ok"]
bad = [r for r in rows.values() if r.get("result") != "ok"]

with open(os.path.join(OUT, "_index.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh)
    w.writerow(["sk", "result", "title", "products", "versions", "md", "pdf", "url", "note"])
    for sk in sorted(rows, key=lambda s: int("".join(ch for ch in s if ch.isdigit()) or 0)):
        r = rows[sk]
        w.writerow([sk, r.get("result", ""), r.get("title", ""), r.get("products", ""),
                    r.get("versions", ""), r.get("md", ""), r.get("pdf", ""),
                    r.get("url", ""), r.get("note", "")])

md_files = [f for f in os.listdir(os.path.join(OUT, "Markdown")) if f.endswith(".md")]
pdf_files = [f for f in os.listdir(os.path.join(OUT, "PDF")) if f.endswith(".pdf")]

L = ["# Check Point SK download status", "",
     f"Updated: {time.strftime('%Y-%m-%d %H:%M %Z')}", "",
     f"- Total SKs: **{len(rows)}**",
     f"- Succeeded (md + pdf): **{len(ok)}**",
     f"- Markdown files: {len(md_files)}, PDF files: {len(pdf_files)}",
     f"- Incomplete: **{len(bad)}**", ""]

if bad:
    L += ["## Needs manual attention (cannot download / login required / not found)", "",
          "| SK ID | Status | Note | Link |", "|---|---|---|---|"]
    for r in sorted(bad, key=lambda x: int("".join(c for c in x["id"] if c.isdigit()) or 0)):
        L.append(f"| {r['id']} | {r.get('result','')} | {r.get('note','') or '-'} | "
                 f"https://support.checkpoint.com/results/sk/{r['id']} |")
else:
    L += ["## Needs manual attention", "",
          "None. Every SK has both Markdown and PDF.", ""]

with open(os.path.join(OUT, "TODO.md"), "w", encoding="utf-8") as fh:
    fh.write("\n".join(L) + "\n")

print(f"index rows={len(rows)} ok={len(ok)} bad={len(bad)} md={len(md_files)} pdf={len(pdf_files)}")
if bad:
    print("still bad:", ", ".join(r["id"] for r in bad[:20]))
