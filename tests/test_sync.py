#!/usr/bin/env python3
"""P0 checks for hermes/scripts/sync.py using a fake archiver. Run: python3 tests/test_sync.py"""
import fcntl
import json
import os
import shlex
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYNC = os.path.join(ROOT, "hermes", "scripts", "sync.py")
FAKE = os.path.join(ROOT, "tests", "fake_archive.py")
FAKE_AUTH = os.path.join(ROOT, "tests", "fake_auth.py")
META = "# {sk}\n\n|  |  |\n| --- | --- |\n| SK ID | {sk} |\n| Last Modified | {d} |\n\n" + "body " * 60 + "\n"


class Env:
    def __init__(self, sitemap: dict, existing: dict, plan: dict | None = None, min_sitemap=3, batch=50):
        self.d = tempfile.mkdtemp(prefix="sk_test_")
        self.data = os.path.join(self.d, "data")
        for sub in ("Markdown", "PDF", ".run"):
            os.makedirs(os.path.join(self.data, sub))
        rows = []
        for sk, date in existing.items():
            md, pdf = f"{sk} - title {sk}.md", f"{sk} - title {sk}.pdf"
            open(os.path.join(self.data, "Markdown", md), "w").write(META.format(sk=sk, d=date))
            open(os.path.join(self.data, "PDF", pdf), "wb").write(b"%PDF" + b"x" * 2000)
            rows.append({"id": sk, "result": "ok", "title": f"title {sk}", "md": md, "pdf": pdf, "note": ""})
        open(os.path.join(self.data, ".run", "results.jsonl"), "w").write("".join(json.dumps(r) + "\n" for r in rows))
        urls = "".join(f"<url><loc>https://x/results/sk/{k}</loc><lastmod>{v}T00:00:00+03:00</lastmod></url>"
                       for k, v in sitemap.items())
        part = os.path.join(self.d, "part1.xml")
        open(part, "w").write(f"<urlset>{urls}</urlset>")
        self.index = os.path.join(self.d, "index.xml")
        open(self.index, "w").write(f"<sitemapindex><sitemap><loc>file://{part}</loc></sitemap></sitemapindex>")
        self.plan_path = os.path.join(self.d, "plan.json")
        self.set_plan(plan or {})
        self.min_sitemap, self.batch = min_sitemap, batch

    def set_plan(self, plan):
        json.dump(plan, open(self.plan_path, "w"))

    def run(self, *args, **extra):
        env = {"PATH": os.environ["PATH"], "SK_DATA_DIR": self.data, "SK_SITEMAP_INDEX": "file://" + self.index,
               "SK_MIN_SITEMAP": str(self.min_sitemap), "SK_ARCHIVE_CMD": shlex.join([sys.executable, FAKE]),
               "FAKE_PLAN": self.plan_path, "SK_BACKOFF": "0", "SK_BATCH": str(self.batch),
               "SK_AUTH_CMD": shlex.join([sys.executable, FAKE_AUTH]), **extra}
        p = subprocess.run([sys.executable, "-I", SYNC, *args], env=env, capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout + p.stderr

    def j(self, name, default=None):
        try:
            return json.load(open(os.path.join(self.data, ".run", name)))
        except OSError:
            return default

    def events(self):
        p = os.path.join(self.data, ".run", "events.jsonl")
        return [json.loads(l) for l in open(p)] if os.path.exists(p) else []

    def tree(self):
        return sorted((os.path.join(r, f), os.stat(os.path.join(r, f)).st_mtime_ns)
                      for r, _, fs in os.walk(self.data) for f in fs)

    def exists(self, sub, name):
        return os.path.exists(os.path.join(self.data, sub, name))


BASE_SM = {"sk100": "2026-06-01", "sk200": "2026-01-01", "sk300": "2026-12-01",
           "sk400": "2026-12-10", "sk500": "2026-12-10", "sk600": "2026-12-10"}
BASE_LOCAL = {"sk100": "2026-01-01", "sk200": "2026-01-01", "sk300": "2026-12-01"}


def test_dry_run_writes_nothing():
    e = Env(BASE_SM, BASE_LOCAL)
    before = e.tree()
    rc, out = e.run("--dry-run")
    assert rc == 0 and "New 3" in out and "Updated 1: sk100(2026-01-01->2026-06-01)" in out, out
    assert e.tree() == before, "dry-run modified files"


def test_mixed_run_and_recovery():
    e = Env(BASE_SM, BASE_LOCAL, {"sk100": "ok_retitled", "sk500": "login", "sk600": "e500"})
    rc, out = e.run()
    assert rc == 0, out
    assert not e.exists("Markdown", "sk100 - title sk100.md") and e.exists("Markdown", "sk100 - NEW title sk100.md"), "old file kept"
    assert not e.exists("PDF", "sk100 - title sk100.pdf")
    lm = e.j("lastmod.json")
    assert lm["sk100"] == "2026-06-01" and lm["sk400"] == "2026-12-10" and "sk600" not in lm
    f = e.j("failures.json")["items"]
    assert f["sk500"]["kind"] == "login_required" and f["sk500"]["next_retry"] is None and not f["sk500"]["parked"]
    assert f["sk600"]["kind"] == "http_5xx" and f["sk600"]["attempts"] == 1 and f["sk600"]["next_retry"]
    ev = [x for x in e.events() if x["sk_id"] == "sk600"]
    assert [x["attempt"] for x in ev] == [1, 2, 3] and {x["kind"] for x in ev} == {"http_5xx"}, ev
    assert "Needs login (1)" in out and "http_5xx" in out and "⚠" not in out, out
    assert open(os.path.join(e.data, ".run", "last_report.md")).read().count("Needs login") == 1
    # next week: sk600 recovers; the login-gated sk500 must not be retried automatically
    items = e.j("failures.json")
    items["items"]["sk600"]["next_retry"] = "2000-01-01T00:00:00"
    json.dump(items, open(os.path.join(e.data, ".run", "failures.json"), "w"))
    e.set_plan({"sk600": "ok"})
    rc, out = e.run()
    ids = open(os.path.join(e.data, ".run", "sync_ids.txt")).read().split()
    assert rc == 0 and ids == ["sk600"], (ids, out)
    assert "recovered 1" in out and "sk600" not in e.j("failures.json")["items"] and "sk500" in e.j("failures.json")["items"]


def test_transient_failure_gets_parked_after_4_weeks():
    e = Env(BASE_SM, BASE_LOCAL, {"sk600": "e403"}, batch=50)
    for week in range(4):
        e.run()
        d = e.j("failures.json")
        d["items"]["sk600"]["next_retry"] = "2000-01-01T00:00:00" if not d["items"]["sk600"]["parked"] else None
        json.dump(d, open(os.path.join(e.data, ".run", "failures.json"), "w"))
    f = e.j("failures.json")["items"]["sk600"]
    assert f["attempts"] == 4 and f["parked"] and f["next_retry"] is None, f


def test_not_found_parked_after_two():
    e = Env(BASE_SM, BASE_LOCAL, {"sk600": "not_found"})
    e.run()
    d = e.j("failures.json")
    assert not d["items"]["sk600"]["parked"]
    d["items"]["sk600"]["next_retry"] = "2000-01-01T00:00:00"
    json.dump(d, open(os.path.join(e.data, ".run", "failures.json"), "w"))
    e.run()
    assert e.j("failures.json")["items"]["sk600"]["parked"]


def test_circuit_breaker():
    sm = {**BASE_LOCAL, **{f"sk9{n:02d}": "2026-12-10" for n in range(24)}}
    e = Env(sm, BASE_LOCAL, {f"sk9{n:02d}": "e403" for n in range(24)}, batch=12)
    rc, out = e.run()
    assert rc == 2 and out.startswith("⚠ WAF blocked") and "12 not processed" in out, out
    log = open(os.path.join(e.data, ".run", "archive.log")).read()
    assert log.count("ids exit=") == 1, "archiver kept running after breaker tripped"
    assert any("circuit breaker" in x.get("message", "") for x in e.events())


def test_verify_detects_missing_pdf():
    e = Env({k: v for k, v in BASE_SM.items() if k in BASE_LOCAL}, BASE_LOCAL)
    os.remove(os.path.join(e.data, "PDF", "sk200 - title sk200.pdf"))
    rc, out = e.run()
    assert "⚠ verify" in out, out
    assert any(x["kind"] == "md_pdf_mismatch" and x["sk_id"] == "sk200" for x in e.events())
    assert e.j("failures.json")["items"]["sk200"]["kind"] == "md_pdf_mismatch"


def test_truncated_sitemap_refused():
    e = Env(BASE_SM, BASE_LOCAL, min_sitemap=1000)
    rc, out = e.run()
    assert rc == 2 and "refusing to act" in out and any(x["kind"] == "sitemap_too_small" for x in e.events())
    assert not os.path.exists(os.path.join(e.data, ".run", "archive.log"))


def test_second_instance_is_locked_out():
    e = Env(BASE_SM, BASE_LOCAL)
    with open(os.path.join(e.data, ".run", "fetch.lock"), "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        rc, out = e.run()
    assert rc == 75, (rc, out)


def test_explicit_ids_validated():
    e = Env(BASE_SM, BASE_LOCAL)
    rc, out = e.run("--ids", "sk1;rm -rf /")
    assert rc == 2 and "Invalid" in out


def _with_login_pending(*ids):
    e = Env(BASE_SM, BASE_LOCAL)
    with open(os.path.join(e.data, ".run", "results.jsonl"), "a") as fh:
        for i in ids:
            fh.write(json.dumps({"id": i, "result": "login_required", "note": "anonymous", "md": "", "pdf": ""}) + "\n")
    return e


def test_login_mode_fetches_pending_and_clears_failure():
    e = _with_login_pending("sk700", "sk701")
    rc, out = e.run("--login")
    assert rc == 0, out
    assert e.exists("Markdown", "sk700 - title sk700.md") and e.exists("PDF", "sk701 - title sk701.pdf")
    assert "sk700" not in e.j("failures.json")["items"] and "sk701" not in e.j("failures.json")["items"]


def test_login_mode_session_expired_keeps_pending_and_says_so():
    e = _with_login_pending("sk700")
    rc, out = e.run("--login", FAKE_AUTH="expired")
    assert rc == 0 and "Login session expired" in out and "sk_login.sh" in out, out
    f = e.j("failures.json")["items"]["sk700"]
    assert f["kind"] == "login_required" and f["attempts"] == 0, f          # nothing was attempted: do not burn retries
    assert any(x["kind"] == "session_expired" for x in e.events())
    assert not e.exists("Markdown", "sk700 - title sk700.md")


def test_public_fetch_of_known_login_sk_says_login_required_without_retrying():
    e = _with_login_pending("sk700")
    e.set_plan({"sk700": "skip"})                                       # real archiver writes no row for it
    rc, out = e.run("--ids", "sk700")
    assert rc == 0, out
    assert e.j("failures.json")["items"]["sk700"]["kind"] == "login_required"
    assert not any(x["kind"] == "no_result" for x in e.events()), e.events()


def test_case_only_retitle_never_deletes_the_new_file():
    e = Env(BASE_SM, BASE_LOCAL, plan={"sk100": "ok_recased"})
    rc, out = e.run()
    assert rc == 0, out
    names = [n.casefold() for n in os.listdir(os.path.join(e.data, "Markdown")) + os.listdir(os.path.join(e.data, "PDF"))]
    assert "sk100 - title sk100.md" in names and "sk100 - title sk100.pdf" in names, names   # case kept by the FS is irrelevant
    assert not any(x["kind"] == "md_pdf_mismatch" for x in e.events()), e.events()


def test_login_mode_explicit_ids_validated():
    rc, out = _with_login_pending("sk700").run("--login", "--ids", "sk1;rm")
    assert rc == 2 and "Invalid" in out


def test_existing_archive_without_results_is_adopted_not_refetched():
    e = Env(BASE_SM, BASE_LOCAL)
    os.remove(os.path.join(e.data, ".run", "results.jsonl"))          # fresh install pointed at an existing md/pdf folder
    rc, out = e.run("--dry-run")
    assert rc == 0 and "New 3" in out and "Updated 1" in out and "Adopted 3 existing" in out, out     # sk400/500/600 new, sk100 updated
    assert not os.path.exists(os.path.join(e.data, ".run", "results.jsonl")), "dry-run must not write"
    rc, out = e.run("--limit", "1")
    assert rc == 0, out
    adopted = [json.loads(l) for l in open(os.path.join(e.data, ".run", "results.jsonl"))]
    assert {r["id"] for r in adopted} >= {"sk100", "sk200", "sk300"}, adopted


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("PASS", name)
            except Exception as ex:  # noqa: BLE001
                fails += 1
                print("FAIL", name, "-", repr(ex)[:600])
    sys.exit(1 if fails else 0)
