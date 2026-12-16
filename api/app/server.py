"""sk-api: MCP (streamable HTTP, /mcp) + small REST on one port. Read-only over the SK data dir."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import shutil
import threading
import time

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, JSONResponse, Response

from . import indexer, summarize

DATA = os.environ.get("SK_DATA", "/data")
DB_PATH = os.environ.get("SK_INDEX_DB", "/index/sk.db")
OUTBOX = os.environ.get("SK_OUTBOX", "/outbox")
HOST_OUTBOX = os.environ.get("HOST_OUTBOX_DIR", "")
TOKEN = os.environ.get("MCP_TOKEN", "")
SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL", "300"))
MAX_FILE_MB = float(os.environ.get("IM_MAX_FILE_MB", "10"))
MAX_CHARS = 30000                      # Hermes truncates tool output at 50 KB; stay well under
SK_ID = re.compile(r"sk\d+")
CJK = re.compile(r"[\u3400-\u9fff]")             # CJK characters: the SK corpus is English

_scan_lock = threading.Lock()
_state = {"indexing": False, "last": {}}


def db():
    return indexer.connect(DB_PATH)


def run_scan() -> dict:
    if not _scan_lock.acquire(blocking=False):
        return {"status": "already_running"}
    _state["indexing"] = True
    try:
        c = db()
        _state["last"] = indexer.scan(c, DATA)
        c.close()
        return {"status": "done", **_state["last"]}
    finally:
        _state["indexing"] = False
        _scan_lock.release()


def scan_forever() -> None:
    while True:
        try:
            run_scan()
        except Exception as e:  # noqa: BLE001 - keep the loop alive; error is visible in /health
            _state["last"] = {"error": str(e)[:300]}
        time.sleep(SCAN_INTERVAL)


# ---------------------------------------------------------------- core (shared by MCP tools and REST)
def do_search(query: str, product: str = "", version: str = "", limit: int = 8) -> dict:
    limit = max(1, min(int(limit), 25))
    if CJK.search(query) and not indexer.fts_query(query) and not re.search(r"sk\d{3,}", query, re.I):
        return {"results": [], "hint": "Query has no English keywords. The SK corpus is English: retry with English "
                                      "keywords (product names, error strings, versions like R81.20)."}
    c = db()
    try:
        res = indexer.search(c, query, product, version, limit)
    finally:
        c.close()
    out = {"results": res}
    if not res:
        out["hint"] = "No match. Try fewer/other English keywords, drop product/version filters, or use recent_sk."
    if CJK.search(query):
        out["note"] = "Non-English characters were ignored; only the English keywords were searched."
    return out


def read_doc(sk_id: str) -> tuple[dict | None, str]:
    c = db()
    try:
        d = c.execute("SELECT * FROM docs WHERE sk_id=?", (sk_id,)).fetchone()
    finally:
        c.close()
    if not d:
        return None, ""
    with open(os.path.join(DATA, "Markdown", d["md_file"]), encoding="utf-8", errors="replace") as fh:
        return dict(d), fh.read()


def do_get(sk_id: str, section: str = "") -> dict:
    sk_id = sk_id.strip().lower()
    if not SK_ID.fullmatch(sk_id):
        return {"error": "sk_id must look like sk12345"}
    d, text = read_doc(sk_id)
    if not d:
        return {"error": f"{sk_id} is not in the knowledge base (it may not have been fetched yet)."}
    parts = re.split(r"(?m)^(?=## )", text)
    names = [p.splitlines()[0][3:].strip() for p in parts if p.startswith("## ")]
    if section:
        parts = [p for p in parts if p.startswith("## ") and p.splitlines()[0][3:].strip().lower().startswith(section.lower())]
        if not parts:
            return {"error": f"no section '{section}'", "sections": names}
    body, truncated = "", False
    for p in parts:
        room = MAX_CHARS - len(body)
        if len(p) > room:
            body, truncated = body + p[:room], True
            break
        body += p
    out = {"sk_id": sk_id, "title": d["title"], "products": d["products"], "versions": d["versions"],
           "status": d["status"], "last_modified": d["last_modified"], "source": d["source"],
           "pdf_available": bool(d["pdf_file"]), "sections": names, "content": body}
    if truncated:
        out["truncated"] = True
        out["hint"] = "Content truncated; call get_sk again with section=<name from 'sections'>."
    return out


def do_related(sk_id: str, limit: int = 10, mode: str = "all") -> dict:
    sk_id = sk_id.strip().lower()
    if not SK_ID.fullmatch(sk_id):
        return {"error": "sk_id must look like sk12345"}
    if mode not in ("all", "links", "similar"):
        return {"error": "mode must be all, links or similar"}
    d, text = read_doc(sk_id)
    if not d:
        return {"error": f"{sk_id} is not in the knowledge base (it may not have been fetched yet)."}
    c = db()
    try:
        return indexer.related(c, sk_id, text, max(1, min(int(limit), 25)), mode)
    finally:
        c.close()


def _llm_call(fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - provider errors (auth, timeout, quota) go back to the caller as data
        return {"error": "LLM_ERROR", "detail": f"{type(e).__name__}: {str(e)[:300]}"}


def do_summary(sk_id: str, lang: str = "", style: str = "standard") -> dict:
    sk_id = sk_id.strip().lower()
    if not SK_ID.fullmatch(sk_id):
        return {"error": "sk_id must look like sk12345"}
    if not summarize.configured():
        return summarize.NOT_CONFIGURED
    d, text = read_doc(sk_id)
    if not d:
        return {"error": f"{sk_id} is not in the knowledge base (it may not have been fetched yet)."}
    return _llm_call(lambda: summarize.summarize(d, text, lang, style))


def do_ask(question: str, product: str = "", version: str = "", lang: str = "") -> dict:
    if not question.strip():
        return {"error": "question is empty"}
    if not summarize.configured():
        return summarize.NOT_CONFIGURED

    def search(q):
        c = db()
        try:
            return indexer.search(c, q, product, version, 6)
        finally:
            c.close()
    return _llm_call(lambda: summarize.ask(question, product, version, lang, search, read_doc))


def do_files(sk_id: str, fmt: str = "both") -> dict:
    sk_id = sk_id.strip().lower()
    if not SK_ID.fullmatch(sk_id):
        return {"error": "sk_id must look like sk12345"}
    c = db()
    try:
        d = c.execute("SELECT * FROM docs WHERE sk_id=?", (sk_id,)).fetchone()
    finally:
        c.close()
    if not d:
        return {"error": f"{sk_id} is not in the knowledge base."}
    if not HOST_OUTBOX or " " in HOST_OUTBOX:
        return {"error": "HOST_OUTBOX_DIR is not set or contains spaces; file delivery is disabled (see README)."}
    os.makedirs(OUTBOX, exist_ok=True)
    now = time.time()
    for f in os.listdir(OUTBOX):                                                # 24h cleanup
        p = os.path.join(OUTBOX, f)
        if re.fullmatch(r"sk\d+\.(md|pdf)", f) and os.path.isfile(p) and now - os.path.getmtime(p) > 86400:   # only our own files
            os.remove(p)
    want = ["md", "pdf"] if fmt == "both" else [fmt]
    media, notes = [], []
    for ext in want:
        if ext not in ("md", "pdf"):
            return {"error": "format must be md, pdf or both"}
        src = os.path.join(DATA, "Markdown" if ext == "md" else "PDF", d["md_file"] if ext == "md" else d["pdf_file"])
        if ext == "pdf" and not d["pdf_file"]:
            notes.append("pdf not available")
        elif os.path.getsize(src) > MAX_FILE_MB * 1024 * 1024:
            notes.append(f"{ext} is {os.path.getsize(src) / 1048576:.1f} MB (> {MAX_FILE_MB:g} MB IM limit); "
                         f"not attached. Official page: {d['source']}")
        else:
            shutil.copyfile(src, os.path.join(OUTBOX, f"{sk_id}.{ext}"))
            media.append(f"MEDIA:{HOST_OUTBOX.rstrip('/')}/{sk_id}.{ext}")
    return {"sk_id": sk_id, "title": d["title"], "media": media, "notes": notes,
            "instruction": "Put each MEDIA: line verbatim on its own line at the end of your reply." if media else ""}


def do_recent(days: int = 7, product: str = "") -> dict:
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - max(1, int(days)) * 86400))
    c = db()
    try:
        rows = c.execute("SELECT sk_id,title,products,versions,status,created,last_modified,source FROM docs "
                         "WHERE last_modified>=? AND products LIKE ? ORDER BY last_modified DESC, sk_id LIMIT 50",
                         (cutoff, f"%{product}%")).fetchall()
    finally:
        c.close()
    return {"since": cutoff, "count": len(rows),
            "results": [{**dict(r), "change": "new" if r["created"] >= cutoff else "updated"} for r in rows]}


def jread(name: str, default):
    try:
        with open(os.path.join(DATA, ".run", name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def do_status(failures: bool = False) -> dict:
    rp = os.path.join(DATA, ".run", "last_report.md")
    age = round((time.time() - os.path.getmtime(rp)) / 86400, 1) if os.path.exists(rp) else None
    items = list(jread("failures.json", {}).get("items", {}).values())
    by_kind: dict[str, int] = {}
    for f in items:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    out = {"report_age_days": age,
           "last_report": open(rp, encoding="utf-8").read()[:3000] if age is not None else "(no sync report yet)",
           "open_failures": sum(1 for f in items if not f["parked"] and f["kind"] != "login_required"),
           "parked": sum(1 for f in items if f["parked"]),
           "needs_login": sorted(f["sk_id"] for f in items if f["kind"] == "login_required"),
           "failures_by_kind": by_kind}
    if failures:
        out["failures"] = sorted(items, key=lambda f: (f["kind"], f["sk_id"]))[:100]
    return out


def do_health() -> dict:
    c = db()
    try:
        n = c.execute("SELECT count(*) FROM docs").fetchone()[0]
        md = int((c.execute("SELECT v FROM meta WHERE k='md_files'").fetchone() or [0])[0])
    finally:
        c.close()
    rp = os.path.join(DATA, ".run", "last_report.md")
    return {"ok": True, "docs": n, "md_files": md, "drift": md - n, "indexing": _state["indexing"],
            "last_scan": _state["last"], "sync_age_days": round((time.time() - os.path.getmtime(rp)) / 86400, 1)
            if os.path.exists(rp) else None}


# ---------------------------------------------------------------- MCP
mcp = FastMCP("chkp_sk", host="0.0.0.0", port=8765, stateless_http=True, json_response=True,
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
              instructions="Check Point SecureKnowledge (SK) knowledge base. The corpus is English: query with English "
                           "keywords. Never answer SK content from memory; cite sk ids and Source URLs.")


@mcp.tool()
def search_sk(query: str, product: str = "", version: str = "", limit: int = 8) -> dict:
    """Search Check Point SKs. Use ENGLISH keywords (product, feature, error text, version like R81.20) or an sk id.
    Optional product / version filters (substring match, e.g. product='Security Gateway', version='R82').
    Returns sk_id, title, versions, status, last_modified, source URL and the best matching passage.
    Next step: call get_sk for the top 1-3 results before answering."""
    return do_search(query, product, version, limit)


@mcp.tool()
def get_sk(sk_id: str, section: str = "") -> dict:
    """Get the full text of one SK (e.g. 'sk1000007'), or only one section (Symptoms, Cause, Solution...).
    Long SKs are truncated; the reply then lists 'sections' to fetch one by one."""
    return do_get(sk_id, section)


@mcp.tool()
def related_sk(sk_id: str, limit: int = 10, mode: str = "all") -> dict:
    """Find SKs related to one SK. Groups: cites / cited_by (explicit links), similar (same topic, even when the SK has
    no links), common_refs (hub SKs such as the CPInfo utility, shown separately), outside_kb (cited but not in the
    knowledge base; official URL given). mode: 'all', 'links' or 'similar'. Use after get_sk to answer 'what else
    should I read'."""
    return do_related(sk_id, limit, mode)


