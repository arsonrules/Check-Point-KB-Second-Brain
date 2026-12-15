"""make llm-test: one real summary + one real ask against YOUR provider (needs LLM_* in .env, container restarted)."""
import json
import os
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
env = dict(l.strip().split("=", 1) for l in open(os.path.join(HERE, "..", ".env")) if "=" in l and not l.startswith("#"))


def get(path):
    r = urllib.request.Request("http://127.0.0.1:8765" + path, headers={"Authorization": f"Bearer {env['MCP_TOKEN']}"})
    return json.load(urllib.request.urlopen(r, timeout=180))


s = get("/summary/sk1000007")
if "error" in s:
    sys.exit(f"summary failed: {s}")
print(f"[{s['model']}] cached={s['cached']} unverified={s['unverified']}\n{s['summary']}\n")
a = get("/ask?" + urllib.parse.urlencode({"q": "升級到 R81.20 Jumbo take 158 之後無法上網怎麼辦"}))
if "error" in a:
    sys.exit(f"ask failed: {a}")
print(f"queries={a['queries']}\nsources={[x['sk_id'] for x in a['sources']]}\n{a['answer']}")
sys.exit(0 if "sk1000007" in [x["sk_id"] for x in a["sources"]] else "expected sk1000007 among the sources")
