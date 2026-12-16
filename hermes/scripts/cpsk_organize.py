#!/usr/bin/env python3
"""
Tidy the Check Point SK archive and build the product-line index.

1. move  <out>/*.md  -> <out>/Markdown/     (except TODO.md / SK_Category.md)
   move  <out>/*.pdf -> <out>/PDF/
2. parse every Markdown file (metadata table + body sections)
3. write <out>/SK_Category.md grouped by product line
"""
import os
import re
import shutil
import time

OUT = os.environ["SK_DATA_DIR"]
MD_DIR = os.path.join(OUT, "Markdown")
PDF_DIR = os.path.join(OUT, "PDF")
KEEP_IN_ROOT = {"TODO.md", "SK_Category.md"}
SK_URL = "https://support.checkpoint.com/results/sk/"

META_KEYS = {"SK ID", "Products", "Versions", "Platform", "Operating System",
             "Category", "Tech Level", "Status", "Created", "Last Modified",
             "SR Codes", "SR Numbers", "Source"}


# ---------------------------------------------------------------- files

def move_files():
    os.makedirs(MD_DIR, exist_ok=True)
    os.makedirs(PDF_DIR, exist_ok=True)
    mv_md = mv_pdf = 0
    for name in os.listdir(OUT):
        src = os.path.join(OUT, name)
        if not os.path.isfile(src):
            continue
        if name.endswith(".pdf"):
            shutil.move(src, os.path.join(PDF_DIR, name))
            mv_pdf += 1
        elif name.endswith(".md") and name not in KEEP_IN_ROOT:
            shutil.move(src, os.path.join(MD_DIR, name))
            mv_md += 1
    return mv_md, mv_pdf


# ---------------------------------------------------------------- parsing

