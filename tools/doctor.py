#!/usr/bin/env python3
"""make doctor: check every moving part, print the fix for each problem. Stdlib only. Exit 1 if any check fails.
OK = fine, WARN = works but look at it, FAIL = broken, INFO = optional feature."""
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.expanduser("~")
HERMES_HOME = os.environ.get("HERMES_HOME", os.path.join(HOME, ".hermes"))
RESULTS = []


def say(level, what, fix=""):
    RESULTS.append(level)
    print(f"{level:5} {what}" + (f"\n        -> {fix}" if fix and level in ("FAIL", "WARN") else ""))


BASE = ""


def env():
    out = {}
    try:
        for line in open(os.path.join(ROOT, ".env")):
            m = re.match(r"([A-Z_]+)=(.*)", line.strip())
            if m:
                out[m[1]] = re.sub(r"\s+#.*$", "", m[2]).strip()
    except OSError:
        pass
    return out


def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=ROOT)
        return p.returncode, p.stdout + p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def http(path, method="GET", body=None, token=None, headers=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e)


def mcp(method, params, token):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    st, b = http("/mcp", "POST", body, token, {"Content-Type": "application/json",
                                                "Accept": "application/json, text/event-stream"})
    try:
        return st, json.loads(b)
    except ValueError:
        return st, b


