#!/usr/bin/env python3
"""
Check Point SecureKnowledge (SK) bulk archiver - browser-backed edition.

Check Point's CloudFront/WAF answers 403 to plain HTTP clients (urllib, curl,
curl_cffi impersonate) but serves a real Chrome fine, so every page is fetched
*inside* a headless Chrome over CDP via fetch(), which keeps the browser's TLS
fingerprint, header order and same-origin cookies.

Per SK:
    fetch  /_next/data/<buildId>/results/sk/<sk>.json   (Next.js page data)
    -> clean standalone HTML
    -> .md  (markitdown)
    -> .pdf (Chrome --print-to-pdf on the clean HTML)
    -> one line in .run/results.jsonl  (resume-safe)

SKs that 404 or sit behind a login wall are listed in TODO.md instead.

    md312/bin/python3.12 cpsk_archive.py --out "<dir>" [--workers 4] [--repair]
"""
from __future__ import annotations

import argparse
import csv
import html as htmllib
import json
import os
import queue
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import gzip
import urllib.error
from concurrent.futures import ThreadPoolExecutor

def find_browser() -> str:
    """Chrome/Chromium binary: $CHROME_BIN or $SK_BROWSER_BIN, else macOS app paths, else common Linux names on PATH."""
    for c in (os.environ.get("CHROME_BIN"), os.environ.get("SK_BROWSER_BIN"),
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"):
        if c and os.access(c, os.X_OK):
            return c
    for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "brave-browser", "chrome"):
        if shutil.which(n):
            return shutil.which(n)
    return "google-chrome"                                      # not found: the launch error names it; set CHROME_BIN


CHROME = find_browser()
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
BASE = "https://support.checkpoint.com"
SK_URL = BASE + "/results/sk/"
SITEMAP_INDEX = BASE + "/sitemaps/secureknowledge-sitemap-index.xml"

PRINT_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
PDF_SEM = threading.Semaphore(3)
_tls = threading.local()
STOP = threading.Event()


def log(msg: str) -> None:
    with PRINT_LOCK:
        print(time.strftime("%H:%M:%S"), msg, flush=True)


# --------------------------------------------------------------- sitemap

def http_get(url: str, timeout: int = 45, retries: int = 3) -> tuple[int, str]:
    delay = 3.0
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return r.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return e.code, ""
            if attempt == retries:
                return e.code, ""
        except Exception:
            if attempt == retries:
                return 0, ""
        time.sleep(delay)
        delay *= 2.5
    return 0, ""


def get_sk_ids(cache_path: str) -> list[str]:
    if os.path.exists(cache_path) and os.path.getsize(cache_path) > 1000:
        ids = [l.strip() for l in open(cache_path) if l.strip()]
        log(f"id list cached: {len(ids)} SKs")
        return ids
    log("fetching sitemap ...")
    st, body = http_get(SITEMAP_INDEX, timeout=120, retries=4)
    parts = re.findall(r"<loc>([^<]+)</loc>", body) if st == 200 else []
    if not parts:
        parts = [BASE + "/sitemaps/secureknowledge-sitemap-part-1.xml"]
    ids: list[str] = []
    for p in parts:
        st2, b2 = 0, ""
        for attempt in range(1, 5):
            st2, b2 = http_get(p, timeout=180, retries=3)
            if st2 == 200 and "<loc>" in b2:
                break
            log(f"  sitemap part retry {attempt} ({st2})")
            time.sleep(20 * attempt)
        if st2 != 200 or "<loc>" not in b2:
            continue
        for u in re.findall(r"<loc>([^<]+)</loc>", b2):
            m = re.search(r"/results/sk/(sk\d+)$", u)
            if m:
                ids.append(m.group(1))
    ids = sorted(set(ids), key=lambda s: int(s[2:]))
    if len(ids) < 1000:
        raise SystemExit(f"sitemap gave only {len(ids)} SKs - refusing to run")
    with open(cache_path, "w") as fh:
        fh.write("\n".join(ids) + "\n")
    log(f"sitemap gave {len(ids)} SKs")
    return ids