def parse_md(path):
    """-> (title, metadata dict, ordered list of (section name, body))."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()

    title = ""
    for ln in lines[:6]:
        if ln.startswith("# "):
            title = ln[2:].strip()
            break

    meta, sections = {}, []
    cur, buf = None, []
    for line in lines:
        if line.startswith("#"):
            m = re.match(r"^#{2,6}\s+(.+?)\s*$", line)
            if m:
                if cur is not None:
                    sections.append((cur, "\n".join(buf).strip()))
                cur, buf = m.group(1).strip(), []
                continue
        if cur is None:
            if line.startswith("|"):
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) >= 2 and cells[0] in META_KEYS:
                    meta[cells[0]] = cells[1]
            continue
        buf.append(line)
    if cur is not None:
        sections.append((cur, "\n".join(buf).strip()))

    return title, meta, sections


# ---------------------------------------------------------------- summary

def inline(text):
    """Strip markdown decoration, collapse whitespace."""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = t.replace("**", "").replace("__", "").replace("`", "")
    t = re.sub(r"\*+([^*\n]+)\*+", r"\1", t)      # single-asterisk emphasis
    t = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|~])", r"\1", t)   # markdown escapes
    t = re.sub(r"^\s*>\s?", "", t, flags=re.M)    # blockquote markers
    t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def trim(text, limit=230):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", "; ", ", "):
        i = cut.rfind(sep)
        if i > limit * 0.5:
            return cut[:i + 1].strip() + " …"
    return cut.rsplit(" ", 1)[0] + " …"


def paragraphs(text):
    for block in re.split(r"\n\s*\n", text or ""):
        block = block.strip()
        if block:
            yield block


def is_toc(p):
    first = p.splitlines()[0].strip().lower()
    return first.startswith("table of contents") or first in ("contents", "index", "in this article")


def is_listy(p):
    lines = [l for l in p.splitlines() if l.strip()]
    if not lines:
        return False
    listed = sum(1 for l in lines if re.match(r"^\s*([-*+]|\d+\.)\s+", l))
    return listed / len(lines) >= 0.6


def body_candidates(sections):
    """Solution first, then whatever follows it, then Symptoms/Cause, then rest."""
    names = [n.lower() for n, _ in sections]
    bodies = [b for _, b in sections]
    out = []
    if "solution" in names:
        i = names.index("solution")
        out += bodies[i:]
    else:
        out += bodies
    for want in ("symptoms", "cause"):
        if want in names:
            out.append(bodies[names.index(want)])
    return out


FOOTER_RE = re.compile(r"check point secureknowledge\s+sk\d+", re.I)


def is_cody(p):
    """Command transcripts / console dumps / flattened TOCs make bad descriptions."""
    first = p.lstrip()
    if re.match(r"^\[\d+\]", first):
        return True
    if first.count(" | ") >= 2:
        return True
    if re.match(r"^\[[$#>]", first) or first.startswith(("[Expert", "Expert@")):
        return True
    if len(first) > 20:
        letters = sum(c.isalpha() or c.isspace() for c in first)
        if letters / len(first) < 0.55:
            return True
    return bool(re.search(r"\b(cpstop|cpstart|FWDIR|/bin/|\\n#)\b", first[:80]))


BOILER_PHRASES = (
    "a support engineer will make sure",
    "for faster resolution and verification",
    "if you do not wish to upgrade",
    "contact check point support to get a hotfix",
    "check point recommends to always",
    "for more information, refer to",
    "refer to sk",
)


def summarise(sections, title, sk):
    for body in body_candidates(sections):
        for p in paragraphs(body):
            if is_toc(p) or is_listy(p) or is_cody(p):
                continue
            d = inline(p)
            if len(d) < 60:
                continue
            if FOOTER_RE.search(d):
                continue
            low = d.lower()
            if any(ph in low for ph in BOILER_PHRASES):
                continue
            return trim(d)
    # nothing usable: fall back to the headline
    head = re.sub(rf"^{re.escape(sk)}\s*[—–-]\s*", "", title).strip()
    return trim(inline(head) or "N/A")


# ---------------------------------------------------------------- index

def cell(s):
    return (s or "").replace("|", "\\|").replace("\n", " ").strip()


def anchor(name):
    a = re.sub(r"[^\w\u4e00-\u9fff -]", "", name.lower())
    return a.replace(" ", "-")


def build_records():
    recs = []
    for name in sorted(os.listdir(MD_DIR)):
        if not name.endswith(".md"):
            continue
        try:
            title, meta, sections = parse_md(os.path.join(MD_DIR, name))
        except Exception:
            continue
        sk = meta.get("SK ID") or name.split(" - ")[0]
        recs.append({
            "sk": sk,
            "products": (meta.get("Products") or "").strip(),
            "versions": (meta.get("Versions") or "").strip() or "N/A",
            "created": (meta.get("Created") or "").strip() or "N/A",
            "modified": (meta.get("Last Modified") or "").strip() or "N/A",
            "source": SK_URL + sk,
            "desc": summarise(sections, title, sk),
            "file": name,
        })
    return recs


def write_index(recs):
    groups = {}
    for r in recs:
        toks = [p.strip() for p in r["products"].split(",") if p.strip()] or ["Unspecified"]
        for t in toks:
            groups.setdefault(t, []).append(r)

    order = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    L = ["# Check Point SK — index by product line", "",
         f"Updated: {time.strftime('%Y-%m-%d %H:%M %Z')} | Total SKs: {len(recs)}"
         f" | Product lines: {len(groups)}", "",
         "> An SK tagged with several Products is listed under every product line it belongs to.",
         "> `Description` is extracted from the SK's Markdown body (the first substantive paragraph of Solution and "
         "later sections, Symptoms, Cause); it is not hand-edited.", "",
         "## Product lines", "", "| Product line | SKs |", "|---|---|"]
    for name, items in order:
        L.append(f"| [{cell(name)}](#{anchor(name)}) | {len(items)} |")
    L.append("")

    for name, items in order:
        L += [f"## {name}", "", f"{len(items)} SKs", "",
              "| SK ID | Products | Versions | Create | Last Modified | Source | Description |",
              "|---|---|---|---|---|---|---|"]
        for r in sorted(items, key=lambda x: int(re.sub(r"\D", "", x["sk"]) or 0)):
            L.append("| {sk} | {prod} | {ver} | {cr} | {lm} | {src} | {desc} |".format(
                sk=cell(r["sk"]), prod=cell(r["products"]), ver=cell(r["versions"]),
                cr=cell(r["created"]), lm=cell(r["modified"]),
                src=cell(r["source"]), desc=cell(r["desc"])))
        L.append("")

    path = os.path.join(OUT, "SK_Category.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return path, groups


# ---------------------------------------------------------------- main

def main():
    root_md = sum(1 for f in os.listdir(OUT) if f.endswith(".md") and f not in KEEP_IN_ROOT)
    root_pdf = sum(1 for f in os.listdir(OUT) if f.endswith(".pdf"))
    print(f"before: {root_md} md / {root_pdf} pdf in root")
    mv_md, mv_pdf = move_files()
    print(f"moved {mv_md} md -> Markdown/, {mv_pdf} pdf -> PDF/")
    print("Markdown/:", len(os.listdir(MD_DIR)), "| PDF/:", len(os.listdir(PDF_DIR)))

    recs = build_records()
    print("parsed:", len(recs))
    path, groups = write_index(recs)
    print("wrote:", path, os.path.getsize(path) // 1024, "KB;", len(groups), "product lines")

    no_prod = [r["sk"] for r in recs if not r["products"]]
    na_ver = sum(1 for r in recs if r["versions"] == "N/A")
    short = [r["sk"] for r in recs if len(r["desc"]) < 50]
    print("no products:", len(no_prod), "| versions N/A:", na_ver, "| short desc:", len(short))


if __name__ == "__main__":
    main()
