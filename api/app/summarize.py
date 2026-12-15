"""summarize_sk / ask_sk: provider-agnostic (LiteLLM, configured only through env), cached, commands checked verbatim."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time

PROMPT_VER = "1"
LONG_CHARS = 48000            # ~12k tokens: above this, map-reduce over sections
BATCH_CHARS = 24000
ASK_DOCS, ASK_CHARS = 3, 9000
CACHE_PATH = os.environ.get("SK_CACHE_DB", "/index/cache.db")      # separate from sk.db: an index rebuild keeps summaries

NOT_CONFIGURED = {"error": "LLM_NOT_CONFIGURED",
                  "hint": "Set LLM_MODEL (and LLM_API_KEY / LLM_API_BASE) in .env and restart sk-api. "
                          "Until then use get_sk and summarise it yourself."}


def configured() -> bool:
    return bool(os.environ.get("LLM_MODEL", "").strip())


def llm(model: str, system: str, user: str, max_tokens: int = 1500) -> str:
    import litellm                                              # imported lazily: the server starts without an LLM
    litellm.drop_params = True                                  # providers differ on accepted params
    kw = {}
    if os.environ.get("LLM_API_BASE"):
        kw["api_base"] = os.environ["LLM_API_BASE"]
    if os.environ.get("LLM_API_KEY"):
        kw["api_key"] = os.environ["LLM_API_KEY"]
    r = litellm.completion(model=model, max_tokens=max_tokens, timeout=float(os.environ.get("LLM_TIMEOUT", "90")),
                           messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], **kw)
    return (r.choices[0].message.content or "").strip()


# ---------------------------------------------------------------- verbatim check
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\\([^\sA-Za-z0-9])", r"\1", s)).strip()


def unverified(answer: str, source: str) -> list[str]:
    """Code spans / fenced lines in the answer that do not occur character-for-character in the source."""
    spans = re.findall(r"`([^`\n]{3,})`", answer)
    for block in re.findall(r"```[^\n]*\n(.*?)```", answer, re.S):
        spans += [ln for ln in block.splitlines() if len(ln.strip()) >= 3]
    src, bad = _norm(source), []
    for sp in spans:
        if _norm(sp) not in src and sp not in bad:
            bad.append(sp)
    return bad[:10]


def _warn(bad: list[str], lang: str) -> str:
    if not bad:
        return ""
    head = "⚠ 以下內容在原文中找不到，請勿直接執行，以原文為準" if lang.lower().startswith("zh") else \
           "⚠ Not found verbatim in the source article - do not run, check the original"
    return f"\n\n{head}: " + ", ".join(f"`{b}`" for b in bad)


# ---------------------------------------------------------------- cache
def _cache():
    c = sqlite3.connect(CACHE_PATH, timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS summaries(sk_id, file_hash, model, prompt_ver, lang, style, text, bad, created,"
              " PRIMARY KEY(sk_id, file_hash, model, prompt_ver, lang, style))")
    return c


# ---------------------------------------------------------------- summarize
def _system(lang: str, style: str) -> str:
    return (f"You summarise ONE Check Point SecureKnowledge article for a firewall engineer. Write in {lang}.\n"
            "Use ONLY the article text; never add facts from memory. Output these Markdown sections, with headings "
            "translated into the output language, omitting a section the article does not cover:\n"
            "**One-line conclusion**, **Symptoms**, **Cause**, **Solution** (numbered steps), **Affected versions**, **Notes**.\n"
            "Commands, file paths, error messages, parameters and values must be copied character-for-character inside "
            "backticks; never invent, merge or 'fix' a command. If the article gives no fix, say so.\n"
            + ("Be brief: max 10 lines in total." if style == "brief" else "Max ~25 lines in total."))


def _condense(model: str, text: str) -> str:
    """Map step for very long SKs: keep facts and commands, drop prose."""
    parts = re.split(r"(?m)^(?=## )", text)
    batches, cur = [], ""
    for p in parts:
        p = p[:BATCH_CHARS]
        if cur and len(cur) + len(p) > BATCH_CHARS:
            batches.append(cur)
            cur = ""
        cur += p
    batches.append(cur)
    sys_ = ("Extract the facts needed to diagnose and fix the problem from this part of a Check Point SK: symptoms, "
            "causes, steps, versions, warnings. Copy commands and error strings verbatim in backticks. Max 400 words.")
    return "\n\n".join(llm(model, sys_, b, 900) for b in batches)


def summarize(d: dict, text: str, lang: str = "", style: str = "standard") -> dict:
    if not configured():
        return NOT_CONFIGURED
    lang = lang or os.environ.get("SUMMARY_LANG", "zh-TW")
    style = style if style in ("standard", "brief") else "standard"
    model = os.environ.get("LLM_SUMMARY_MODEL", "").strip() or os.environ["LLM_MODEL"]
    h = hashlib.sha256(text.encode()).hexdigest()[:16]
    key = (d["sk_id"], h, model, PROMPT_VER, lang, style)
    meta = {"sk_id": d["sk_id"], "title": d["title"], "versions": d["versions"], "status": d["status"],
            "last_modified": d["last_modified"], "source": d["source"], "model": model, "lang": lang}
    c = _cache()
    try:
        row = c.execute("SELECT text, bad FROM summaries WHERE sk_id=? AND file_hash=? AND model=? AND prompt_ver=? "
                        "AND lang=? AND style=?", key).fetchone()
        if row:
            return {**meta, "summary": row[0], "unverified": json.loads(row[1]), "cached": True}
        body = _condense(model, text) if len(text) > LONG_CHARS else text
        out = llm(model, _system(lang, style), f"{d['title']}\n\n{body}")
        bad = unverified(out, text)
        out += _warn(bad, lang)
        if bad:                                                   # degrade: show the source's own fix next to the warning
            m = re.search(r"(?ms)^## (?:Solution|Resolution|Workaround)[^\n]*\n(.{0,2500})", text)
            if m:
                out += "\n\n**原文 / Source excerpt**\n" + m.group(1).strip()
        c.execute("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?,?,?,?)",
                  (*key, out, json.dumps(bad), time.strftime("%Y-%m-%dT%H:%M:%S")))
        c.commit()
        return {**meta, "summary": out, "unverified": bad, "cached": False}
    finally:
        c.close()


# ---------------------------------------------------------------- ask
def _queries(model: str, question: str) -> list[str]:
    sys_ = ('Turn a support question (any language) into 3 different ENGLISH search keyword strings for a Check Point '
            'SecureKnowledge index: error text, product/feature names, versions (e.g. R81.20), and synonyms of the symptom. '
            'Reply with JSON only: {"queries": ["...", "...", "..."]}')
    try:
        m = re.search(r"\{.*\}", llm(model, sys_, question, 200), re.S)
        qs = [q for q in json.loads(m.group(0))["queries"] if isinstance(q, str) and q.strip()][:3]
    except Exception:  # noqa: BLE001 - a bad rewrite must not kill the answer
        qs = []
    return qs + ([question] if question.isascii() else [])


def ask(question: str, product: str, version: str, lang: str, search, read) -> dict:
    """search(q) -> [{sk_id,...}] ; read(sk_id) -> (doc dict | None, text)."""
    if not configured():
        return NOT_CONFIGURED
    lang = lang or os.environ.get("SUMMARY_LANG", "zh-TW")
    cheap = os.environ.get("LLM_SUMMARY_MODEL", "").strip() or os.environ["LLM_MODEL"]
    qs = _queries(cheap, question)
    score: dict[str, float] = {}
    for q in qs:
        for rank, r in enumerate(search(q)):                      # reciprocal-rank fusion over the rewrites
            score[r["sk_id"]] = score.get(r["sk_id"], 0) + 1 / (60 + rank)
    top = sorted(score, key=score.get, reverse=True)[:ASK_DOCS]
    if not top:
        return {"answer": "", "sources": [], "queries": qs, "hint": "No SK matched; try another wording or version."}
    srcs, ctx, full = [], [], ""
    for sk in top:
        d, text = read(sk)
        if d:
            srcs.append({"sk_id": sk, "title": d["title"], "versions": d["versions"], "last_modified": d["last_modified"],
                         "source": d["source"]})
            ctx.append(f"=== {sk}: {d['title']} (versions: {d['versions']}, modified {d['last_modified']}) ===\n{text[:ASK_CHARS]}")
            full += text
    sys_ = (f"Answer the engineer's question in {lang}, using ONLY the SK excerpts. Cite the SK id like [sk12345] after each "
            "claim. Copy commands/errors/values character-for-character in backticks; never invent a command. If the "
            "excerpts do not answer it, say so plainly. Mention version limits. Max 15 lines.")
    model = os.environ["LLM_MODEL"]
    out = llm(model, sys_, f"Question: {question}\n\n" + "\n\n".join(ctx), 1500)
    bad = unverified(out, full)
    return {"answer": out + _warn(bad, lang), "sources": srcs, "queries": qs, "unverified": bad, "model": model}
