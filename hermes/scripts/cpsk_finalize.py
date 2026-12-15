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

L = ["# Check Point SK 下載狀態", "",
     f"更新時間：{time.strftime('%Y-%m-%d %H:%M %Z')}", "",
     f"- SK 總數：**{len(rows)}**",
     f"- 成功（md + pdf）：**{len(ok)}**",
     f"- Markdown 檔數：{len(md_files)}　PDF 檔數：{len(pdf_files)}",
     f"- 未完成：**{len(bad)}**", ""]

if bad:
    L += ["## 需要人工處理（無法下載 / 需登入 / 不存在）", "",
          "| SK ID | 狀態 | 說明 | 連結 |", "|---|---|---|---|"]
    for r in sorted(bad, key=lambda x: int("".join(c for c in x["id"] if c.isdigit()) or 0)):
        L.append(f"| {r['id']} | {r.get('result','')} | {r.get('note','') or '-'} | "
                 f"https://support.checkpoint.com/results/sk/{r['id']} |")
else:
    L += ["## 需要人工處理", "",
          "無。所有 SK 皆已取得 Markdown 與 PDF。", ""]

with open(os.path.join(OUT, "TODO.md"), "w", encoding="utf-8") as fh:
    fh.write("\n".join(L) + "\n")

print(f"index rows={len(rows)} ok={len(ok)} bad={len(bad)} md={len(md_files)} pdf={len(pdf_files)}")
if bad:
    print("still bad:", ", ".join(r["id"] for r in bad[:20]))