@mcp.tool()
async def summarize_sk(sk_id: str, lang: str = "", style: str = "standard") -> dict:
    """Summarise ONE SK with the configured LLM: conclusion, symptoms, cause, solution (commands verbatim), versions,
    notes. lang defaults to SUMMARY_LANG (e.g. zh-TW); style 'standard' or 'brief'. Cached until the SK changes.
    Commands not found in the source are flagged in 'unverified'. Returns error LLM_NOT_CONFIGURED if no LLM is set up
    (then call get_sk and summarise yourself)."""
    return await asyncio.to_thread(do_summary, sk_id, lang, style)


@mcp.tool()
async def ask_sk(question: str, product: str = "", version: str = "", lang: str = "") -> dict:
    """Answer a question (any language) from the SK knowledge base in one call: the server rewrites it into English
    keywords, retrieves the top SKs, and answers with [skNNN] citations. Slower than search_sk (one LLM round trip or
    more); use it for Chinese or vague questions. Returns error LLM_NOT_CONFIGURED if no LLM is set up (then use
    search_sk + get_sk)."""
    return await asyncio.to_thread(do_ask, question, product, version, lang)


@mcp.tool()
def get_sk_file(sk_id: str, format: str = "both") -> dict:
    """Prepare the original SK file(s) for download. format: 'md', 'pdf' or 'both'.
    The reply contains 'media' lines (MEDIA:<path>); put each verbatim on its own line at the end of your answer
    so the chat platform attaches the file. If a file is too large, 'notes' explains and gives the official URL."""
    return do_files(sk_id, format)


