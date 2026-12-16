#!/usr/bin/env python3
"""
Hermes-side Check Point SK sync (replaces cpsk_weekly.py).

Plan  = new ids + ids whose sitemap <lastmod> is newer than the local copy
        + failed ids that are due for a retry (login_required is never auto-retried).
Fetch = cpsk_archive.py in chunks; a WAF-403 storm aborts the run (circuit breaker).
Track = .run/events.jsonl (append-only), .run/failures.json (open failures),
        .run/lastmod.json, .run/last_report.md.   Contract: PLAN.md section 2.
Verify= md/pdf/results consistency after every run.

  SK_DATA_DIR=<dir> sync.py [--dry-run] [--ids sk1,sk2] [--limit N]

--dry-run writes nothing. Exit: 0 ok, 2 aborted (sitemap/breaker), 75 another run holds the lock.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.abspath(os.environ["SK_DATA_DIR"])
RUN = os.path.join(DATA, ".run")
MD, PDF = os.path.join(DATA, "Markdown"), os.path.join(DATA, "PDF")
RESULTS = os.path.join(RUN, "results.jsonl")
EVENTS = os.path.join(RUN, "events.jsonl")
FAILS = os.path.join(RUN, "failures.json")
LASTMOD = os.path.join(RUN, "lastmod.json")
REPORT = os.path.join(RUN, "last_report.md")

SITEMAP_INDEX = os.environ.get("SK_SITEMAP_INDEX",
                               "https://support.checkpoint.com/sitemaps/secureknowledge-sitemap-index.xml")
MIN_SITEMAP = int(os.environ.get("SK_MIN_SITEMAP", "1000"))      # refuse to act on a truncated sitemap
ARCHIVE = shlex.split(os.environ.get("SK_ARCHIVE_CMD", "")) or [sys.executable, os.path.join(HERE, "cpsk_archive.py")]
AUTH = shlex.split(os.environ.get("SK_AUTH_CMD", "")) or [sys.executable, os.path.join(HERE, "auth_fetch.py")]
EXPIRED_RC = 3                                                   # auth_fetch.py: no logged-in window / session expired
BATCH = int(os.environ.get("SK_BATCH", "50"))                    # chunk size = breaker window
WORKERS = os.environ.get("SK_WORKERS", "3")
INTERVAL = os.environ.get("SK_INTERVAL", "3.0")
BACKOFF = float(os.environ.get("SK_BACKOFF", "30"))              # in-run retry: 30s, 120s
IN_RUN_RETRIES = int(os.environ.get("SK_IN_RUN_RETRIES", "2"))
ARCHIVE_TIMEOUT = int(os.environ.get("SK_ARCHIVE_TIMEOUT", "21600"))
RETRY_DAYS = 7
BREAKER_RATIO, BREAKER_MIN = 0.2, 10
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"

TERMINAL = {"not_found": 2, "empty_content": 2, "deleted": 1, "login_required": 0}  # kind -> max attempts (0 = never auto)
MAX_ATTEMPTS = 4                                                  # transient kinds: weekly, then parked

RUN_ID = time.strftime("%Y%m%dT%H%M%S")
DRY = False
SESSION_EXPIRED = False


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def later(days: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + days * 86400))


def event(sk_id: str, stage: str, kind: str, **kw) -> None:
    if DRY:
        return
    row = {"ts": now(), "run_id": RUN_ID, "sk_id": sk_id, "stage": stage, "kind": kind}
    row.update({k: (str(v)[:500] if k == "message" else v) for k, v in kw.items()})
    with open(EVENTS, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def jload(path: str, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def jsave(path: str, obj) -> None:
    if DRY:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- sitemap
def http_text(url: str, tries: int = 4) -> str:
    err: Exception | None = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001 - any network error is retried then reported
            err = e
            time.sleep(min(BACKOFF, 15) * (i + 1))
    raise RuntimeError(f"{url}: {err}")


def sitemap() -> dict[str, str]:
    """{sk id: lastmod 'YYYY-MM-DD' or ''}. Raises RuntimeError on any fetch problem."""
    out: dict[str, str] = {}
    for part in re.findall(r"<loc>([^<]+)</loc>", http_text(SITEMAP_INDEX)):
        for u in re.finditer(r"<url>(.*?)</url>", http_text(part), re.S):
            m = re.search(r"/results/sk/(sk\d+)</loc>", u.group(1))
            if m:
                lm = re.search(r"<lastmod>(\d{4}-\d\d-\d\d)", u.group(1))
                out[m.group(1)] = lm.group(1) if lm else ""
    return out


# ---------------------------------------------------------------- local state
def load_results() -> dict[str, dict]:
    last: dict[str, dict] = {}
    if os.path.exists(RESULTS):
        for line in open(RESULTS, encoding="utf-8"):
            try:
                r = json.loads(line)
                last[r["id"]] = r
            except (ValueError, KeyError):
                continue
    return last


def adopt_existing(res: dict[str, dict]) -> int:
    """Folder with md+pdf pairs but no results.jsonl rows (fresh install on an existing archive): adopt them as ok, so the
    first sync fetches only what is really missing. Writes results.jsonl (not in --dry-run). Returns the number adopted."""
    if not (os.path.isdir(MD) and os.path.isdir(PDF)):
        return 0
    pdfs = {f[:-4].casefold(): f for f in os.listdir(PDF) if f.endswith(".pdf")}
    rows = []
    for f in sorted(os.listdir(MD)):
        m = re.match(r"(sk\d+) - ", f)
        if f.endswith(".md") and m and m[1] not in res and f[:-3].casefold() in pdfs:
            rows.append({"id": m[1], "title": f[len(m[0]):-3], "result": "ok", "md": f, "pdf": pdfs[f[:-3].casefold()],
                         "note": "adopted"})
    for r in rows:
        res[r["id"]] = r
    if rows and not DRY:
        os.makedirs(RUN, exist_ok=True)
        with open(RESULTS, "a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    return len(rows)


def md_date(row: dict) -> str:
    """'Last Modified' from the md metadata table ('' if unavailable)."""
    try:
        with open(os.path.join(MD, row["md"]), encoding="utf-8") as fh:
            m = re.search(r"\| Last Modified \| (\d{4}-\d\d-\d\d)", fh.read(2000))
        return m.group(1) if m else ""
    except (OSError, KeyError):
        return ""


def classify(r: dict | None) -> str | None:
    """None = success, else failure kind (PLAN.md section 2)."""
    if r is None:
        return "no_result"
    res, note = r.get("result"), (r.get("note") or "")
    if res == "ok":
        return None
    if res in ("not_found", "login_required", "deleted", "empty_content", "pdf_failed"):
        return res
    if res == "still_gated":                                     # authenticated fetch returned an empty article
        return "empty_content"
    m = re.match(r"http (\d+)", note)
    if m:
        c = int(m.group(1))
        return "waf_403" if c == 403 else "http_5xx" if c >= 500 else "http_error"
    if note.startswith("bad json"):
        return "parse_error"
    if note.startswith("md:"):
        return "md_failed"
    if "timeout" in note.lower() or "timed out" in note.lower():
        return "timeout"
    return "unknown_error"


# ---------------------------------------------------------------- verify
def verify(res: dict[str, dict]) -> tuple[dict, list[tuple[str, str, str]]]:
    """Consistency of results.jsonl vs Markdown/PDF. Returns (counts, [(sk_id, kind, message)])."""
    # casefolded: macOS keeps the ORIGINAL case when a re-fetch differs only by case, and Foo.md == foo.md there
    md_files = {f.casefold() for f in os.listdir(MD) if f.endswith(".md")} if os.path.isdir(MD) else set()
    pdf_files = {f.casefold() for f in os.listdir(PDF) if f.endswith(".pdf")} if os.path.isdir(PDF) else set()
    ok = {i: r for i, r in res.items() if r.get("result") == "ok"}
    issues: list[tuple[str, str, str]] = []
    used_md, used_pdf = set(), set()
    for i, r in ok.items():
        md, pdf = r.get("md", ""), r.get("pdf", "")
        if md.casefold() not in md_files:
            issues.append((i, "md_pdf_mismatch", f"md missing: {md}"))
        elif pdf.casefold() not in pdf_files:
            issues.append((i, "md_pdf_mismatch", f"pdf missing: {pdf}"))
        else:
            used_md.add(md.casefold()), used_pdf.add(pdf.casefold())
            if os.path.getsize(os.path.join(MD, md)) < 200 or os.path.getsize(os.path.join(PDF, pdf)) < 1000:
                issues.append((i, "file_too_small", f"{md} / {pdf}"))
            elif "| SK ID |" not in open(os.path.join(MD, md), encoding="utf-8", errors="replace").read(1500):
                issues.append((i, "missing_metadata", md))
    for f in sorted(md_files - used_md) + sorted(pdf_files - used_pdf):   # orphans: report only
        m = re.match(r"(sk\d+) - ", f)
        issues.append((m.group(1) if m else "", "orphan_file", f))
    counts = {"md": len(md_files), "pdf": len(pdf_files), "ok": len(ok)}
    if not counts["md"] == counts["pdf"] == counts["ok"]:
        issues.append(("", "md_pdf_mismatch", f"counts md={counts['md']} pdf={counts['pdf']} ok={counts['ok']}"))
    return counts, issues


# ---------------------------------------------------------------- failures
def record_failure(fails: dict, sk: str, kind: str, note: str = "") -> None:
    f = fails.get(sk) or {"sk_id": sk, "first_seen": now(), "attempts": 0}
    f.update(kind=kind, last_seen=now(), note=note[:200])
    f["attempts"] += 1
    limit = TERMINAL.get(kind, MAX_ATTEMPTS)
    never = kind == "login_required"
    f["parked"] = (not never) and f["attempts"] >= (limit or MAX_ATTEMPTS)
    f["next_retry"] = None if (never or f["parked"]) else later(RETRY_DAYS)
    fails[sk] = f


def seed_failures(res: dict, fails: dict) -> None:
    """First run: adopt failures the old archiver left in results.jsonl (due immediately)."""
    for sk, r in res.items():
        if r.get("result") != "ok" and sk not in fails:
            kind = classify(r) or "unknown_error"
            fails[sk] = {"sk_id": sk, "kind": kind, "first_seen": now(), "last_seen": now(), "attempts": 0,
                         "next_retry": None if kind == "login_required" else now(),
                         "parked": kind == "deleted", "note": (r.get("note") or "")[:200]}


# ---------------------------------------------------------------- fetch
def run_archive(ids: list[str], login: bool = False) -> dict[str, dict]:
    """Run the archiver on ids; return the result rows it appended."""
    offset = os.path.getsize(RESULTS) if os.path.exists(RESULTS) else 0
    ids_file = os.path.join(RUN, "sync_ids.txt")
    with open(ids_file, "w", encoding="utf-8") as fh:
        fh.write("\n".join(ids) + "\n")
    cmd = ARCHIVE + ["--out", DATA, "--ids-from", ids_file, "--md-dir", "Markdown", "--pdf-dir", "PDF",
                     "--force", "--workers", WORKERS, "--batch", "5", "--interval", INTERVAL]
    if login:
        cmd = AUTH + ["--out", DATA, "--ids-from", ids_file, "--md-dir", "Markdown", "--pdf-dir", "PDF",
                      "--batch", "5", "--interval", INTERVAL]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=ARCHIVE_TIMEOUT)
        with open(os.path.join(RUN, "archive.log"), "a", encoding="utf-8") as fh:
            fh.write(f"===== {now()} {len(ids)} ids exit={p.returncode} =====\n{p.stdout[-3000:]}\n{p.stderr[-1500:]}\n")
        global SESSION_EXPIRED
        if login and p.returncode == EXPIRED_RC:
            SESSION_EXPIRED = True
            event("", "login", "session_expired", message="no logged-in browser window or token expired; run sk_login.sh")
        elif p.returncode != 0:
            event("", "fetch", "chrome_crash", message=f"archiver exit {p.returncode}: {p.stderr[-300:]}")
    except subprocess.TimeoutExpired:
        event("", "fetch", "timeout", message=f"archiver timeout {ARCHIVE_TIMEOUT}s for {len(ids)} ids")
    rows: dict[str, dict] = {}
    if not os.path.exists(RESULTS):                              # archiver died before its first result
        return rows
    with open(RESULTS, encoding="utf-8") as fh:
        fh.seek(offset)
        for line in fh:
            try:
                r = json.loads(line)
                rows[r["id"]] = r
            except (ValueError, KeyError):
                continue
    return rows


def log_failures(chunk: list[str], rows: dict, kinds: dict, attempt: int) -> None:
    for i in chunk:
        k = kinds[i]
        if k:
            stage = "convert" if k in ("pdf_failed", "md_failed", "parse_error", "empty_content") else "fetch"
            event(i, stage, k, attempt=attempt, message=(rows.get(i) or {}).get("note", ""))


def fetch(ids: list[str]) -> tuple[dict[str, dict | None], bool, int]:
    """Chunked fetch with in-run retry and circuit breaker -> (final rows, aborted, not_attempted)."""
    final: dict[str, dict | None] = {}
    for n in range(0, len(ids), BATCH):
        chunk = ids[n:n + BATCH]
        rows = run_archive(chunk)
        kinds = {i: classify(rows.get(i)) for i in chunk}
        log_failures(chunk, rows, kinds, 1)
        blocked = sum(1 for k in kinds.values() if k == "waf_403")
        if len(chunk) >= BREAKER_MIN and blocked / len(chunk) > BREAKER_RATIO:
            for i in chunk:
                final[i] = rows.get(i)
            event("", "fetch", "waf_403", message=f"circuit breaker: {blocked}/{len(chunk)} blocked, run aborted")
            return final, True, len(ids) - n - len(chunk)
        for r in range(IN_RUN_RETRIES):
            bad = [i for i in chunk if kinds[i] not in (None, "not_found", "login_required", "deleted", "empty_content")]
            if not bad:
                break
            time.sleep(BACKOFF * 4 ** r)
            rows.update(run_archive(bad))
            kinds.update({i: classify(rows.get(i)) for i in bad})
            log_failures(bad, rows, kinds, r + 2)
        for i in chunk:
            final[i] = rows.get(i)
    return final, False, 0


# ---------------------------------------------------------------- main
def notify_api(ids: list[str]) -> None:
    url = os.environ.get("SK_API_URL")
    if not url or not ids:
        return
    time.sleep(11)                                               # the indexer skips files younger than 10 s
    try:
        req = urllib.request.Request(url.rstrip("/") + "/reindex", data=json.dumps({"ids": ids}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + os.environ.get("SK_API_TOKEN", "")})
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:  # noqa: BLE001 - best effort; the container also scans periodically
        event("", "index", "reindex_notify_failed", message=str(e))


def main() -> int:
    global DRY
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ids", default="", help="comma list: fetch exactly these (skips the sitemap)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--login", action="store_true",
                    help="fetch login-walled SKs through the logged-in browser window (ids default: all login_required)")
    a = ap.parse_args()
    DRY = a.dry_run
    if not DRY:
        os.makedirs(RUN, exist_ok=True)
        lock = open(os.path.join(RUN, "fetch.lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("Another sync is already running (fetch.lock); skipping this run.")
            return 75

    res, lm, fails = load_results(), jload(LASTMOD, {}), jload(FAILS, {}).get("items", {})
    adopted = adopt_existing(res)
    if adopted:
        print(f"Adopted {adopted} existing files (no results.jsonl rows)")
    seed_failures(res, fails)

    sm: dict[str, str] = {}
    if a.login:
        new, updated = [], []
        retry = [i.strip() for i in a.ids.split(",") if i.strip()] or sorted(i for i, f in fails.items() if f["kind"] == "login_required")
        if any(not re.fullmatch(r"sk\d+", i) for i in retry):
            print("Invalid SK ID")
            return 2
    elif a.ids:
        new, updated, retry = [], [], [i.strip() for i in a.ids.split(",") if i.strip()]
        for i in retry:
            if not re.fullmatch(r"sk\d+", i):
                print(f"Invalid SK ID: {i}")
                return 2
    else:
        try:
            sm = sitemap()
        except RuntimeError as e:
            event("", "sitemap", "sitemap_http_error", message=e)
            write_report([f"⚠ Could not fetch the sitemap; nothing was done: {str(e)[:200]}"], aborted=True)
            return 2
        if len(sm) < MIN_SITEMAP:
            event("", "sitemap", "sitemap_too_small", message=f"{len(sm)} ids < {MIN_SITEMAP}")
            write_report([f"⚠ Sitemap has only {len(sm)} entries; refusing to act"], aborted=True)
            return 2
        new = sorted((i for i in sm if i not in res), key=lambda s: int(s[2:]))
        updated = []
        for i, d in sm.items():
            r = res.get(i)
            if r and r.get("result") == "ok" and d:
                local = lm.get(i) or md_date(r)
                if local and d > local:
                    updated.append((i, local, d))
        updated.sort(key=lambda t: int(t[0][2:]))
        due = now()
        retry = [i for i, f in fails.items()
                 if not f["parked"] and f.get("next_retry") and f["next_retry"] <= due
                 and i in sm and i not in new and i not in {u[0] for u in updated}]
    todo = new + [u[0] for u in updated] + retry
    if a.limit:
        todo = todo[:a.limit]
    pending_login = sorted(i for i, f in fails.items() if f["kind"] == "login_required")
    counts, issues = verify(res)

    if DRY:
        print(f"sitemap={len(sm)} local_ok={counts['ok']} md={counts['md']} pdf={counts['pdf']}")
        print(f"New {len(new)}: {', '.join(new[:20])}")
        print(f"Updated {len(updated)}: " + ", ".join(f"{i}({l}->{d})" for i, l, d in updated[:30]))
        print(f"Retry {len(retry)}: {', '.join(retry[:20])}")
        print(f"Login pending {len(pending_login)}: {', '.join(pending_login[:20])}")
        by: dict[str, int] = {}
        for _, k, _ in issues:
            by[k] = by.get(k, 0) + 1
        print(f"verify: {by or 'no issues'}")
        return 0

    old_files = {i: (res[i].get("md"), res[i].get("pdf")) for i in todo if i in res}
    final, aborted, skipped = ({}, False, 0)
    if todo and a.login:
        rows = run_archive(todo, login=True)
        final = {i: rows.get(i) for i in todo if rows.get(i) or not SESSION_EXPIRED}
    elif todo:
        # the public archiver silently skips SKs it already knows are login-walled: report them as such, don't retry
        gated = [i for i in todo if fails.get(i, {}).get("kind") == "login_required"]
        final = {i: {"id": i, "result": "login_required", "note": "known login-walled; use --login"} for i in gated}
        rest = [i for i in todo if i not in final]
        if rest:
            got, aborted, skipped = fetch(rest)
            final.update(got)

    recovered, ok_ids, removed_old = [], [], []
    for i, r in final.items():
        kind = classify(r)
        if kind is None:
            ok_ids.append(i)
            if sm.get(i):
                lm[i] = sm[i]
            if i in fails:
                recovered.append(i)
                del fails[i]
            for old, new_name, folder in ((old_files.get(i, ("", ""))[0], r.get("md"), MD),
                                          (old_files.get(i, ("", ""))[1], r.get("pdf"), PDF)):
                # casefold: on macOS 'Foo.md' and 'foo.md' are one file, removing the 'old' name would delete the new one
                if old and old.casefold() != (new_name or "").casefold() and os.path.exists(os.path.join(folder, old)):
                    os.remove(os.path.join(folder, old))
                    removed_old.append(old)
        else:
            record_failure(fails, i, kind, (r or {}).get("note", ""))

    res = load_results()
    counts, issues = verify(res)
    still_bad = {sk for sk, _, _ in issues}
    for i in [i for i, f in fails.items() if f["kind"] in ("md_pdf_mismatch", "file_too_small", "missing_metadata") and i not in still_bad]:
        del fails[i]                                              # verify no longer complains: the failure resolved itself
    cap: dict[str, int] = {}
    for sk, kind, msg in issues:
        cap[kind] = cap.get(kind, 0) + 1
        if cap[kind] <= 20:
            event(sk, "verify", kind, message=msg)
        if sk and kind != "orphan_file":
            record_failure(fails, sk, kind, msg)

    jsave(LASTMOD, lm)
    jsave(FAILS, {"updated": now(), "items": fails})
    if ok_ids:
        for script in ("cpsk_finalize.py", "cpsk_organize.py"):
            subprocess.run([sys.executable, os.path.join(HERE, script)], capture_output=True, timeout=1800)
        notify_api(ok_ids)

    lines = [f"Checked: sitemap {len(sm)}, new {len(new)}, updated {len(updated)}, retry {len(retry)}"]
    lines.append(f"Succeeded {len(ok_ids)} (md + pdf written); recovered {len(recovered)}")
    if removed_old:
        lines.append(f"Title changed: removed {len(removed_old)} old file(s)")
    open_f = [f for f in fails.values() if not f["parked"] and f["kind"] != "login_required"]
    parked = [f for f in fails.values() if f["parked"]]
    login = [f["sk_id"] for f in fails.values() if f["kind"] == "login_required"]
    if SESSION_EXPIRED:
        lines.insert(0, f"⚠ Login session expired or no login window: run sk_login.sh and sign in again; {len(todo) - len(final)} not fetched")
    if aborted:
        lines.insert(0, f"⚠ WAF blocked: circuit breaker tripped, {skipped} not processed")
    if open_f:
        by_kind: dict[str, list[str]] = {}
        for f in open_f:
            by_kind.setdefault(f["kind"], []).append(f["sk_id"])
        lines.append("Open failures (retried next week): " + "; ".join(f"{k} {len(v)} ({', '.join(v[:5])})" for k, v in by_kind.items()))
    if parked:
        lines.append(f"Gave up retrying (parked) {len(parked)}: {', '.join(f['sk_id'] for f in parked[:10])}")
    if login:
        lines.append(f"Needs login ({len(login)}): {', '.join(login[:10])}")
    bad = [x for x in issues if x[1] != "orphan_file"]
    if bad:
        lines.insert(0 if not aborted else 1, f"⚠ verify found {len(bad)} issue(s) (see events.jsonl)")
    lines.append(f"verify: md {counts['md']} / pdf {counts['pdf']} / ok {counts['ok']}")
    write_report(lines, aborted=aborted)
    return 2 if aborted else 0


def write_report(lines: list[str], aborted: bool = False) -> None:
    text = "\n".join(lines)
    if not DRY:
        with open(REPORT, "w", encoding="utf-8") as fh:
            fh.write(f"# SK sync report {now()}\n\n" + "\n\n".join(f"- {l}" for l in lines) + "\n")
    print(text)


if __name__ == "__main__":
    sys.exit(main())
