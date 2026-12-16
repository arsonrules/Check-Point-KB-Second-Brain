#!/usr/bin/env python3
"""chkp_sk_fetch tools against fake archiver/auth. Needs a python with `mcp` + the archiver deps:
   ~/.hermes/hermes-agent/venv/bin/python tests/test_fetch_mcp.py   (SK_PYTHON=<archiver venv> for the login_check case)"""
import importlib.util
import os
import shlex
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("ts", os.path.join(ROOT, "tests", "test_sync.py"))
ts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ts)

e = ts._with_login_pending("sk700")
os.environ.update(SK_DATA_DIR=e.data, SK_ARCHIVE_CMD=shlex.join([sys.executable, ts.FAKE]),
                  SK_AUTH_CMD=shlex.join([sys.executable, ts.FAKE_AUTH]), FAKE_PLAN=e.plan_path, SK_BACKOFF="0",
                  SK_MIN_SITEMAP="3", SK_LOGIN_PORT="1", SK_SITEMAP_INDEX="file://" + e.index)   # offline: fake sitemap
spec = importlib.util.spec_from_file_location("fm", os.path.join(ROOT, "hermes", "mcp", "chkp_fetch_mcp.py"))
fm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fm)

assert "invalid" in fm.fetch_sk("sk1; rm -rf /")["error"]
assert "1-20" in fm.fetch_sk("")["error"] and "1-20" in fm.fetch_sk(",".join(f"sk{i}" for i in range(21)))["error"]
r = fm.fetch_sk("sk100")                                         # already in the KB
assert r["already_in_kb"] == ["sk100"] and r["fetched"] == []
r = fm.fetch_sk("sk900, sk901")
assert sorted(r["fetched"]) == ["sk900", "sk901"] and "note" in r and not r["failed"], r
e.set_plan({"sk902": "login", "sk903": "not_found"})
r = fm.fetch_sk("sk902 sk903")
assert {f["sk_id"]: f["kind"] for f in r["failed"]} == {"sk902": "login_required", "sk903": "not_found"} and "fetch_login_sk" in r["hint"], r
os.environ["FAKE_AUTH"] = "expired"
r = fm.fetch_login_sk()                                          # defaults to every login_required SK
assert r["session_expired"] and "sk_login.sh" in r["hint"] and "password" in r["hint"], r
os.environ.pop("FAKE_AUTH")
r = fm.fetch_login_sk("sk700")
assert r["fetched"] == ["sk700"] and not r["failed"], r
assert "sk700" not in fm._failures()
r = fm.sync_now(dry_run=True)
assert r["exit"] == 0 and "Login pending" in r["report"], r
r = fm.login_check()                                             # nothing listens on port 1 -> clean "not logged in"
assert r["logged_in"] is False and "sk_login.sh" in r["how_to_fix"], r
print("PASS fetch_mcp")
