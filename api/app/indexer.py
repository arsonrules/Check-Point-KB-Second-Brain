"""SQLite FTS5 index over the SK markdown files (read-only data dir -> private index.db)."""
from __future__ import annotations

import os
import re
import sqlite3
import time

SCHEMA_VERSION = "2"
SETTLE_SECONDS = 10          # skip files written <10s ago: the archiver writes in place, not via rename
CHUNK_CHARS = 3200           # ~800 tokens
SKREF = re.compile(r"\bsk\d{3,}\b", re.I)
FNAME = re.compile(r"^(sk\d+) - ")
META_KEYS = {"SK ID": "sk_id", "Products": "products", "Versions": "versions", "Operating System": "os",
             "Category": "category", "Status": "status", "Created": "created",
             "Last Modified": "last_modified", "Source": "source"}

DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS docs(
  sk_id TEXT PRIMARY KEY, title TEXT, products TEXT, versions TEXT, os TEXT, category TEXT,
  status TEXT, created TEXT, last_modified TEXT, source TEXT,
  md_file TEXT, pdf_file TEXT, mtime_ns INTEGER, size INTEGER);
CREATE INDEX IF NOT EXISTS docs_lm ON docs(last_modified);
CREATE TABLE IF NOT EXISTS links(src TEXT, dst TEXT, PRIMARY KEY(src, dst)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS links_dst ON links(dst);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
  sk_id UNINDEXED, section UNINDEXED, header, body,
  tokenize="porter unicode61 remove_diacritics 2 tokenchars '_'");