@mcp.tool()
def recent_sk(days: int = 7, product: str = "") -> dict:
    """List SKs created or updated in the last N days (by Last Modified), newest first. Optional product filter."""
    return do_recent(days, product)


@mcp.tool()
def sync_status(failures: bool = False) -> dict:
    """Read-only status of the weekly SK download job: last report, age, open/parked failures by kind, SKs that need
    a manual login. failures=true also lists each failed SK (kind, attempts, next retry)."""
    return do_status(failures)


# ---------------------------------------------------------------- REST (same token)
@mcp.custom_route("/health", methods=["GET"])
async def health(request):
    return JSONResponse(do_health())


@mcp.custom_route("/search", methods=["GET"])
async def r_search(request):
    p = request.query_params
    return JSONResponse(do_search(p.get("q", ""), p.get("product", ""), p.get("version", ""), int(p.get("limit", 8))))


@mcp.custom_route("/sk/{sk_id}", methods=["GET"])
async def r_sk(request):
    return JSONResponse(do_get(request.path_params["sk_id"], request.query_params.get("section", "")))


@mcp.custom_route("/related/{sk_id}", methods=["GET"])
async def r_related(request):
    p = request.query_params
    return JSONResponse(do_related(request.path_params["sk_id"], int(p.get("limit", 10)), p.get("mode", "all")))