# --------------------------------------------------------------- CDP client

class ChromeCDP:
    """Own headless Chrome + one page; fetches data JSON through fetch()."""

    def __init__(self, chrome: str = CHROME, profile: str = "", headless: bool = True,
                 keep_profile: bool = False):
        self.proc = None
        self.ws = None
        self.port = None
        self.profile = profile or None
        self.chrome = chrome
        self.headless = headless
        self.keep_profile = bool(keep_profile)
        self.build_id = None
        self.msg_id = 0
        self.lock = threading.Lock()

    # -- lifecycle
    def start(self):
        from websockets.sync.client import connect
        if not self.profile:
            self.profile = tempfile.mkdtemp(prefix="cpsk_cdp_")
        args = [self.chrome, "--disable-gpu", "--no-first-run",
                "--no-default-browser-check", "--disable-extensions",
                "--disable-background-networking", "--disable-sync",
                "--disable-crash-reporter", "--disable-dev-shm-usage",
                "--remote-debugging-port=0",
                f"--user-data-dir={self.profile}"]
        if self.headless:
            args.insert(1, "--headless=new")
        self.proc = subprocess.Popen(args + ["about:blank"],
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        port_file = os.path.join(self.profile, "DevToolsActivePort")
        for _ in range(100):
            if os.path.exists(port_file):
                try:
                    line = open(port_file).read().split("\n")[0].strip()
                    if line.isdigit():
                        self.port = int(line)
                        break
                except Exception:
                    pass
            time.sleep(0.2)
        if not self.port:
            raise RuntimeError("Chrome never reported a devtools port")

        # wait for the page target
        target = None
        for _ in range(50):
            try:
                lst = json.loads(urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/json/list", timeout=5).read().decode())
                pages = [t for t in lst if t.get("type") == "page"]
                if pages:
                    target = pages[0]
                    break
            except Exception:
                pass
            time.sleep(0.2)
        if not target:
            raise RuntimeError("no page target on the devtools endpoint")

        self.ws = connect(target["webSocketDebuggerUrl"], max_size=None,
                          open_timeout=30, close_timeout=5)
        self._send("Page.enable")
        self._send("Runtime.enable")
        try:
            self._send("Emulation.setUserAgentOverride", userAgent=UA,
                       acceptLanguage="en-US,en;q=0.9", platform="MacIntel")
        except Exception:
            pass
        self.attach()

    def stop(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=10)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        if self.profile and not self.keep_profile:
            shutil.rmtree(self.profile, ignore_errors=True)
        self.ws = self.proc = self.profile = self.port = None

    def restart(self):
        log("CDP: restarting chrome")
        self.stop()
        time.sleep(2)
        self.start()

    # -- plumbing
    def _send(self, method, **params):
        with self.lock:
            self.msg_id += 1
            mid = self.msg_id
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
            deadline = time.time() + 180
            while True:
                if time.time() > deadline:
                    raise TimeoutError(f"{method} timed out")
                m = json.loads(self.ws.recv(timeout=180))
                if m.get("id") == mid:
                    if "error" in m:
                        raise RuntimeError(f"{method}: {m['error']}")
                    return m.get("result", {})

    def evaluate(self, expr: str, await_promise: bool = True):
        r = self._send("Runtime.evaluate", expression=expr,
                       awaitPromise=await_promise, returnByValue=True,
                       timeout=180000)
        if "exceptionDetails" in r:
            raise RuntimeError(str(r["exceptionDetails"])[:300])
        return r["result"].get("value")

    # -- site
    def attach(self, attempts: int = 14, wait: int = 45):
        """Land on a real SK page so fetch() runs same-origin, learn buildId.
        The WAF also blocks plain navigations during a cool-off, so retry."""
        for attempt in range(1, attempts + 1):
            try:
                self._send("Page.navigate", url=SK_URL + "sk60001")
            except Exception as e:
                log(f"attach {attempt}: navigate failed {str(e)[:80]}")
            time.sleep(2.0)
            for _ in range(20):
                try:
                    val = self.evaluate(
                        "(()=>{const e=document.getElementById('__NEXT_DATA__');"
                        "if(!e) return '';try{return JSON.parse(e.textContent).buildId||''}"
                        "catch(x){return ''}})()", await_promise=False)
                except Exception:
                    val = ""
                if val:
                    self.build_id = val
                    log(f"CDP attached (try {attempt}) buildId={val}")
                    return
                time.sleep(1.5)
            log(f"CDP attach {attempt}: page blocked or empty, waiting {wait}s")
            time.sleep(wait)
        raise RuntimeError("could not attach: site kept refusing (rate limit)")

    def fetch_batch(self, ids: list[str], inner: int = 2) -> list[tuple[str, int | str, str]]:
        js = (
            "(async () => {"
            f"const ids = {json.dumps(ids)};"
            f"const BUILD = {json.dumps(self.build_id)};"
            "const one = async (id) => {"
            " try {"
            "  const r = await fetch('/_next/data/' + BUILD + '/results/sk/' + id + '.json',"
            "                     {credentials:'include'});"
            "  const t = await r.text();"
            "  return [id, r.status, t];"
            " } catch (e) { return [id, 'ERR', String(e).slice(0,120)]; }"
            "};"
            "const out = [];"
            f"for (let i = 0; i < ids.length; i += {inner}) {{"
            f"  out.push(...await Promise.all(ids.slice(i, i+{inner}).map(one)));"
            "}"
            "return JSON.stringify(out);"
            "})()"
        )
        val = self.evaluate(js)
        if not isinstance(val, str):
            raise RuntimeError(f"unexpected evaluate payload: {str(val)[:200]}")
        rows = json.loads(val)
        return [(r[0], r[1], r[2]) for r in rows]


# --------------------------------------------------------------- render

def jlist(val):
    if isinstance(val, list):
        return val
    if not val or val in ("null", "[]"):
        return []
    try:
        out = json.loads(val)
        return out if isinstance(out, list) else [str(out)]
    except Exception:
        return [val]


def normalize_meta(d: dict) -> dict:
    """Newer SKs (Dec 2026) ship products as [{id,name,versions,features}], no top-level versions and dates like
    'Oct 23, 2026'. Fold that back into the flat shape/ISO dates the rest of the pipeline and the index expect."""
    import ast
    import datetime
    p = d.get("products")
    if isinstance(p, str) and p.strip().startswith("["):
        try:
            p = ast.literal_eval(p.strip())
        except (ValueError, SyntaxError):
            pass
    if isinstance(p, list) and any(isinstance(x, dict) for x in p):
        names, vers = [], []
        for x in p:
            if isinstance(x, dict):
                names.append(str(x.get("name", "")).strip())
                vers += [str(v).strip() for v in (x.get("versions") or [])]
            else:
                names.append(str(x).strip())
        d["products"] = ", ".join(dict.fromkeys(n for n in names if n))
        if not str(d.get("versions") or "").strip() or d.get("versions") in ("null", "[]"):
            d["versions"] = ", ".join(dict.fromkeys(v for v in vers if v))
    for k in ("dateCreated", "lastModified"):
        v = str(d.get(k) or "").strip()
        for fmt in ("%b %d, %Y", "%B %d, %Y"):
            try:
                d[k] = datetime.datetime.strptime(v, fmt).strftime("%Y-%m-%d")
                break
            except ValueError:
                pass
    return d


def meta_rows(d: dict):
    def g(k):
        v = d.get(k)
        if v is None or v in ("null", "", "[]"):
            return ""
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        return str(v)

    rows = [("SK ID", d.get("id", "")), ("Products", g("products")),
            ("Versions", g("versions")), ("Platform", g("platform")),
            ("Operating System", g("OS")), ("Category", g("category")),
            ("Tech Level", g("techLevel")), ("Status", g("status")),
            ("Created", g("dateCreated")), ("Last Modified", g("lastModified")),
            ("SR Numbers", g("srNumbers"))]
    return [(k, v) for k, v in rows if v]


CSS = """
@page { size: A4; margin: 16mm 14mm 16mm 14mm; }
* { box-sizing: border-box; }
body { font-family: -apple-system, "Helvetica Neue", Helvetica, Arial, sans-serif;
       font-size: 10.5pt; line-height: 1.55; color: #1c1c1e; margin: 0; }
h1 { font-size: 17pt; line-height: 1.3; margin: 0 0 4mm 0; color: #111;
     border-bottom: 2px solid #d32f2f; padding-bottom: 3mm; }
h2 { font-size: 13pt; margin: 7mm 0 2mm; color: #b71c1c;
     border-bottom: 1px solid #e5e5e5; padding-bottom: 1mm; }
h3 { font-size: 11.5pt; margin: 5mm 0 1.5mm; color: #222; }
h4 { font-size: 10.5pt; margin: 4mm 0 1mm; color: #333; }
p { margin: 0 0 2.5mm; }
ul, ol { margin: 0 0 2.5mm; padding-left: 6mm; }
li { margin-bottom: 1mm; }
a { color: #0b57d0; text-decoration: none; word-break: break-word; }
img { max-width: 100%; height: auto; }
table { border-collapse: collapse; width: 100%; margin: 2mm 0 4mm;
        font-size: 9.5pt; page-break-inside: avoid; }
th, td { border: 1px solid #d8d8d8; padding: 1.5mm 2mm; text-align: left;
         vertical-align: top; }
th { background: #f5f5f5; font-weight: 600; width: 28%; }
code, pre, kbd { font-family: "SF Mono", Menlo, Consolas, monospace; font-size: 9pt; }
code { background: #f2f2f4; padding: 0.4mm 1mm; border-radius: 2px; }
pre { background: #f7f7f9; border: 1px solid #e2e2e6; border-left: 3px solid #b71c1c;
      padding: 2.5mm 3mm; overflow-x: auto; white-space: pre-wrap; word-break: break-word;
      page-break-inside: avoid; margin: 0 0 3mm; }
pre code { background: none; padding: 0; }
blockquote { margin: 0 0 3mm; padding: 1.5mm 0 1.5mm 4mm;
             border-left: 3px solid #d8d8d8; color: #444; }
.foot { margin-top: 8mm; border-top: 1px solid #e5e5e5; padding-top: 2mm;
        font-size: 8.5pt; color: #777; }
"""


def build_html(d: dict, url: str) -> str:
    sk = d.get("id", "")
    title = htmllib.escape(d.get("title", "") or "")
    rows = "\n".join(
        f"<tr><th>{htmllib.escape(k)}</th><td>{htmllib.escape(v)}</td></tr>"
        for k, v in meta_rows(d))
    parts = [f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{sk} - {title}</title>
<meta name="sk-id" content="{sk}">
<style>{CSS}</style></head>
<body>
<h1>{sk} &mdash; {title}</h1>
<table>{rows}
<tr><th>Source</th><td><a href="{htmllib.escape(url)}">{htmllib.escape(url)}</a></td></tr>
</table>
"""]
    symptoms = jlist(d.get("symptoms"))
    if symptoms:
        out = ['<div><h2>Symptoms</h2>']
        for s in symptoms:
            s = str(s).strip()
            out.append(s if re.match(r"<[a-zA-Z!/]", s) else f"<p>{htmllib.escape(s)}</p>")
        out.append("</div>")
        parts.append("\n".join(out))
    cause = (d.get("cause") or "").strip()
    if cause:
        parts.append(f'<div><h2>Cause</h2>{cause}</div>')
    sol = (d.get("solution") or "").strip()
    if sol:
        parts.append(f'<div><h2>Solution</h2>{sol}</div>')
    parts.append(
        f'<div class="foot">Check Point SecureKnowledge {sk} &middot; '
        f'created {htmllib.escape(str(d.get("dateCreated", "")))} &middot; '
        f'last modified {htmllib.escape(str(d.get("lastModified", "")))} &middot; '
        f'archived {time.strftime("%Y-%m-%d")}</div></body></html>')
    return "\n".join(parts)


def safe_stem(sk: str, title: str) -> str:
    t = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", title or "")
    t = re.sub(r"\s+", " ", t).strip(" .-")
    if len(t) > 90:
        t = t[:90].rsplit(" ", 1)[0].strip(" .-")
    return f"{sk} - {t}" if t else sk


def markitdown_convert(html_path: str) -> str:
    from markitdown import MarkItDown
    md = getattr(_tls, "md", None)
    if md is None:
        md = MarkItDown(enable_plugins=False)
        _tls.md = md
    res = md.convert(html_path)
    for attr in ("markdown", "text_content", "content"):
        val = getattr(res, attr, None)
        if val:
            return val
    return str(res)


def html_to_pdf(html_path: str, pdf_path: str) -> bool:
    with PDF_SEM:
        for _ in (1, 2):
            prof = tempfile.mkdtemp(prefix="cpsk_print_")
            try:
                subprocess.run(
                    [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
                     "--no-default-browser-check", "--disable-extensions",
                     "--disable-background-networking", "--disable-sync",
                     "--disable-crash-reporter", "--no-sandbox",
                     f"--user-data-dir={prof}", "--no-pdf-header-footer",
                     "--virtual-time-budget=10000",
                     f"--print-to-pdf={pdf_path}",
                     "file://" + urllib.parse.quote(html_path)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=180, check=False)
            except Exception:
                pass
            finally:
                shutil.rmtree(prof, ignore_errors=True)
            if os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 2000:
                with open(pdf_path, "rb") as fh:
                    if fh.read(5) == b"%PDF-":
                        return True
            time.sleep(2)
    return False


# --------------------------------------------------------------- runner

class Runner:
    def __init__(self, args):
        self.a = args
        self.out = os.path.abspath(args.out)
        self.run_dir = os.path.join(self.out, ".run")
        self.tmp = os.path.join(self.run_dir, "tmp")
        os.makedirs(self.tmp, exist_ok=True)
        self.state_path = os.path.join(self.run_dir, "results.jsonl")
        self.results = {}
        self.done_ids = set()
        self.repair_ids = set()
        self._load_state()
        if getattr(args, "repair", False):
            self._select_repairs()
        self.cdp = ChromeCDP(chrome=getattr(args, "chrome", CHROME),
                             profile=getattr(args, "profile_dir", "") or "",
                             headless=not getattr(args, "headed", False),
                             keep_profile=bool(getattr(args, "profile_dir", "")))
        self.md_dir = os.path.join(self.out, getattr(args, "md_dir", "") or "")
        self.pdf_dir = os.path.join(self.out, getattr(args, "pdf_dir", "") or "")
        for d in (self.md_dir, self.pdf_dir):
            if d != self.out:
                os.makedirs(d, exist_ok=True)
        self.q: queue.Queue = queue.Queue(maxsize=200)
        self.processed = 0

    def _load_state(self):
        if not os.path.exists(self.state_path):
            return
        for line in open(self.state_path, encoding="utf-8"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            self.results[r["id"]] = r
            if r.get("result") in ("ok", "not_found", "login_required",
                                   "empty_content", "deleted"):
                self.done_ids.add(r["id"])
        ok = sum(1 for r in self.results.values() if r.get("result") == "ok")
        log(f"resume: {len(self.done_ids)} settled, {ok} complete")

    def _select_repairs(self):
        sel = []
        for sk, r in self.results.items():
            res = r.get("result")
            if res == "pdf_failed":
                sel.append(sk)
            elif res == "ok":
                md_ok = r.get("md") and os.path.exists(os.path.join(self.out, r["md"]))
                pdf_ok = r.get("pdf") and os.path.exists(os.path.join(self.out, r["pdf"]))
                if not (md_ok and pdf_ok):
                    sel.append(sk)
        self.done_ids -= set(sel)
        self.repair_ids = set(sel)
        log(f"repair mode: {len(sel)} SKs to rebuild")

    def record(self, row):
        with STATE_LOCK:
            self.results[row["id"]] = row
            self.done_ids.add(row["id"])
            with open(self.state_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def note_error(self, row):
        with STATE_LOCK:
            self.results[row["id"]] = row
            with open(self.state_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    # -- one SK
    def process(self, sk: str, status, text: str):
        url = SK_URL + sk
        t0 = time.time()
        row = {"id": sk, "url": url, "title": "", "products": "", "versions": "",
               "result": "", "md": "", "pdf": "", "note": ""}

        if status == 404 or status == 410:
            row["result"] = "not_found"
            self.record(row)
            log(f"{sk} 404")
            return
        if status != 200:
            row["result"] = "error"
            row["note"] = f"http {status}"
            self.note_error(row)
            log(f"{sk} HTTP {status}")
            return

        try:
            d = normalize_meta(json.loads(text)["pageProps"]["data"])
        except Exception as e:
            row["result"] = "error"
            row["note"] = "bad json: " + str(e)[:80]
            self.note_error(row)
            log(f"{sk} BAD JSON")
            return

        row["title"] = (d.get("title") or "").strip()
        row["products"] = str(d.get("products") or "").strip()
        row["versions"] = str(d.get("versions") or "").strip()

        if str(d.get("isDeleted")).lower() == "true":
            row["result"] = "deleted"
            row["note"] = "isDeleted=true"
            self.record(row)
            log(f"{sk} deleted")
            return

        sol = (d.get("solution") or "").strip()
        block = (d.get("solutionBlockReason") or "").strip()
        if block and not sol:
            row["result"] = "login_required"
            row["note"] = block
            self.record(row)
            log(f"{sk} login-wall ({block}) {row['title'][:44]}")
            return
        if not sol and not jlist(d.get("symptoms")) and not (d.get("cause") or "").strip():
            row["result"] = "empty_content"
            row["note"] = "no body"
            self.record(row)
            log(f"{sk} empty {row['title'][:44]}")
            return

        stem = safe_stem(sk, row["title"])
        html_path = os.path.join(self.tmp, sk + ".html")
        with open(html_path, "w", encoding="utf-8") as fh:
            fh.write(build_html(d, url))

        md_path = os.path.join(self.md_dir, stem + ".md")
        try:
            md_text = markitdown_convert(html_path)
            if len(md_text.strip()) < 40:
                raise ValueError("markdown too short")
            with open(md_path, "w", encoding="utf-8") as fh:
                fh.write(md_text)
            row["md"] = os.path.basename(md_path)
        except Exception as e:
            row["result"] = "error"
            row["note"] = "md: " + str(e)[:100]
            self.note_error(row)
            log(f"{sk} MD FAIL {e}")
            return

        pdf_path = os.path.join(self.pdf_dir, stem + ".pdf")
        if html_to_pdf(html_path, pdf_path):
            row["pdf"] = os.path.basename(pdf_path)
            row["result"] = "ok"
            self.record(row)
            log(f"{sk} ok {time.time()-t0:.1f}s {os.path.getsize(pdf_path)//1024}KB "
                f"{row['title'][:46]}")
        else:
            row["result"] = "pdf_failed"
            row["note"] = "chrome produced no pdf"
            self.record(row)
            log(f"{sk} PDF FAIL (md kept) {row['title'][:40]}")
        try:
            os.remove(html_path)
        except OSError:
            pass

    # -- producer / consumers
    def run(self, ids: list[str]):
        force = getattr(self.a, "force", False)
        todo = [i for i in ids if force or i not in self.done_ids]
        if self.a.limit:
            todo = todo[:self.a.limit]
        log(f"queue: {len(todo)} to fetch ({len(ids)} total, {len(self.done_ids)} settled)")
        if not todo:
            self.finalize()
            return

        self.cdp.start()
        t_start = time.time()
        total_for_eta = len(todo)

        def producer():
            chunk = self.a.batch
            interval = self.a.interval
            last = [0.0]
            ok_streak = [0]

            def pace(n):
                """Space requests out - the WAF rate rule trips on bursts.
                `interval` is seconds per request, applied per batch item."""
                span = interval * n
                jitter = random.uniform(-0.15, 0.15) * span
                wait = last[0] + span + jitter - time.time()
                if wait > 0:
                    time.sleep(wait)
                last[0] = time.time()

            i = 0
            while i < len(todo) and not STOP.is_set():
                batch = todo[i:i + chunk]
                pace(len(batch))
                i += chunk
                try:
                    rows = self.cdp.fetch_batch(batch)
                except Exception as e:
                    log(f"CDP fetch failed: {str(e)[:120]} - restarting")
                    try:
                        self.cdp.restart()
                    except Exception as e2:
                        log(f"CDP restart failed: {e2}")
                        time.sleep(30)
                    i -= len(batch)
                    continue

                blocked = [r for r in rows if r[1] == 403]
                if blocked:
                    interval = min(30.0, max(1.2, interval * 1.6))
                    log(f"WAF 403 on {len(blocked)}/{len(rows)} -> pause 300s, "
                        f"interval now {interval:.2f}s")
                    time.sleep(300)
                    try:
                        self.cdp.attach()
                    except Exception:
                        try:
                            self.cdp.restart()
                        except Exception:
                            pass
                    i -= chunk
                    continue

                ok_streak[0] += 1
                if ok_streak[0] % 40 == 0 and interval > 1.2:
                    interval = max(1.2, interval * 0.95)
                    log(f"rate: interval -> {interval:.2f}s")

                for sk, status, text in rows:
                    if sk in self.done_ids and not force:     # --force must also let re-fetched rows through
                        continue
                    self.q.put((sk, status, text))
            for _ in range(self.a.workers):
                self.q.put(None)

        def consumer():
            while not STOP.is_set():
                item = self.q.get()
                if item is None:
                    return
                sk, status, text = item
                try:
                    self.process(sk, status, text)
                except Exception as e:
                    log(f"consumer error {sk}: {str(e)[:120]}")
                with STATE_LOCK:
                    self.processed += 1
                    n = self.processed
                if n % 250 == 0:
                    el = time.time() - t_start
                    rate = n / el if el else 0
                    eta = (total_for_eta - n) / rate / 3600 if rate else 0
                    log(f"PROGRESS {n}/{total_for_eta} {rate*60:.1f}/min eta {eta:.1f}h")
                    if n % 1500 == 0:
                        self.finalize()

        pt = threading.Thread(target=producer, daemon=True)
        pt.start()
        with ThreadPoolExecutor(max_workers=self.a.workers) as ex:
            for _ in range(self.a.workers):
                ex.submit(consumer)
        pt.join()
        STOP.set()
        for _ in range(self.a.workers):
            self.q.put(None)
        self.cdp.stop()
        self.finalize()

    # -- outputs
    def finalize(self):
        rows = sorted(self.results.values(), key=lambda r: int(r["id"][2:]))
        cols = ["id", "title", "products", "versions", "result", "note", "md", "pdf", "url"]
        with open(os.path.join(self.out, "_index.csv"), "w", newline="",
                  encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow(r)

        def b(name):
            return [r for r in rows if r.get("result") == name]

        ok, login, missing = b("ok"), b("login_required"), b("not_found")
        empty, deleted, pdfbad, errs = b("empty_content"), b("deleted"), b("pdf_failed"), b("error")

        L = ["# Check Point SK — articles that could not be fetched automatically", "",
             f"Updated: {time.strftime('%Y-%m-%d %H:%M %Z')}",
             f"Processed: {len(rows)} / complete (.md + .pdf): {len(ok)}", "",
             f"- Login required: {len(login)}",
             f"- Not found (HTTP 404): {len(missing)}",
             f"- Empty content: {len(empty)}",
             f"- Deleted: {len(deleted)}",
             f"- PDF generation failed (.md saved): {len(pdfbad)}",
             f"- Fetch errors (safe to rerun): {len(errs)}", "",
             "> Login-required articles sit behind the SecureKnowledge login wall: anonymous access returns empty content, so they must be fetched with an account that has access.", ""]

        def table(title, items, note=False):
            if not items:
                return
            L.append(f"## {title}")
            L.append("")
            L.append("| SK | Title | Link |" + (" Note |" if note else ""))
            L.append("|---|---|---|" + ("---|" if note else ""))
            for r in items:
                t = (r.get("title") or "").replace("|", "\\|")[:90]
                line = f"| {r['id']} | {t} | {r['url']} |"
                L.append(line + (f" {r.get('note','')} |" if note else ""))
            L.append("")

        table("Login required (SecureKnowledge login wall)", login)
        table("Not found (HTTP 404)", missing)
        table("Empty content / no body", empty)
        table("Deleted (isDeleted)", deleted)
        table("PDF generation failed (.md exists)", pdfbad, True)
        table("Fetch errors (safe to rerun)", errs, True)

        with open(os.path.join(self.out, "TODO.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(L) + "\n")
        with open(os.path.join(self.run_dir, "summary.json"), "w") as fh:
            json.dump({"total": len(rows), "ok": len(ok), "login": len(login),
                       "not_found": len(missing), "empty": len(empty),
                       "deleted": len(deleted), "pdf_failed": len(pdfbad),
                       "error": len(errs),
                       "finished": time.strftime("%Y-%m-%d %H:%M:%S")},
                      fh, ensure_ascii=False, indent=2)
        log(f"FINALIZE total={len(rows)} ok={len(ok)} login={len(login)} "
            f"404={len(missing)} empty={len(empty)} deleted={len(deleted)} "
            f"pdffail={len(pdfbad)} err={len(errs)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--batch", type=int, default=12)
    ap.add_argument("--interval", type=float, default=2.0,
                    help="seconds between fetch batches (WAF pacing)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--ids-from", default="")
    ap.add_argument("--repair", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="re-fetch ids even if they are already settled")
    ap.add_argument("--md-dir", default="", help="subfolder for .md inside --out")
    ap.add_argument("--pdf-dir", default="", help="subdir for .pdf inside --out")
    ap.add_argument("--profile-dir", default="",
                    help="reuse this browser profile (keeps a logged-in session)")
    ap.add_argument("--chrome", default=CHROME, help="browser binary")
    ap.add_argument("--headed", dest="headed", action="store_true",
                    help="show the browser window instead of headless")
    a = ap.parse_args()

    out = os.path.abspath(a.out)
    os.makedirs(os.path.join(out, ".run"), exist_ok=True)
    if a.ids_from:
        ids = [l.strip() for l in open(a.ids_from) if l.strip()]
    else:
        ids = get_sk_ids(os.path.join(out, ".run", "sk_ids.txt"))

    r = Runner(a)
    if a.repair:
        ids = sorted(r.repair_ids, key=lambda s: int(s[2:]))
        log(f"repair queue: {len(ids)}")

    def bye(signum, frame):
        log(f"signal {signum}: stopping")
        STOP.set()
    signal.signal(signal.SIGINT, bye)
    signal.signal(signal.SIGTERM, bye)

    try:
        r.run(ids)
    finally:
        try:
            r.cdp.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
