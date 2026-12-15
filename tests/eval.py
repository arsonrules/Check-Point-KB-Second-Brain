"""Retrieval eval: hit@5 of search_sk over tests/eval_queries.json (needs the running sk-api). Gate: >= 80%."""
import json
import os
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
env = dict(l.strip().split("=", 1) for l in open(os.path.join(HERE, "..", ".env")) if "=" in l and not l.startswith("#"))
TOKEN, K = env["MCP_TOKEN"], 5


def search(q):
    r = urllib.request.Request("http://127.0.0.1:8765/search?" + urllib.parse.urlencode({"q": q, "limit": 10}),
                               headers={"Authorization": f"Bearer {TOKEN}"})
    return [x["sk_id"] for x in json.load(urllib.request.urlopen(r))["results"]]


qs = json.load(open(os.path.join(HERE, "eval_queries.json")))
hits = hard_hits = 0
for c in qs:
    ids = search(c["q"])
    rank = next((i + 1 for i, s in enumerate(ids) if s in c["expect"]), None)
    ok = bool(rank and rank <= K)
    hits += ok
    hard_hits += ok and c.get("hard", False)
    print(f"{'OK  ' if rank and rank <= K else 'MISS'} rank={rank} {c['expect'][0]}  {c['q'][:70]}")
pct = 100 * hits / len(qs)
nh = sum(1 for c in qs if c.get("hard"))
print(f"hit@{K} = {hits}/{len(qs)} = {pct:.0f}%  (vague paraphrases only: {hard_hits}/{nh})  (embeddings needed if < 80%)")
sys.exit(0 if pct >= 80 else 1)