@mcp.custom_route("/summary/{sk_id}", methods=["GET"])
async def r_summary(request):
    p = request.query_params
    return JSONResponse(await asyncio.to_thread(do_summary, request.path_params["sk_id"], p.get("lang", ""), p.get("style", "standard")))


@mcp.custom_route("/ask", methods=["GET"])
async def r_ask(request):
    p = request.query_params
    return JSONResponse(await asyncio.to_thread(do_ask, p.get("q", ""), p.get("product", ""), p.get("version", ""), p.get("lang", "")))


@mcp.custom_route("/files/{name}", methods=["GET"])
async def r_file(request):
    m = re.fullmatch(r"(sk\d+)\.(md|pdf)", request.path_params["name"])
    d, _ = read_doc(m.group(1)) if m else (None, "")
    f = d and d["md_file" if m.group(2) == "md" else "pdf_file"]
    if not f:
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(os.path.join(DATA, "Markdown" if m.group(2) == "md" else "PDF", f))


@mcp.custom_route("/status", methods=["GET"])
async def r_status(request):
    return JSONResponse(do_status(request.query_params.get("failures") == "true"))


@mcp.custom_route("/failures", methods=["GET"])
async def r_failures(request):
    return JSONResponse(do_status(True))


@mcp.custom_route("/reindex", methods=["POST"])
async def r_reindex(request):
    threading.Thread(target=run_scan, daemon=True).start()          # scan is incremental; ids in the body are not needed
    return JSONResponse({"status": "started"}, status_code=202)


class Bearer(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path != "/health":
            got = request.headers.get("authorization", "")
            if not hmac.compare_digest(got.encode(), f"Bearer {TOKEN}".encode()):
                return Response("unauthorized", status_code=401)
        return await call_next(request)


def main() -> None:
    if len(TOKEN) < 16:
        raise SystemExit("MCP_TOKEN missing or too short (run `make init`)")
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = db()
    indexer.init(c)
    c.close()
    threading.Thread(target=scan_forever, daemon=True).start()
    app = mcp.streamable_http_app()
    app.add_middleware(Bearer)
    uvicorn.run(app, host="0.0.0.0", port=8765, log_level="warning")


if __name__ == "__main__":
    main()
