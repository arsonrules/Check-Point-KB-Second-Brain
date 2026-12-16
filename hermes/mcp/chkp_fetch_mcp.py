"""chkp_sk_fetch: stdio MCP for Hermes (host side). Bounded tools around sync.py / auth_fetch.py; no shell, no credentials.

Env: SK_DATA_DIR (required), SK_PYTHON (python with the archiver deps; default: this interpreter),
     SK_API_URL / SK_API_TOKEN (optional: ask the sk-api container to reindex after a fetch).
Run with a python that has the `mcp` package (Hermes' own venv has it).
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import time

try:                                         # mcp 1.x
    from mcp.server.fastmcp import FastMCP
except ImportError:                          # mcp 2.x (Hermes' own venv) renamed it
    from mcp.server.mcpserver import MCPServer as FastMCP

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "scripts")
PY = os.environ.get("SK_PYTHON") or sys.executable
DATA = os.path.abspath(os.environ["SK_DATA_DIR"])
SK = re.compile(r"sk\d+")
MAX_IDS = 20

mcp = FastMCP("chkp_sk_fetch", instructions="Fetch Check Point SKs (public or login-walled) into the local knowledge base. "
                                           "Never ask the user for credentials: they log in themselves via sk_login.sh.")


def _ids(text: str) -> list[str] | str:
    ids = [i.strip().lower() for i in re.split(r"[,\s]+", text) if i.strip()]
    bad = [i for i in ids if not SK.fullmatch(i)]
    if bad:
        return f"invalid SK id(s): {bad}"
    return list(dict.fromkeys(ids))


def _run(script: str, args: list[str], timeout: int) -> tuple[int, str]:
    """Run a script; on timeout stop WAITING but never kill it, so sync.py still saves failures/report and reindexes."""
    os.makedirs(os.path.join(DATA, ".run"), exist_ok=True)
    log_path = os.path.join(DATA, ".run", f"mcp_{script}_{time.time_ns()}.log")   # per call: concurrent calls don't clobber
    with open(log_path, "w") as log:
        p = subprocess.Popen([PY, os.path.join(SCRIPTS, script), *args], stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True, env={**os.environ, "SK_DATA_DIR": DATA})
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"still running after {timeout}s; it will finish in the background (check sync_status later)"
    with open(log_path, encoding="utf-8", errors="replace") as fh:
        out = fh.read()[-2500:]
    os.remove(log_path)
    return p.returncode, out


def _budget(n: int) -> int:
    # sync.py worst case per call: 3 archiver runs + 30 s and 120 s in-run back-offs + 11 s reindex wait;
    # capped below Hermes' 600 s tool timeout (the run is not killed when we stop waiting)
    return min(180 + 60 * n + 160, 540)


def _have(sk: str) -> bool:
    return bool(glob.glob(os.path.join(DATA, "Markdown", f"{sk} - *.md")))


def _failures() -> dict:
    try:
        with open(os.path.join(DATA, ".run", "failures.json"), encoding="utf-8") as fh:
            return json.load(fh).get("items", {})
    except (OSError, ValueError):
        return {}


def _outcome(ids: list[str], rc: int, out: str) -> dict:
    fails = _failures()
    res = {"fetched": [i for i in ids if _have(i) and i not in fails],
           "failed": [{"sk_id": i, "kind": fails[i]["kind"], "note": fails[i].get("note", "")} for i in ids if i in fails]}
    if rc == 75:
        res["error"] = "another sync/fetch is running (fetch.lock); try again in a few minutes"
    elif rc not in (0, 2):
        res["error"] = f"exit {rc}: {out[-300:]}"
    if "Login session expired" in out:
        res["session_expired"] = True
        res["hint"] = "Not logged in. Ask the user to run sk_login.sh, sign in themselves and keep the window open, then retry. Never ask for their password or MFA code."
    elif any(f["kind"] == "login_required" for f in res["failed"]):
        res["hint"] = "These SKs need a login: use fetch_login_sk after login_check passes."
    if res["fetched"]:
        res["note"] = "Indexed within ~1 minute; then search_sk / get_sk / get_sk_file work on them."
    return res


@mcp.tool()
def fetch_sk(ids: str, refresh: bool = False) -> dict:
    """Download public SKs (markdown + PDF) that are not in the knowledge base yet. ids: 'sk123,sk456' (max 20).
    Already-present SKs are skipped unless refresh=true. Takes ~10-30 s per SK. Returns fetched / failed (with failure
    kind) / already_in_kb."""
    ids = _ids(ids)
    if isinstance(ids, str) or not ids or len(ids) > MAX_IDS:
        return {"error": ids if isinstance(ids, str) else f"give 1-{MAX_IDS} SK ids"}
    have = [i for i in ids if _have(i)] if not refresh else []
    todo = [i for i in ids if i not in have]
    if not todo:
        return {"already_in_kb": have, "fetched": [], "failed": []}
    rc, out = _run("sync.py", ["--ids", ",".join(todo)], _budget(len(todo)))
    return {**_outcome(todo, rc, out), "already_in_kb": have}


@mcp.tool()
def fetch_login_sk(ids: str = "") -> dict:
    """Download SKs that need a Check Point login, through the browser window the USER logged in (see login_check).
    ids empty = every SK currently marked login_required (max 20 per call). If the session is gone the reply says
    session_expired: tell the user to run sk_login.sh and log in; never ask for their password."""
    ids = _ids(ids)
    if isinstance(ids, str):
        return {"error": ids}
    if not ids:
        ids = sorted(i for i, f in _failures().items() if f["kind"] == "login_required")[:MAX_IDS]
        if not ids:
            return {"fetched": [], "failed": [], "note": "no SK is waiting for login"}
    if len(ids) > MAX_IDS:
        return {"error": f"max {MAX_IDS} ids per call"}
    rc, out = _run("sync.py", ["--login", "--ids", ",".join(ids)], _budget(len(ids)))
    return _outcome(ids, rc, out)


@mcp.tool()
def login_check() -> dict:
    """Is the user's logged-in SecureKnowledge browser window alive with a valid session? Read-only, ~10-45 s."""
    rc, out = _run("auth_fetch.py", ["--check"], 90)
    if rc == 0:
        return {"logged_in": True}
    return {"logged_in": False, "how_to_fix": "Ask the user to run `bash <repo>/hermes/scripts/sk_login.sh`, sign in "
            "to Check Point themselves (including MFA) and leave that browser window open. Never request credentials.",
            "detail": out[-300:]}


@mcp.tool()
def sync_now(dry_run: bool = True) -> dict:
    """Run the weekly incremental sync now. dry_run=true (default) only previews: new / updated / retry / login-pending
    SKs. dry_run=false starts the real run in the background (minutes to hours); follow it with sync_status."""
    if dry_run:
        rc, out = _run("sync.py", ["--dry-run"], 300)
        return {"dry_run": True, "exit": rc, "report": out}
    os.makedirs(os.path.join(DATA, ".run"), exist_ok=True)
    log = open(os.path.join(DATA, ".run", "sync_now.log"), "a")
    subprocess.Popen([PY, os.path.join(SCRIPTS, "sync.py")], stdout=log, stderr=log, start_new_session=True,
                     env={**os.environ, "SK_DATA_DIR": DATA})
    return {"started": True, "note": "Running in the background; check sync_status for the report."}


if __name__ == "__main__":
    mcp.run()
