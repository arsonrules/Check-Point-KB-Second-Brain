# SK Assistant: design record

> Planning and acceptance log kept for context. Where it differs from `README.md` or the code (for example file names in the
> early sketches), the README and the code win. Originally written in Traditional Chinese; this is the English version.

**Goal:** anyone can clone the repository and, following the README, get the whole service: **Hermes fetches SKs on the host
(including login-walled ones) → the container indexes them → in chat: search, related SKs, summaries, md/pdf download, failure records.**

## 0. Division of labour (the core decision)

| | **Hermes agent (host)** | **Docker container (`sk-api`, single service)** |
|---|---|---|
| Does | weekly sitemap diff, searching/fetching SKs (md + pdf), **fetching login-walled SKs**, retries and failure records, integrity checks, weekly report | indexing, **search**, **related-SK lookup**, optional **summary / Q&A**, file delivery, **read-only** sync status |
| Needs | Chrome/Brave, a Python venv, a logged-in browser profile, **write** access to `data/` | **read-only** access to `data/`; its own writable `index/` and `outbox/`; optionally an LLM provider (`.env`) |
| Does not | search/summary logic (usable, but not on the required path) | **no Chromium, no fetching, never touches Check Point credentials** |

The two sides talk only through the **data-directory contract (§2) plus HTTP/MCP**. The container stays small and rebuildable;
the host side reuses a host-Chrome flow that gets past the WAF (so no in-container Chromium testing is needed).

## 1. Starting point (measured)

| Item | Finding |
|---|---|
| Data | 12,641 md files (74 MB) plus as many PDFs (1.8 GB; largest 32 MB, only 2 over 8 MB). Each md starts with a metadata table (SK ID / Products / Versions / Category / Status / Last Modified / Source) |
| Public fetch | headless Chrome on the host + CDP reads the Next.js JSON → md (markitdown) + pdf (Chrome print). The WAF answers plain HTTP clients with 403 |
| Login-walled SKs | a **human-logged-in** browser profile is attached over CDP, the session token is sniffed, and the `getSK/<id>` API is called. Logging in (password/MFA) is manual |
| State files | `.run/results.jsonl`, `TODO.md`, `SK_Category.md`, `_index.csv` |
| Gap 1 | the old weekly script fetched only new IDs plus earlier non-ok ones and did **not detect updates to existing SKs**. The sitemap carries a `<lastmod>` per entry (matched local `Last Modified` for 12,621 of 12,641; 18 had been updated, 6 were new) |
| Gap 2 | failures had one status: **no cause classification, retry counts, circuit breaker or integrity check**, and no way to tell the container to reindex |
| Links between SKs | 6,908 of 12,641 articles cite other SKs (23,671 edges, 18,595 pointing inside the KB). The **median is 1**, so links alone cannot drive "related SKs". Extreme hubs: `sk92739` (cpinfo) is cited by 2,706 articles, `sk168597` by 1,281 → hubs must be down-weighted. About 5,000 edges point at SKs **outside the KB** |
| Hermes MCP | `mcp_servers.<name>`: `url`/`headers` or `command`/`args`/`env` (stdio); `timeout`, `lazy`, `tools.include/exclude` (globs) |
| Hermes file delivery | a tool returns a line `MEDIA:<local path>` on its own and the gateway attaches the file; upload limits differ per platform |

## 2. Data-directory contract (Hermes writes, container reads)

```
data/                              <- SK_DATA_DIR (also usable as an Obsidian vault / by Claude Code)
  Markdown/  PDF/                  file names: `<skid> - <title>.md|.pdf`; md starts with the metadata table
  .run/results.jsonl               latest result per SK
  .run/lastmod.json                {sk: sitemap lastmod}; falls back to the md `Last Modified` as baseline
  .run/events.jsonl                append-only event / anomaly log
  .run/failures.json               open failures and retry state
  .run/last_report.md              most recent sync report
  .run/fetch.lock                  single-writer lock on the Hermes side
  SK_Category.md  TODO.md  _index.csv
index/sk.db                        container-private; rebuildable, needs no backup
outbox/                            container-private; IM download staging, cleaned after 24 h
```