def main():
    global BASE
    E = env()
    BASE = os.environ.get("SK_API", f"http://127.0.0.1:{E.get('SK_PORT') or 8765}")
    token = E.get("MCP_TOKEN", "")
    print("== Config and data")
    if not E:
        say("FAIL", ".env missing", "make init")
        return finish()
    say("OK" if oct(os.stat(os.path.join(ROOT, ".env")).st_mode)[-3:] == "600" else "WARN", ".env permissions",
        "chmod 600 .env (it holds the MCP token)")
    say("OK" if token else "FAIL", "MCP_TOKEN set", "make init (or put a random hex string in .env)")
    outbox = E.get("OUTBOX_DIR", "")
    say("OK" if outbox and " " not in outbox and os.path.isdir(outbox) else "FAIL", f"OUTBOX_DIR usable ({outbox or 'unset'})",
        "absolute path without spaces (MEDIA: lines break on spaces); make init creates it")
    data = os.path.abspath(os.path.join(ROOT, E.get("SK_DATA_DIR", "./data")))
    md = os.path.join(data, "Markdown")
    n = len([f for f in os.listdir(md) if f.endswith(".md")]) if os.path.isdir(md) else 0
    say("OK" if n else "WARN", f"data dir {data}: {n} markdown files",
        "empty: ask Hermes 'sync_now', or point SK_DATA_DIR at your existing archive and run make reindex")
    for p in (outbox, os.path.join(ROOT, E.get("INDEX_DIR", "./index"))):
        if p and p != p.strip():
            say("FAIL", f"path has trailing whitespace: {p!r}", "remove it from .env")

    print("== Container")
    if shutil.which("docker") is None:
        say("FAIL", "docker not installed", "install Docker Desktop / Docker Engine")
        return finish()
    rc, out = run(["docker", "compose", "ps", "--format", "{{.Service}} {{.Status}}"])
    say("OK" if rc == 0 and re.search(r"\(healthy\)", out) else "FAIL", "sk-api container: " + (out.strip() or "not running"),
        "make up   (Docker Desktop: Settings > General > Start Docker Desktop when you sign in)")
    st, b = http("/health")
    h = json.loads(b) if st == 200 else {}
    say("OK" if h.get("ok") else "FAIL", f"/health {st}", "make logs")
    if h:
        say("OK" if h["docs"] == h["md_files"] else "WARN", f"index: {h['docs']} docs / {h['md_files']} files (drift {h['drift']})",
            "wait one scan (5 min) or make reindex; if it stays: make logs")
    st, r = mcp("tools/list", {}, token)
    tools = [t["name"] for t in r.get("result", {}).get("tools", [])] if st == 200 and isinstance(r, dict) else []
    need = {"search_sk", "get_sk", "related_sk", "get_sk_file", "recent_sk", "sync_status"}
    say("OK" if need <= set(tools) else "FAIL", f"MCP handshake with token ({len(tools)} tools)",
        "token in .env must match the container (make down && make up) and Hermes config (make hermes)")
    say("OK" if mcp("tools/list", {}, "wrong")[0] == 401 else "FAIL", "wrong token is rejected (401)", "auth middleware broken: make logs")
    st, r = mcp("tools/call", {"name": "search_sk", "arguments": {"query": "ClusterXL"}}, token)
    res = r.get("result", {}) if isinstance(r, dict) else {}
    try:
        hits = (res.get("structuredContent") or json.loads((res.get("content") or [{"text": "{}"}])[0]["text"])).get("results", [])
    except (ValueError, KeyError, IndexError, AttributeError):
        hits = []
    say("OK" if hits else "WARN", f"search_sk 'ClusterXL' -> {len(hits)} hits", "index empty or still building: make status")

    print("== Sync (Hermes writes, container reads)")
    st, b = http("/status", token=token)
    s = json.loads(b) if st == 200 else {}
    age = s.get("report_age_days")
    say("OK" if age is not None and age <= 8 else "WARN", f"last weekly report: {age} days ago",
        "no report yet / stale: ask Hermes 'sync_now', check the cron job below")
    say("OK" if not s.get("open_failures") else "WARN", f"open failures: {s.get('open_failures')} {s.get('failures_by_kind') or ''}",
        "see docs/troubleshooting.md; ask Hermes 'which downloads failed'")
    if s.get("needs_login"):
        say("WARN", f"{len(s['needs_login'])} SKs need login: {', '.join(s['needs_login'][:5])}", "make login, sign in, ask Hermes fetch_login_sk")

    print("== Hermes host side")
    py = os.path.join(ROOT, ".venv-hermes", "bin", "python")
    rc, out = run([py, "-c", "import mcp, websockets, markitdown, bs4, requests"]) if os.path.exists(py) else (1, "")
    say("OK" if rc == 0 else "FAIL", "fetch venv (.venv-hermes) imports", "make fetch-venv")
    if shutil.which("hermes") is None:
        say("WARN", "hermes CLI not found: skipping Hermes checks", "install Hermes, then make hermes-install ARGS=--apply")
    else:
        cfg = os.path.join(HERMES_HOME, "config.yaml")
        text = open(cfg).read() if os.path.exists(cfg) else ""
        for name in ("chkp_sk", "chkp_sk_fetch"):
            say("OK" if re.search(rf"^\s+{name}:", text, re.M) else "FAIL", f"{name} in Hermes config",
                'make hermes-install ARGS="--apply"   then restart the gateway: hermes gateway restart')
        say("OK" if os.path.exists(cfg) and oct(os.stat(cfg).st_mode)[-3:] == "600" else "WARN", "config.yaml permissions", f"chmod 600 {cfg}")
        rc, out = run(["hermes", "mcp", "test", "chkp_sk"], 90)
        say("OK" if rc == 0 and "Connected" in out else "FAIL", "hermes mcp test chkp_sk", "token/URL mismatch: make hermes shows the right values")
        say("OK" if os.path.exists(os.path.join(HERMES_HOME, "skills", "chkp-sk", "SKILL.md")) else "FAIL", "skill chkp-sk installed", "make hermes-install ARGS=--apply")
        rc, out = run(["hermes", "cron", "list"], 60)
        block = next((b for b in re.split(r"\n(?=\s*[0-9a-f]{12} \[)", out) if re.search(r"Script:\s+cpsk_weekly\.sh", b)), "")
        job = re.search(r"\[(\w+)\]", block)
        say("OK" if job and job[1] == "active" else "FAIL", "weekly cron job (cpsk_weekly.sh)" + (f" [{job[1]}]" if job else " missing"),
            'make hermes-install ARGS="--apply --deliver discord:<chat_id>"')
        if job and re.search(r"Deliver:\s+(origin|local)\b", block):
            say("WARN", "cron delivers to origin/local: the weekly report will not reach IM", "hermes cron edit <id> --deliver discord:<chat_id>")

    print("== Optional")
    port = E.get("SK_LOGIN_PORT", "9333")
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3)
        if "--login" in sys.argv:                                     # slow (up to ~45 s), so opt-in
            rc, out = run([py, os.path.join(ROOT, "hermes", "scripts", "auth_fetch.py"), "--check"], 120)
            say("OK" if rc == 0 else "WARN", f"login window (port {port}) signed in" if rc == 0 else f"login window (port {port}) is NOT signed in",
                "sign in again in that window (never share the password), then rerun: make doctor ARGS=--login")
        else:
            say("OK", f"login browser window is running (port {port}); to test the sign-in: make doctor ARGS=--login")
    except OSError:
        say("INFO", "no login browser window (only needed for login-walled SKs): make login")
    say("INFO", "LLM summarize_sk/ask_sk " + ("configured: " + E["LLM_MODEL"] if E.get("LLM_MODEL") else "off (Hermes summarizes; fine)"))
    finish()


def finish():
    bad = RESULTS.count("FAIL")
    print(f"\n{RESULTS.count('OK')} ok, {RESULTS.count('WARN')} warn, {bad} fail")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
