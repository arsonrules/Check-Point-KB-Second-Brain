"""summarize.py with a fake LLM: not-configured, cache, verbatim flagging, long-SK map-reduce, ask fusion."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
os.environ.pop("LLM_MODEL", None)
from app import summarize as S  # noqa: E402

S.CACHE_PATH = os.path.join(tempfile.mkdtemp(), "cache.db")
D = {"sk_id": "sk1", "title": "T", "versions": "R81.20", "status": "Approved", "last_modified": "2026-01-01", "source": "u"}
SRC = "# sk1\n\n## Symptoms\nBoom.\n\n## Solution\n1. Run `fw ctl zdebug drop`.\n2. Edit \\$FWDIR/conf/x\\_y.conf\n"
calls = []


def fake(model, system, user, max_tokens=1500):
    calls.append(system[:20])
    if "JSON only" in system:
        return '{"queries": ["a b", "c d"]}'
    return "**Solution** run `fw ctl zdebug drop` then `fw ctl zdebug -m fw + invented`; edit `$FWDIR/conf/x_y.conf`"


S.llm = fake
assert S.summarize(D, SRC)["error"] == "LLM_NOT_CONFIGURED" and S.ask("q", "", "", "", None, None)["error"] == "LLM_NOT_CONFIGURED"
os.environ["LLM_MODEL"] = "openai/fake"

r = S.summarize(D, SRC)
assert r["unverified"] == ["fw ctl zdebug -m fw + invented"], r["unverified"]      # real cmd + md-escaped path pass, invention flagged
assert "Source excerpt" in r["summary"] and "Run `fw ctl zdebug drop`" in r["summary"] and not r["cached"]
n = len(calls)
assert S.summarize(D, SRC)["cached"] and len(calls) == n                             # cache hit: no LLM call
assert not S.summarize(D, SRC + "\nchanged")["cached"]                               # SK changed -> cache invalid
assert not S.summarize(D, SRC, lang="en")["cached"]                                  # other language -> own entry

big = "## A\n" + "x" * 30000 + "\n## B\n" + "y" * 30000
calls.clear()
S.summarize(D, big)
assert len(calls) == 3, calls                                                         # 2 map batches + 1 reduce

docs = {"sk1": (D, SRC), "sk2": ({**D, "sk_id": "sk2"}, SRC)}
r = S.ask("\u5347\u7d1a\u5f8c\u7121\u6cd5\u9023\u7db2", "", "", "zh-TW", lambda q: [{"sk_id": "sk2"}, {"sk_id": "sk1"}] if q == "a b" else [{"sk_id": "sk1"}], docs.get)
assert [s["sk_id"] for s in r["sources"]] == ["sk1", "sk2"], r["sources"]             # fusion: sk1 hit by both rewrites wins
assert r["queries"] == ["a b", "c d"] and r["unverified"], r
assert S.ask("x", "", "", "", lambda q: [], docs.get)["sources"] == []
print("PASS summarize")
