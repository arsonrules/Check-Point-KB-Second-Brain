#!/usr/bin/env python3
"""
Fetch the login-walled Check Point SKs using an authenticated browser session.

Logged-in content is NOT in the Next.js page data (that stays anonymous) - the
site calls
    https://iapi-services-ucs.checkpoint.com/api/support-center-mms/api/getSK/<sk>
with `x-access-token: <session token>` + checkpoint.com session cookies.
The token only appears in that request header, so we mint it by reloading a page
inside the browser and sniffing the Network event, then reuse it for the batch
(and re-mint it whenever the API answers sso_unauthorized).

The login lives in a browser window the USER logged in (sk_login.sh, remote-debugging port SK_LOGIN_PORT): the
session cookie exists only in that process, so we attach to it and never restart it. Credentials are never seen here.

Exit codes: 0 done, 3 no logged-in window / session expired (log in again with sk_login.sh).
  auth_fetch.py --check                      -> exit 0 if a usable token can be minted
  auth_fetch.py --out DIR --ids-from FILE    -> fetch those SKs (md + pdf into DIR)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import random
import re
import shutil
import signal
import threading
import time

import importlib.util
import sys

# reuse the renderer from the public-set archiver
_spec = importlib.util.spec_from_file_location(
    "cpsk", os.path.join(os.path.dirname(os.path.abspath(__file__)), "cpsk_archive.py"))
A = importlib.util.module_from_spec(_spec)
sys.modules["cpsk"] = A
_spec.loader.exec_module(A)

API = "https://iapi-services-ucs.checkpoint.com/api/support-center-mms/api/getSK/"
SK_URL = "https://support.checkpoint.com/results/sk/"
BRAVE = next((c for c in ("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", shutil.which("brave-browser"), shutil.which("brave")) if c and os.access(c, os.X_OK)), None) or A.CHROME
PORT = int(os.environ.get("SK_LOGIN_PORT", "9333"))
EXPIRED = 3

log = A.log
STOP = threading.Event()


def to_schema(j: dict) -> dict:
    """Map the authenticated API payload onto the renderer's schema."""
    j = A.normalize_meta(dict(j))

    def join(v):
        if isinstance(v, list):
            return ", ".join(str(x) for x in v if str(x).strip())
        return str(v or "")

    return {
        "id": j.get("id", ""),
        "title": (j.get("title") or "").strip(),
        "solution": j.get("fix") or "",
        "symptoms": j.get("symptoms") if isinstance(j.get("symptoms"), list) else [],
        "cause": "",
        "products": join(j.get("products")),
        "versions": join(j.get("versions")),
        "OS": join(j.get("os")),
        "platform": join(j.get("platform")),
        "category": j.get("category") or "",
        "techLevel": j.get("partition") or "",
        "status": j.get("status") or "",
        "dateCreated": j.get("created") or "",
        "lastModified": j.get("lastUpdated") or "",
        "isDeleted": "false",
    }


class AuthFetcher(A.ChromeCDP):
    """ChromeCDP + token sniffing + authenticated API batch fetch."""

    def __init__(self, attach_port: int = 0, **kw):
        super().__init__(**kw)
        self.token = ""
        self.attach_port = attach_port
        self.external = False

    def start(self):
        if not self.attach_port:
            return super().start()
        # attach to the window the user logged in with - its session cookie
        # lives in that process, so we must never restart it
        import urllib.request
        from websockets.sync.client import connect
        lst = json.loads(urllib.request.urlopen(
            f"http://127.0.0.1:{self.attach_port}/json/list", timeout=10).read().decode())
        pages = [t for t in lst if t.get("type") == "page" and "checkpoint" in t.get("url", "")]
        pages = pages or [t for t in lst if t.get("type") == "page"]
        if not pages:
            raise RuntimeError("no page target to attach to")
        self.ws = connect(pages[0]["webSocketDebuggerUrl"], max_size=None,
                          open_timeout=30, close_timeout=5)
        self._send("Page.enable")
        self._send("Runtime.enable")
        self.external = True
        log(f"attached to port {self.attach_port}: {pages[0]['url'][:60]}")

    def stop(self):
        if self.external:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None
            return
        super().stop()

    # -- token
    def mint_token(self, timeout=45):
        self._send("Network.enable")
        self._send("Page.navigate", url=SK_URL + "sk2821")
        deadline = time.time() + timeout
        seen = []
        while time.time() < deadline:
            try:
                msg = json.loads(self.ws.recv(timeout=5))
            except Exception:
                continue
            if msg.get("method") != "Network.requestWillBeSent":
                continue
            req = msg["params"]["request"]
            # site revamp: page loads now hit /api/v2/articles/<id> instead of
            # /api/getSK/<id>; accept any iapi call that carries the token
            if "iapi-services-ucs" not in req["url"] and "getSK" not in req["url"]:
                continue
            for k, v in req["headers"].items():
                if k.lower() != "x-access-token":
                    continue
                v = (v or "").strip()
                seen.append(v)
                if len(v) >= 20 and v.lower() not in ("null", "undefined"):
                    self.token = v
                    log(f"token minted (len {len(v)})")
                    return v
        log(f"mint failed; tokens seen: {[ (t[:6] + '…' + str(len(t))) for t in seen[-4:] ]}")
        raise RuntimeError("could not mint a usable x-access-token")

    # -- batch
    def api_batch(self, ids, tok):
        js = (
            "(async () => {"
            f"const ids = {json.dumps(ids)};"
            f"const tok = {json.dumps(tok)};"
            "const out = [];"
            "for (const id of ids) {"
            " try {"
            f"  const r = await fetch('{API}' + id,"
            "     {credentials:'include', headers:{'x-access-token': tok}});"
            "  out.push([id, r.status, await r.text()]);"
            " } catch (e) { out.push([id, 'ERR', String(e).slice(0,100)]); }"
            "}"
            "return JSON.stringify(out);"
            "})()"
        )
        val = self.evaluate(js)
        return [(r[0], r[1], r[2]) for r in json.loads(val)]


