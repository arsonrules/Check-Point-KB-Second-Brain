#!/usr/bin/env python3
"""End-to-end checks against a running sk-api (reads .env). Run: python3 tests/smoke.py"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = dict(l.strip().split("=", 1) for l in open(os.path.join(ROOT, ".env")) if "=" in l and not l.startswith("#"))
TOKEN = ENV["MCP_TOKEN"].split("#")[0].strip()
BASE = os.environ.get("SK_API", "http://127.0.0.1:" + (ENV.get("SK_PORT", "8765").split("#")[0].strip() or "8765"))
OUTBOX = ENV["OUTBOX_DIR"].split("#")[0].strip()


def call(path, method="GET", body=None, token=TOKEN, headers=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def jget(path, **kw):
    st, b = call(path, **kw)
    assert st == 200, (path, st, b[:200])
    return json.loads(b)


def mcp(method, params=None, token=TOKEN, rid=1):
    body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
    st, b = call("/mcp", "POST", body, token, {"Content-Type": "application/json",
                                                 "Accept": "application/json, text/event-stream"})
    return st, (json.loads(b) if st == 200 else b)


def tool(name, **args):
    st, r = mcp("tools/call", {"name": name, "arguments": args})
    assert st == 200 and not r["result"].get("isError"), (name, st, r)
    sc = r["result"].get("structuredContent")
    return sc if sc is not None else json.loads(r["result"]["content"][0]["text"])


CHECKS = []


def check(fn):
    CHECKS.append(fn)
    return fn


@check
def health_open_and_populated():
    for _ in range(30):                                  # a periodic scan may be running; wait for it
        h = json.loads(call("/health", token="")[1])
        if not h["indexing"]:
            break
        time.sleep(2)
    assert h["docs"] > 0, h
    assert not h["indexing"] and h["drift"] == 0, f"index not settled: {h}"


@check
def auth_required():
    assert call("/search?q=gaia", token="")[0] == 401
    assert call("/search?q=gaia", token="wrong-token-wrong-token")[0] == 401
    assert mcp("tools/list", token="")[0] == 401


@check
def mcp_lists_tools():
    st, r = mcp("tools/list")
    names = {t["name"] for t in r["result"]["tools"]}
    assert {"search_sk", "get_sk", "related_sk", "summarize_sk", "ask_sk", "get_sk_file", "recent_sk", "sync_status"} <= names, names


@check
def search_finds_known_sk():
    cases = [("R81.20 Jumbo take 158 internet connectivity after upgrade", "sk1000007"),
             ("Maestro VSNext VLAN virtual switch uplink ports", "sk1000003"),
             ("ipsrd_transact VIRTUALSYSTEM vrrp BGP error", "sk1000009"),
             ("local Gaia users two-factor authentication not enforced", "sk1000006"),
             ("sk1000020", "sk1000020")]
    for q, want in cases:
        ids = [r["sk_id"] for r in tool("search_sk", query=q)["results"]]
        assert want in ids[:3], (q, want, ids)


@check
def search_filters_and_chinese_hint():
    r = tool("search_sk", query="BGP", product="Scalable Platforms", limit=5)["results"]
    assert r and all("Scalable Platforms" in x["products"] for x in r), r
    # Chinese query (escaped): must return the "use English keywords" hint
    r = tool("search_sk", query="\u5347\u7d1a\u5f8c\u7121\u6cd5\u9023\u7db2")
    assert not r["results"] and "English" in r["hint"], r


@check
def get_sk_full_section_and_truncation():
    d = tool("get_sk", sk_id="sk1000007")
    assert "Jumbo" in d["title"] and d["content"] and "Solution" in d["sections"], d.keys()
    s = tool("get_sk", sk_id="sk1000007", section="Solution")
    assert s["content"].startswith("## Solution")
    assert "error" in tool("get_sk", sk_id="sk0")
    big = tool("get_sk", sk_id="sk116380")                      # Jumbo HFA R80.10: very long
    assert len(json.dumps(big)) < 45000, "tool output would exceed Hermes' 50 KB limit"


@check
def files_for_im():
    r = tool("get_sk_file", sk_id="sk1000007", format="both")
    assert len(r["media"]) == 2 and all(m.startswith("MEDIA:/") and " " not in m for m in r["media"]), r
    for m in r["media"]:
        assert os.path.getsize(m[6:]) > 100, m                     # the host path Hermes will read really exists
    assert os.path.getsize(os.path.join(OUTBOX, "sk1000007.pdf")) > 1000


@check
def rest_file_download():
    st, b = call("/files/sk1000007.md")
    assert st == 200 and b.startswith("# sk1000007")


@check
def recent_and_status():
    r = tool("recent_sk", days=3650)
    assert r["count"] > 0 and r["results"][0]["last_modified"] >= r["results"][-1]["last_modified"]
    s = tool("sync_status", failures=True)
    assert "needs_login" in s and "failures_by_kind" in s, s


@check
def related_groups():
    r = tool("related_sk", sk_id="sk125112")                       # has links both ways, one hub, one outside-KB
    assert r["cites"] and r["cited_by"] and r["similar"], r
    assert "sk92739" in [x["sk_id"] for x in r["common_refs"]], "hub must be listed apart, not as 'cites'"
    assert all(x["sk_id"] != "sk92739" for x in r["cites"] + r["similar"])
    assert r["outside_kb"] and r["outside_kb"][0]["source"].startswith("https://support.checkpoint.com/")
    r = tool("related_sk", sk_id="sk1000007")                      # no links at all: similarity must still answer
    assert not r["cites"] and len(r["similar"]) >= 5, r
    assert "sk1000007" not in [x["sk_id"] for x in r["similar"]]
    h = tool("related_sk", sk_id="sk92739")                        # hub: backlinks omitted, not 2706 rows
    assert "cited_by_note" in h and not h["cited_by"]
    assert "error" in tool("related_sk", sk_id="sk999999999")
    st, b = call("/related/sk125112?mode=links")
    assert st == 200 and "similar" not in json.loads(b)


@check
def reindex_endpoint():
    assert call("/reindex", "POST")[0] == 202


if __name__ == "__main__":
    bad = 0
    for fn in CHECKS:
        try:
            fn()
            print("PASS", fn.__name__)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print("FAIL", fn.__name__, "-", repr(e)[:500])
    sys.exit(1 if bad else 0)
