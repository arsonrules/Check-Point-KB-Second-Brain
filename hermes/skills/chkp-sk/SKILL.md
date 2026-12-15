---
name: chkp-sk
description: Answer Check Point product/troubleshooting questions from the local SecureKnowledge (SK) knowledge base (search, read, summarize, send the md/pdf file, check sync health). Use for any Check Point / Gaia / Maestro / ClusterXL / SmartConsole / Endpoint question or an "skNNNNN" id.
version: 1.1.0
---

# Check Point SK assistant

Tools (MCP server `chkp_sk`): `search_sk`, `get_sk`, `related_sk`, `get_sk_file`, `recent_sk`, `sync_status`.

## Answer a question
1. Turn the user's question (any language) into **English keywords**: product, feature, exact error text, version (e.g. `R81.20`). Call `search_sk`. Add `product`/`version` filters only when the user named them.
2. Call `get_sk` on the top 1–3 results (use `section="Solution"` etc. if the SK is long and `truncated` is true).
3. Answer in the user's language, in this shape (keep commands/log text verbatim in code blocks):
   - **一句話結論**
   - 症狀 / 原因 / 解法
   - 適用版本 — and flag ⚠ when `status` is not "Approved…" or `last_modified` is older than 2 years
   - 來源：`skNNNNN`（Last Modified …）+ source URL
4. Keep it ≤ 15 lines. If longer, give the conclusion + links and ask which SK to expand.
5. **Never answer SK content from memory.** No hit → say so, show the 3 closest results, and ask for a different keyword/version. If `search_sk` returns a `hint`, follow it.

## Vague or Chinese questions
If `search_sk` misses, retry up to 3 times with different English wordings (synonyms of the symptom, the error text, product/feature names, version). Merge the hits before calling `get_sk`. Summarise yourself from `get_sk`, never from memory; copy commands character-for-character.

## Related SKs
"還有哪些相關 SK / 延伸閱讀": `related_sk(sk_id)` on the SK you answered from. List `cites`/`cited_by` first, then `similar` (max 5 total, one line each: id — title). Mention `common_refs` only if useful (they are generic hubs). For `outside_kb` SKs give the official URL; they are not fetched yet.

## Files
"給我 PDF / md / 原文": call `get_sk_file(sk_id, format)`. Copy every `media` line (`MEDIA:/…`) **verbatim, alone on its own line, at the very end** of the reply. Mention anything in `notes` (e.g. file too large → give the official URL).

## What's new / health
- "這週有哪些 SK 更新": `recent_sk(days=7)` (optionally `product`).
- "同步正常嗎 / 哪些下載失敗": `sync_status(failures=true)`; group by `kind`, mention `needs_login`; if `report_age_days` > 8 say the weekly sync looks stale.

## Fetching (needs the `chkp_sk_fetch` tools)
- SK not in the KB (`get_sk` says so, or the user names a new SK): `fetch_sk(ids="sk123")` (the argument is `ids`, comma-separated, max 20), then `get_sk` (allow ~1 min for indexing). If the user gave no SK number, find it with your web tools on support.checkpoint.com, or ask for the number.
- `failed` with `login_required` (or a public fetch returns `no_result` on an SK that exists): `login_check()` first. `logged_in: true` -> `fetch_login_sk(ids="sk123")`. `false` -> tell the user: run `make login` (or `sk_login.sh`), sign in themselves (MFA included), leave that window open, then say "ready". **Never ask for, or type, their password or MFA code.**
- `session_expired` in any reply = same instruction; do not retry in a loop.
- "立刻同步 / 有沒有新 SK": `sync_now()` previews (dry run). Run the real sync (`dry_run=false`) only when the user says so; follow it with `sync_status`.
- Report failures by `kind`; `waf_403`/`http_5xx`/`timeout` are transient (retry later), `not_found`/`deleted` are final.
- `login_check` says `logged_in: false` but the user insists they are logged in: the site's API paths change now and then, so the token sniff in `hermes/scripts/auth_fetch.py` can miss. Do not loop; report the `detail` line and tell the user to check `docs/troubleshooting.md` ("login_check false negative").