- **The only writer is the Hermes-side scripts**; the container mounts `data/` as `:ro`.
- **Index updates:** every `SCAN_INTERVAL` (default 300 s) the container scans file mtime/size for an incremental index; when a sync finishes, Hermes also `POST`s `/reindex` (bearer) for promptness. A failed notification does not affect correctness.
- The archiver writes files in place (no rename), so **the indexer skips files younger than 10 s**; when an update renames a file, the SK ID is the primary key: the index entry is replaced and the old file removed.
- `events.jsonl` row: `ts, run_id, sk_id, stage, kind, http_status, attempt, duration_ms, message (<= 500 chars)`.

| stage | kind |
|---|---|
| sitemap | `sitemap_http_error`, `sitemap_too_small` |
| fetch | `waf_403`, `http_5xx`, `http_error`, `timeout`, `no_result`, `not_found`, `deleted`, `chrome_crash`, `login_required`, `session_expired`, `login_profile_missing` |
| convert | `parse_error`, `empty_content`, `md_failed`, `pdf_failed`, `unknown_error` |
| verify | `md_pdf_mismatch`, `file_too_small`, `missing_metadata`, `orphan_file` (report only) |
| index | `reindex_notify_failed` (harmless) |

`failures.json` entry: `sk_id, kind, first_seen, last_seen, attempts, next_retry, parked`.

## 3. Hermes side (host): search, fetch, login

### 3.1 Scripts
- `sync.py`: sitemap `(id, lastmod)` → to-fetch = new IDs ∪ `lastmod > local Last Modified` ∪ failures due for retry → fetch → verify → rebuild `SK_Category.md` / `TODO.md` → notify the container. It refuses to act on a sitemap with fewer than 1,000 entries.
- Failure policy: in-run exponential back-off (2 retries); across runs one retry per week, **parked** after 4 attempts and listed in `TODO.md`. **Circuit breaker:** if more than 20% of a batch is `waf_403`, abort and flag `⚠ WAF blocked`.
- **verify:** md count = pdf count = `ok` count; no empty or tiny files; every md has a metadata table; every sitemap ID is in `results.jsonl`.
- `fetch.lock`: the weekly job and on-demand IM fetches share one Chrome/profile and never run concurrently.

### 3.2 Login-walled SKs (the human only logs in; everything else is Hermes)
1. The user runs `sk_login.sh` (opens a headed browser; **the user types the password/MFA themselves**; credentials never pass through Hermes, the container or the repo). The session lives in a dedicated profile.
2. `login_check()` verifies the session; if valid, `fetch_login_sk(ids)` fetches the `login_required` list.
3. If the session is gone the tool returns `session_expired`; Hermes tells the user in chat to sign in again and does not retry blindly.
4. The weekly job's last step fetches pending login-walled SKs if the session is valid; otherwise it only mentions them in the report.

### 3.3 Host-side MCP `chkp_sk_fetch` (stdio, thin wrapper)
Chat sessions do not get a general terminal; they get bounded tools only:

| Tool | Purpose |
|---|---|
| `fetch_sk(ids, refresh=false)` | fetch public SKs (md + pdf), then notify the container; skip ones already present |
| `fetch_login_sk(ids)` | fetch login-walled SKs through the logged-in profile |
| `login_check()` | is the session valid; if not, return sign-in instructions |
| `sync_now(dry_run=true)` | run an incremental sync now (preview by default; `dry_run=false` really fetches) |

Searching for an SK that is not in the KB: `search_sk` first; if absent, Hermes uses its own web tools on support.checkpoint.com to find the SK number (whether on-site search can be automated was unknown; fallback: ask the user for the number and `fetch_sk` it).

## 4. Container `sk-api`

### 4.1 MCP tools (read-only plus optional summaries)

| Tool | Purpose |
|---|---|
| `search_sk(query, product?, version?, limit=8)` | search: ID / title / Last Modified / Status / matching section / Source URL |
| `get_sk(sk_id, section?)` | full text or one section; at most ~30 KB per call (Hermes caps tool output at 50 KB); beyond that returns `truncated` plus the section list |
| `related_sk(sk_id, limit=10, mode="all\|links\|similar")` | **related SKs** (§4.3) |
| `summarize_sk(sk_id, lang, style)` | **summary** (§4.4), cached. *Optional: needs an LLM in `.env`; not mounted in Hermes* |
| `ask_sk(question, product?, version?)` | search + related expansion + an answer with `[skNNN]` citations. *Optional, same as above* |
| `get_sk_file(sk_id, format="md\|pdf\|both")` | copy to the outbox and return `MEDIA:` lines (§4.5) |
| `recent_sk(days=7, product?)` | recently added / updated |
| `sync_status(failures=false)` | **read-only** view of `.run/*`: last sync, open failures, parked, waiting-for-login |