"""


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    return db


def init(db: sqlite3.Connection) -> None:
    row = None
    try:
        row = db.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
    except sqlite3.OperationalError:
        pass
    if row is None or row["v"] != SCHEMA_VERSION:       # schema change => rebuild from scratch
        for t in ("chunks", "docs", "links", "meta"):
            db.execute(f"DROP TABLE IF EXISTS {t}")
    db.executescript(DDL)
    db.execute("INSERT OR REPLACE INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))
    db.commit()


def parse_md(text: str) -> tuple[str, dict, list[tuple[str, str]]]:
    """-> (title, metadata, [(section, text)]) ; sections split on '## ', long ones on paragraphs."""
    lines = text.splitlines()
    title = ""
    if lines and lines[0].startswith("# "):
        title = re.sub(r"\\([_*#`])", r"\1", re.sub(r"^#\s*sk\d+\s*[—-]\s*", "", lines[0]).strip())
    meta: dict[str, str] = {}
    for ln in lines[:40]:
        m = re.match(r"\|\s*([^|]+?)\s*\|\s*(.*?)\s*\|\s*$", ln)
        if m and m.group(1) in META_KEYS:
            meta[META_KEYS[m.group(1)]] = m.group(2).strip().strip("<>")
    sections: list[tuple[str, list[str]]] = [("Intro", [])]
    for ln in lines:
        if ln.startswith("## "):
            sections.append((ln[3:].strip(), []))
        elif not (ln.startswith("|") and len(sections) == 1):      # drop the metadata table itself
            sections[-1][1].append(ln)
    chunks: list[tuple[str, str]] = []
    for name, body in sections:
        t = "\n".join(body).strip()
        if not t or (name == "Intro" and t.startswith("# ") and len(t) < 5):
            continue
        cur = ""
        for para in re.split(r"\n\s*\n", t):
            if cur and len(cur) + len(para) > CHUNK_CHARS:
                chunks.append((name, cur))
                cur = ""
            cur = f"{cur}\n\n{para}" if cur else para
        if cur:
            chunks.append((name, cur))
    return title, meta, chunks


def scan(db: sqlite3.Connection, data_dir: str) -> dict:
    """Incrementally sync the index with <data>/Markdown and <data>/PDF. Returns counts."""
    md_dir, pdf_dir = os.path.join(data_dir, "Markdown"), os.path.join(data_dir, "PDF")
    t0, cutoff = time.time(), time.time() - SETTLE_SECONDS
    files: dict[str, tuple[str, int, int]] = {}                        # sk -> (name, mtime_ns, size), newest wins
    if os.path.isdir(md_dir):
        with os.scandir(md_dir) as it:
            for e in it:
                m = FNAME.match(e.name)
                if m and e.name.endswith(".md"):
                    st = e.stat()
                    if m.group(1) not in files or st.st_mtime_ns > files[m.group(1)][1]:
                        files[m.group(1)] = (e.name, st.st_mtime_ns, st.st_size)
    pdfs: dict[str, str] = {}
    if os.path.isdir(pdf_dir):
        with os.scandir(pdf_dir) as it:
            for e in it:
                m = FNAME.match(e.name)
                if m and e.name.endswith(".pdf"):
                    pdfs[m.group(1)] = e.name
    known = {r["sk_id"]: (r["md_file"], r["mtime_ns"], r["size"]) for r in db.execute("SELECT sk_id,md_file,mtime_ns,size FROM docs")}
    added = updated = removed = skipped = 0
    for sk, (name, mt, size) in files.items():
        if known.get(sk) == (name, mt, size):
            continue
        if mt / 1e9 > cutoff:
            skipped += 1
            continue
        try:
            with open(os.path.join(md_dir, name), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            title, meta, chunks = parse_md(text)
        except OSError:
            continue
        header = f"{sk} {title} {meta.get('products', '')} {meta.get('versions', '')}"
        db.execute("DELETE FROM chunks WHERE sk_id=?", (sk,))
        db.execute("DELETE FROM links WHERE src=?", (sk,))
        db.executemany("INSERT INTO links VALUES(?,?)",
                       [(sk, r) for r in {x.lower() for x in SKREF.findall(text)} - {sk}])
        db.executemany("INSERT INTO chunks(sk_id,section,header,body) VALUES(?,?,?,?)",
                       [(sk, sec, header, txt) for sec, txt in chunks])
        db.execute("INSERT OR REPLACE INTO docs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sk, title, meta.get("products", ""), meta.get("versions", ""), meta.get("os", ""),
                    meta.get("category", ""), meta.get("status", ""), meta.get("created", ""),
                    meta.get("last_modified", ""), meta.get("source", ""), name, pdfs.get(sk, ""), mt, size))
        added, updated = (added + 1, updated) if sk not in known else (added, updated + 1)
        if (added + updated) % 500 == 0:
            db.commit()
    for sk in set(known) - set(files):                                # md deleted -> drop from index
        db.execute("DELETE FROM chunks WHERE sk_id=?", (sk,))
        db.execute("DELETE FROM links WHERE src=?", (sk,))
        db.execute("DELETE FROM docs WHERE sk_id=?", (sk,))
        removed += 1
    for sk, pdf in pdfs.items():                                      # pdf may arrive after md
        db.execute("UPDATE docs SET pdf_file=? WHERE sk_id=? AND pdf_file<>?", (pdf, sk, pdf))
    db.execute("INSERT OR REPLACE INTO meta VALUES('last_scan', ?)", (time.strftime("%Y-%m-%dT%H:%M:%S"),))
    db.execute("INSERT OR REPLACE INTO meta VALUES('md_files', ?)", (str(len(files)),))
    db.commit()
    return {"added": added, "updated": updated, "removed": removed, "unsettled": skipped,
            "md_files": len(files), "seconds": round(time.time() - t0, 1)}


STOP = set("a an the of to in on for and or is are was were be by with at from as it this that how why what when "
           "does do did not can cannot could would should error issue problem fails failed failing".split())


def fts_query(q: str, cap: int = 14) -> str:
    """Natural-language -> FTS5 OR-query; each token is quoted so dots/dashes become phrases (R81.20)."""
    toks, seen = [], set()
    for t in re.findall(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*", q):
        t = t.strip(".-")
        if len(t) < 2 or t.lower() in STOP or t.lower() in seen:
            continue
        seen.add(t.lower())
        toks.append('"' + t.replace('"', '""') + '"')
    return " OR ".join(toks[:cap])


def search(db: sqlite3.Connection, query: str, product: str = "", version: str = "", limit: int = 8) -> list[dict]:
    ids = [i.lower() for i in re.findall(r"\bsk\d{3,}\b", query, re.I)]
    hits: dict[str, dict] = {}
    for i in ids:                                                     # an explicit SK id always wins
        d = db.execute("SELECT * FROM docs WHERE sk_id=?", (i,)).fetchone()
        if d:
            hits[i] = {"sk_id": i, "score": -999.0, "section": "", "snippet": "(exact SK id match)", **dict(d)}
    q = fts_query(query)
    if q:
        sql = ("SELECT sk_id, section, snippet(chunks,3,'«','»','…',28) AS snip, bm25(chunks,0,0,4.0,1.0) AS s "
               "FROM chunks WHERE chunks MATCH ? ")
        args: list = [q]
        if product or version:
            sql += "AND sk_id IN (SELECT sk_id FROM docs WHERE products LIKE ? AND versions LIKE ?) "
            args += [f"%{product}%", f"%{version}%"]
        sql += "ORDER BY s LIMIT 80"
        for r in db.execute(sql, args):
            if r["sk_id"] not in hits:                                # rows arrive best-first
                hits[r["sk_id"]] = {"sk_id": r["sk_id"], "score": round(r["s"], 2), "section": r["section"], "snippet": r["snip"]}
    out = []
    for sk, h in sorted(hits.items(), key=lambda kv: kv[1]["score"])[:limit]:
        if "title" not in h:
            h.update(dict(db.execute("SELECT * FROM docs WHERE sk_id=?", (sk,)).fetchone() or {}))
        out.append({k: h.get(k, "") for k in ("sk_id", "title", "products", "versions", "status",
                                               "last_modified", "source", "section", "snippet", "score")})
    return out


# ---------------------------------------------------------------- related SKs
HUB_IN = 500                                  # cited by >500 SKs (cpinfo, "recommended version"...) = reference, not "related"
OFFICIAL = "https://support.checkpoint.com/results/sk/"


def _csv(v: str) -> set[str]:
    return {x.strip().lower().replace(" (eos)", "") for x in re.split(r"[,;]", v or "") if x.strip()}


def _seed_query(title: str, text: str) -> str:
    """Title + the first lines of Symptoms/Description: what an SK is *about*, as an FTS OR-query."""
    m = re.search(r"(?ms)^## (?:Symptoms?|Description|Problem|Introduction)\s*\n(.{0,600})", text)
    return fts_query(f"{title} {m.group(1) if m else ''}", cap=24)


def _item(db, sk: str, reason: str, d=None) -> dict:
    d = d or db.execute("SELECT * FROM docs WHERE sk_id=?", (sk,)).fetchone()
    return {"sk_id": sk, "title": d["title"], "products": d["products"], "versions": d["versions"],
            "last_modified": d["last_modified"], "reason": reason}


def related(db: sqlite3.Connection, sk: str, text: str, limit: int = 10, mode: str = "all") -> dict | None:
    """Related SKs in groups: cites / cited_by (explicit links, hubs damped), similar (BM25 more-like-this),
    common_refs (hubs), outside_kb (cited but not fetched). Always returns *something* via 'similar'."""
    me = db.execute("SELECT * FROM docs WHERE sk_id=?", (sk,)).fetchone()
    if not me:
        return None
    out: dict = {"sk_id": sk, "title": me["title"]}
    indeg = lambda ids: dict(db.execute(  # noqa: E731
        f"SELECT dst, count(*) FROM links WHERE dst IN ({','.join('?' * len(ids))}) GROUP BY dst", list(ids)).fetchall()) if ids else {}
    seen = {sk}
    if mode in ("all", "links"):
        dsts = [r[0] for r in db.execute("SELECT dst FROM links WHERE src=?", (sk,))]
        deg = indeg(dsts)
        known = {r["sk_id"]: r for r in db.execute(
            f"SELECT * FROM docs WHERE sk_id IN ({','.join('?' * len(dsts))})", dsts)} if dsts else {}
        cites, hubs, outside = [], [], []
        for d in sorted(dsts, key=lambda x: (deg.get(x, 0), x)):          # least-cited (most specific) first
            if d not in known:
                outside.append({"sk_id": d, "source": OFFICIAL + d})
            elif deg.get(d, 0) > HUB_IN:
                hubs.append(_item(db, d, f"hub: cited by {deg[d]} SKs", known[d]))
            else:
                cites.append(_item(db, d, "cited in this SK", known[d]))
        out["cites"], out["common_refs"], out["outside_kb"] = cites[:limit], hubs[:5], outside[:limit]
        if len(cites) > limit:
            out["cites_total"] = len(cites)
        deg_me = db.execute("SELECT count(*) FROM links WHERE dst=?", (sk,)).fetchone()[0]
        out["cited_by"] = []
        if deg_me > HUB_IN:
            out["cited_by_note"] = f"hub SK cited by {deg_me} SKs; backlinks omitted (use search_sk instead)"
        else:                                                              # citing SKs with few outlinks are more specific
            rows = db.execute("SELECT l.src, (SELECT count(*) FROM links WHERE src=l.src) AS n FROM links l "
                              "WHERE l.dst=? ORDER BY n, l.src LIMIT ?", (sk, limit)).fetchall()
            out["cited_by"] = [_item(db, r["src"], "cites this SK") for r in rows
                               if db.execute("SELECT 1 FROM docs WHERE sk_id=?", (r["src"],)).fetchone()]
            if deg_me > limit:
                out["cited_by_total"] = deg_me
        seen |= {x["sk_id"] for x in out["cites"] + out["cited_by"] + out["common_refs"]}
    if mode in ("all", "similar"):
        q = _seed_query(me["title"], text)
        sims: list[dict] = []
        if q:
            mp, mv = _csv(me["products"]), _csv(me["versions"])
            best: dict[str, float] = {}
            for r in db.execute("SELECT sk_id, bm25(chunks,0,0,4.0,1.0) AS s FROM chunks WHERE chunks MATCH ? "
                                "ORDER BY s LIMIT 150", (q,)):
                if r["sk_id"] not in seen and r["sk_id"] not in best:
                    best[r["sk_id"]] = -r["s"]
            deg = indeg(list(best))
            scored = []
            for k, sc in best.items():
                if deg.get(k, 0) > HUB_IN:
                    continue
                d = db.execute("SELECT * FROM docs WHERE sk_id=?", (k,)).fetchone()
                if not d:
                    continue
                if mp & _csv(d["products"]):
                    sc *= 1.3
                if mv & _csv(d["versions"]):
                    sc *= 1.15
                scored.append((sc, k, d))
            for sc, k, d in sorted(scored, reverse=True)[:limit]:
                sims.append({**_item(db, k, "similar topic", d), "score": round(sc, 1)})
        out["similar"] = sims
    return out