class Runner:
    def __init__(self, a):
        self.a = a
        self.out = os.path.abspath(a.out)
        self.run_dir = os.path.join(self.out, ".run")
        self.tmp = os.path.join(self.run_dir, "tmp")
        os.makedirs(self.tmp, exist_ok=True)
        self.md_dir = os.path.join(self.out, a.md_dir)
        self.pdf_dir = os.path.join(self.out, a.pdf_dir)
        os.makedirs(self.md_dir, exist_ok=True)
        os.makedirs(self.pdf_dir, exist_ok=True)
        self.state_path = os.path.join(self.run_dir, "results.jsonl")
        self.results = {}
        self._load_state()
        self.done = 0
        self.fetcher = AuthFetcher(chrome=BRAVE if a.browser == "brave" else A.CHROME,
                                   profile=a.profile_dir,
                                   headless=not a.headed,
                                   keep_profile=bool(a.profile_dir),
                                   attach_port=getattr(a, "attach_port", 0))

    def _load_state(self):
        if not os.path.exists(self.state_path):
            return
        for line in open(self.state_path, encoding="utf-8"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            self.results[r["id"]] = r

    def record(self, row):
        self.results[row["id"]] = row
        with open(self.state_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def process(self, sk, status, text, tok_retry=0):
        url = SK_URL + sk
        row = {"id": sk, "url": url, "title": "", "products": "", "versions": "",
               "result": "", "md": "", "pdf": "", "note": ""}
        if status == 401 or (status == 200 and text.lstrip().startswith('{ "success" : false')):
            return "AUTH"
        if status != 200:
            row["result"] = "error"
            row["note"] = f"http {status}"
            self.record(row)
            return "ERR"
        try:
            j = json.loads(text)
            if isinstance(j, dict) and j.get("sso_unauthorized"):
                return "AUTH"
            j = j.get("data", j) if "data" in j and isinstance(j.get("data"), dict) else j
        except Exception as e:
            row["result"] = "error"
            row["note"] = "json: " + str(e)[:80]
            self.record(row)
            return "ERR"

        d = to_schema(j)
        row["title"] = d["title"]
        row["products"] = d["products"]
        row["versions"] = d["versions"]

        body = (d["solution"] or "").strip()
        if not body and not d["symptoms"]:
            row["result"] = "still_gated"
            row["note"] = "empty body even when authenticated"
            self.record(row)
            log(f"{sk} STILL EMPTY {d['title'][:40]}")
            return "EMPTY"

        stem = A.safe_stem(sk, d["title"])
        html_path = os.path.join(self.tmp, sk + ".html")
        with open(html_path, "w", encoding="utf-8") as fh:
            fh.write(A.build_html(d, url))
        md_path = os.path.join(self.md_dir, stem + ".md")
        try:
            md = A.markitdown_convert(html_path)
            if len(md.strip()) < 40:
                raise ValueError("markdown too short")
            with open(md_path, "w", encoding="utf-8") as fh:
                fh.write(md)
            row["md"] = os.path.basename(md_path)
        except Exception as e:
            row["result"] = "error"
            row["note"] = "md: " + str(e)[:90]
            self.record(row)
            return "ERR"

        pdf_path = os.path.join(self.pdf_dir, stem + ".pdf")
        if A.html_to_pdf(html_path, pdf_path):
            row["result"] = "ok"
            row["pdf"] = os.path.basename(pdf_path)
            self.record(row)
            log(f"{sk} ok {os.path.getsize(pdf_path)//1024}KB {d['title'][:46]}")
            return "OK"
        row["result"] = "pdf_failed"
        row["note"] = "chrome produced no pdf"
        self.record(row)
        return "PDFFAIL"

    def run(self, ids):
        todo = [i for i in ids if self.a.limit <= 0 or True][: (self.a.limit or len(ids))]
        log(f"queue {len(todo)} SKs (authenticated)")
        for attempt in (1, 2, 3):
            try:
                self.fetcher.start()
                break
            except Exception as e:
                log(f"browser start failed ({attempt}/3): {str(e)[:90]}")
                try:
                    self.fetcher.stop()
                except Exception:
                    pass
                time.sleep(10)
        else:
            log("giving up: no logged-in browser window to attach to")
            return EXPIRED
        try:
            tok = self.fetcher.mint_token()
        except Exception as e:
            log(f"token mint failed: {e}")
            self.fetcher.stop()
            return EXPIRED

        t0 = time.time()
        i = 0
        stats = {"ok": 0, "empty": 0, "err": 0}
        remints = 0
        while i < len(todo) and not STOP.is_set():
            batch = todo[i:i + self.a.batch]
            i += len(batch)
            try:
                rows = self.fetcher.api_batch(batch, tok)
            except Exception as e:
                log(f"fetch error: {str(e)[:100]} - reminting token")
                try:
                    tok = self.fetcher.mint_token()
                except Exception:
                    self.fetcher.stop()
                    return EXPIRED
                i -= len(batch)
                remints += 1
                if remints > 5:
                    self.fetcher.stop()
                    return EXPIRED
                continue

            auth_fail = 0
            for sk, status, text in rows:
                r = self.process(sk, status, text)
                if r == "AUTH":
                    auth_fail += 1
                elif r == "OK":
                    stats["ok"] += 1
                elif r == "EMPTY":
                    stats["empty"] += 1
                elif r in ("ERR", "PDFFAIL"):
                    stats["err"] += 1
            if auth_fail:
                log(f"{auth_fail} auth failures - re-minting token, requeue")
                time.sleep(5)
                try:
                    tok = self.fetcher.mint_token()
                except Exception:
                    self.fetcher.stop()
                    return EXPIRED                              # session gone: stop, do not hammer the API
                i -= len(batch)
                remints += 1
                if remints > 5:
                    self.fetcher.stop()
                    return EXPIRED
                continue

            self.done += len(rows)
            if self.done % 250 < self.a.batch:
                el = time.time() - t0
                rate = self.done / el if el else 0
                eta = (len(todo) - self.done) / rate / 3600 if rate else 0
                log(f"PROGRESS {self.done}/{len(todo)} {rate*60:.1f}/min eta {eta:.1f}h "
                    f"| ok={stats['ok']} empty={stats['empty']} err={stats['err']}")
            time.sleep(self.a.interval * random.uniform(0.85, 1.15))
        self.fetcher.stop()
        log(f"done: {self.done} processed, ok={stats['ok']} empty={stats['empty']} err={stats['err']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    ap.add_argument("--ids-from", default="")
    ap.add_argument("--check", action="store_true", help="only verify that the logged-in window yields a token")
    ap.add_argument("--profile-dir", required=False, default="")
    ap.add_argument("--attach-port", type=int, default=PORT,
                    help="attach to an already-running browser (keeps its session)")
    ap.add_argument("--browser", default="brave", choices=["brave", "chrome"])
    ap.add_argument("--md-dir", default="Markdown")
    ap.add_argument("--pdf-dir", default="PDF")
    ap.add_argument("--batch", type=int, default=6)
    ap.add_argument("--interval", type=float, default=1.2)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--headed", action="store_true")
    a = ap.parse_args()

    if a.check:
        f = AuthFetcher(attach_port=a.attach_port)
        try:
            f.start()
            f.mint_token()
        except Exception as e:  # noqa: BLE001
            log(f"not logged in: {str(e)[:120]}")
            sys.exit(EXPIRED)
        finally:
            f.stop()
        log("login ok")
        return
    if not (a.out and a.ids_from):
        ap.error("--out and --ids-from are required unless --check")
    ids = [l.strip() for l in open(a.ids_from) if l.strip()]
    r = Runner(a)

    def bye(sig, frm):
        log(f"signal {sig}: stopping")
        STOP.set()
    signal.signal(signal.SIGINT, bye)
    signal.signal(signal.SIGTERM, bye)
    sys.exit(r.run(ids) or 0)


if __name__ == "__main__":
    main()