REST mirror: `/search /sk/{id} /related/{id} /summary/{id} /ask /files/{id}.{md|pdf} /status /failures /reindex /health` (all bearer-protected; bound to 127.0.0.1).

### 4.2 Search
- Chunking by `##` section; metadata kept as columns for `product=` / `version=` filters.
- **SQLite FTS5 BM25 only** (exact hits on `fw ctl zdebug`, error strings, SK IDs, `R81.20`). Embeddings are added only if the evaluation falls below 80% hit@5; the 30-question evaluation reached 87% (near-title 20/20, vague paraphrases 6/10), so **no embeddings**.
- Chinese question × English corpus: BM25 cannot match CJK text, so `search_sk` returns a hint to retry with English keywords, and the Hermes skill tells the model to rewrite the question into 2–3 English wordings.

### 4.3 Related SKs
Three sources, returned in groups with the reason:
1. **Explicit references:** `/results/sk/skNNN` and bare `skNNN` in the text → a `links(src, dst)` table, also giving **backlinks**.
2. **Similar:** BM25 "more like this" from the title and Symptoms keywords, boosted for the same Products (x1.3) and overlapping Versions (x1.15).
3. **Outside the KB:** cited but not in the KB; listed so Hermes can `fetch_sk` them.

**Hubs** (measured: `sk92739` is cited by 2,706 articles): SKs with in-degree above 500 do not take part in "similar" ranking and are listed separately as commonly referenced SKs. Because the median out-degree is 1, SKs without links must still get results from similarity.

### 4.4 Summaries and custom providers (optional)
- **LiteLLM**; the provider is entirely `.env` (OpenAI-compatible, Anthropic, Ollama, self-hosted vLLM, …).
- Fixed output: conclusion / symptom / cause / solution (commands verbatim) / applicable versions / caveats / related SKs.
- **Hallucination guard:** every code span or command in a summary must appear verbatim in the source; otherwise it is flagged `⚠ Not found verbatim in the source article` and the source's own solution section is appended.
- Long SKs (over ~12k tokens) are summarised map-reduce by section.
- **Cache:** `summaries(sk_id, file_hash, model, prompt_ver, lang, style)`; a changed SK invalidates it; no whole-library pre-summarising.
- **Graceful degradation:** without an LLM, `summarize_sk` / `ask_sk` return `LLM_NOT_CONFIGURED` and everything else works; Hermes summarises with `get_sk` itself.

### 4.5 `get_sk_file` and `MEDIA:`
Container paths differ from host paths and original file names are long and contain spaces, so the file is copied to the outbox under a short name (`sk123456.pdf`) and the reply carries `MEDIA:${HOST_OUTBOX_DIR}/sk123456.pdf`. Files over `IM_MAX_FILE_MB` return only a note and the official URL. This assumes the Hermes gateway and the outbox are on the same machine (otherwise mount the same absolute path). The outbox cleanup removes only the service's own `skNNN.md|pdf` files older than 24 h.

## 5. Compose

One service (`sk-api`): Python 3.12 slim + FastMCP + uvicorn (+ litellm); no Chromium. Mounts: `${SK_DATA_DIR}:/data:ro`, `${INDEX_DIR}:/index`, `${OUTBOX_DIR}:/outbox`. Port `127.0.0.1:${SK_PORT:-8765}`, a Python healthcheck, `restart: unless-stopped`, bounded json-file logs.
`/health` reports indexed vs md file counts (drift), whether a scan is running, and days since the last sync report.

## 6. Hermes configuration notes

1. **`mcp_discovery_timeout`** is short: if the container is not ready when the gateway starts, its tools are missing. Start the container first, then restart the gateway.
2. Chat sessions must see the tools of both MCP servers; do **not** enable a general terminal toolset for that.
3. **Cron:** the weekly job runs `cpsk_weekly.sh` in no-agent mode (the script's stdout is the report), with catch-up after downtime. Deliver it to a platform target such as `discord:<channel id>` (an `origin` target has no chat to deliver to).
4. **Model:** the main model and the fallback both need dependable tool calling; Hermes only calls tools and relays, the server side never needs an LLM.
5. **Skill `chkp-sk`:** search with 2–3 English wordings, then `get_sk`, then summarise; never answer from memory; `related_sk` for related SKs; `get_sk_file` with the `MEDIA:` line verbatim; `fetch_sk` → `login_check` → `fetch_login_sk` when an SK is missing; `sync_status` for health; answer format: conclusion / symptom / cause / solution (commands in code blocks) / versions (flag a non-Approved status or an article older than 2 years) / sources; at most 15 lines.
6. `config.yaml` holds the MCP token: `chmod 600`.

## 7. Phases and acceptance

| # | Work | Result |
|---|---|---|
| **P0** | Hermes side: ported scripts; `sync.py` with lastmod detection, events / failures / breaker / verify / lock, `--dry-run` | done: dry-run listed 18 updates + 6 new IDs; fault injection produced the right kinds, retries and parking (`tests/test_sync.py`) |
| **P1** | `sk-api`: FTS5 index (scan + `/reindex`), `search_sk get_sk get_sk_file recent_sk sync_status`; mounted in Hermes; `MEDIA:` verified | done: Discord answers with links, PDF attachments arrive (oversize degrades to a link), full index in minutes, a newly fetched SK searchable within 5 minutes |
| **P2** | `related_sk`, `links` table, `tests/eval.py` | done: hit@5 = 87% on 30 questions, so no embeddings; hubs kept out of the top results |
| **P3** | `summarize_sk` / `ask_sk` with LiteLLM, cache, verbatim check | done, **optional** (not needed when Hermes summarises); verified end to end with a fake LLM |
| **P4** | `auth_fetch.py --check`, `sync.py --login`, `sk_login.sh`, `chkp_fetch_mcp.py`; `normalize_meta` for the new Check Point payload shape (products as objects, dates like `Oct 23, 2026`, no `versions`) | done: public and login-walled fetches verified, Discord tests passed |
| **P5** | switch the weekly job to the new script; real sync | done: 5 new + 23 updated + 7 login-walled SKs, failures cleared, index consistent at 12,648. Bugs fixed on the way: `--force` ignored by the archiver, case-only retitles deleting the new file on macOS (case-insensitive filesystem), case-sensitive verify |
| **P6** | clean-environment verification, README, `make doctor`, `hermes/install.py`, troubleshooting, client docs | done: a fresh folder + empty Hermes home + another port followed only the README and passed `doctor`; fixed along the way: trailing whitespace from `.env` leaking into paths, `make init` failing on first run, `.env` paths with spaces, a md/pdf-only archive being re-downloaded in full (`adopt_existing`) |
| **Release** | English-only files (except the READMEs), LICENSE (MIT), disclaimer, Linux browser paths, CI | done |

**Definition of done:** a clean-environment run passes `make doctor`, and `docs/troubleshooting.md` covers every failure kind.

## 8. Risks

- **Host dependency:** the Hermes side needs Chrome/Chromium/Brave and runs on macOS today; Linux is untested.
- **Session expiry:** sign-in cannot (and should not) be automated; `login_check` plus a chat notice, and the weekly report lists what is waiting.
- **Index consistency:** Hermes writes, the container reads; periodic scans compensate; `/health` reports drift.
- **Summary quality and cost:** fixed prompt, verbatim check, cache, no whole-library summarising; `LLM_SUMMARY_MODEL` can lower cost.
- **Site search automation** was unknown: the fallback is to work from SK numbers / the sitemap.
- **Hermes version differences** (toolsets, `MEDIA:`, routing) are settled by testing and recorded in troubleshooting.
- **Secrets:** `.env` and `config.yaml` stay out of version control; services bind to 127.0.0.1; credentials exist only in the browser profile the user signed in to.

## 9. Deliberately not done

Fetching or a browser inside the container, a separate vector-store service, whole-library pre-summarising, multi-user permissions, indexing PDF content (the md already has the full text), giving chat sessions a general terminal, typing credentials automatically.
