# SK Assistant — 部署規劃（v4：Hermes 負責取得 SK，容器負責檢索／關聯／摘要）

> **Design record (Traditional Chinese).** This is the planning and acceptance log written while building the project. It is kept for context; where it differs from `README.md` (e.g. file names in the early sketches), the README and the code win.

> 目標：任何人 clone 參考 repo，照 README 就能得到完整服務：**Hermes 在 host 上抓 SK（含需登入）→ 容器索引 → IM 內檢索、關聯查找、摘要、下載 md/pdf、查看異常紀錄**。
> 本文件是規劃；尚未建立任何程式碼。

## 0. 分工（本版核心決策）

| | **Hermes agent（host）** | **Docker 容器（`sk-api`，單一服務）** |
|---|---|---|
| 職責 | 週排程比對 sitemap、搜尋／抓取 SK（md＋pdf）、**需登入 SK 的抓取**、失敗重試與異常紀錄、完整性檢查、週報推送 | 索引、**檢索**、**關聯 SK 查找**、**摘要／問答**、提供檔案下載、**唯讀**回報同步狀態 |
| 需要 | Chrome/Brave、Python venv、登入過的瀏覽器 profile、對 `data/` **寫入** | 對 `data/` **唯讀**；自己的 `index/`、`outbox/` 可寫；LLM provider（`.env`） |
| 不做 | 檢索與摘要邏輯（可用，但不是必經路徑） | **不含 Chromium、不抓取、不碰 Check Point 帳密** |

兩邊只透過 **資料目錄契約（§2）＋HTTP/MCP** 溝通 → 容器小、可重建；Hermes 端沿用你已驗證可過 WAF 的 host Chrome 流程（**不再需要容器內 Chromium 測試**）。

## 1. 現況盤點（已實測）

| 項目 | 現況 |
|---|---|
| 資料量 | 12,641 篇 md（74 MB）＋同數量 PDF（1.8 GB；單檔最大 32 MB，僅 2 篇 >8 MB、1 篇 >25 MB）；每篇開頭有 metadata 表（SK ID / Products / Versions / Category / Status / Last Modified / Source） |
| 公開 SK 抓取 | `~/.hermes/scripts/cpsk_*.py`：host 上 headless Chrome＋CDP 取 Next.js JSON → md（markitdown）＋pdf（Chrome print）；WAF 對一般 HTTP 回 403 |
| **需登入 SK** | `cpsk_auth_fetch.py`：用**人工登入過**的瀏覽器 profile（Brave）嗅探 session token，呼叫 `getSK/<id>` API；token 失效（`sso_unauthorized`）會重新取得。登入動作 `cpsk_login.sh` 需人工（帳密／MFA） |
| 狀態檔 | `.run/results.jsonl`、`TODO.md`、`SK_Category.md`、`_index.csv`；目前未完成僅 `sk1000505`（login_required） |
| 排程 | Hermes cron job `004ac1dcc2b7`：每週日 03:00、`no_agent: true`（純腳本）、**`catch_up: true`**（Mac 睡眠錯過會補跑，**不需自建補跑機制**） |
| **缺口 1** | 週腳本只抓「新 ID」＋「上次非 ok」，**不偵測既有 SK 更新**。sitemap 每筆都有 `<lastmod>`，與本地 `Last Modified` 12,621/12,641 一致，另有 **18 篇已更新**、6 篇新 ID |
| **缺口 2** | 失敗只有單一狀態，**無原因分類、重試次數、熔斷、完整性檢查**；與容器間沒有「通知索引更新」的機制 |
| **SK 間連結** | 6,908／12,641 篇含 SK 引用，共 23,671 條邊（18,595 條指向庫內）；**中位數僅 1 條**（很稀疏）；極端 hub：`sk92739`（cpinfo）被 2,706 篇引用、`sk168597` 1,281 篇 → 關聯查找不能只靠連結，且必須壓低 hub 權重；另有約 5,000 條邊指向**庫外 SK**（可回饋給 Hermes 去抓） |
| Hermes（host） | v1.0.3；gateway 平台：**discord ＋ api_server**；主模型 `z-ai/glm-5.3`（nous）、fallback 免費 nemotron；`mcp_discovery_timeout: 1.5`；`tool_output.max_bytes: 50000`；`platform_toolsets` 目前只列 `cli` |
| Hermes MCP 能力 | `mcp_servers.<name>`：`url`/`headers` 或 `command`/`args`/`env`（stdio）；`timeout`(120)、`connect_timeout`(60)、`lazy`、`tools.include/exclude`（glob） |
| Hermes 檔案傳送 | 工具回傳單獨一行 **`MEDIA:<本機路徑>`**，gateway 當附件送出；平台上傳上限不同（Hermes 內建 TTS 預設 Discord 10 MiB、Telegram 50 MiB） |

## 2. 資料目錄契約（Hermes 寫、容器讀）

```
data/                              ← SK_DATA_DIR（Obsidian vault、Claude Code 也讀這裡）
  Markdown/  PDF/                  檔名：`<skid> - <title>.md|.pdf`；md 首段為 metadata 表（格式不變）
  .run/results.jsonl               每篇最新結果（沿用，格式不變）
  .run/lastmod.json                新：{sk: sitemap lastmod}；缺值時以 md 內 `Last Modified` 為基線
  .run/events.jsonl                append-only 事件／異常紀錄（新）
  .run/failures.json               目前未解決的失敗與重試狀態（新）
  .run/last_report.md              最近一次同步報告（新）
  .run/fetch.lock                  Hermes 端單一寫入者鎖（新）
  SK_Category.md  TODO.md  _index.csv
index/sk.db                        容器私有；可隨時重建，不需備份
outbox/                            容器私有；IM 下載暫存，24h 清理
```
- **唯一寫入者是 Hermes 端腳本**；容器掛載 `data/` 為 `:ro`。
- **索引更新**：容器每 `SCAN_INTERVAL`（預設 300s）掃描檔案 mtime/size 做增量索引；Hermes 腳本結束時另外 `POST /reindex`（bearer）求即時。後者失敗不影響正確性。
- 現有 archiver 是直接寫檔（非 rename）→ **容器端索引器須略過 mtime <10 秒的檔案**；更新後檔名變動時以 SK ID 為主鍵取代索引、刪舊檔。
- 事件格式 `events.jsonl`：`ts, run_id, sk_id, stage, kind, http_status, attempt, duration_ms, message(≤500 字)`

| stage | kind |
|---|---|
| sitemap | `sitemap_http_error`、`sitemap_too_small` |
| fetch | `waf_403`、`http_5xx`、`http_error`、`timeout`、`no_result`、`not_found`、`deleted`、`chrome_crash`、`login_required`、`session_expired`、`login_profile_missing` |
| convert | `parse_error`、`empty_content`、`md_failed`、`pdf_failed`、`unknown_error` |
| verify | `md_pdf_mismatch`、`file_too_small`、`missing_metadata`、`orphan_file`（僅回報） |
| index | `reindex_notify_failed`（不影響正確性） |

`failures.json` 每筆：`sk_id, kind, first_seen, last_seen, attempts, next_retry, parked`。

## 3. Hermes 端（host）— 搜尋、抓取、登入

### 3.1 腳本（沿用你現有的，改寫成可重用）
- `sync.py`（由 `cpsk_weekly.py` 改寫）：sitemap `(id, lastmod)` → 待抓 = 新 ID ∪ `lastmod 日期 > 本地 Last Modified` ∪ 到期可重試的失敗 → 抓取 → verify → 重建 `SK_Category.md`/`TODO.md` → 通知容器。沿用「<1000 筆拒絕動作」防呆。
- 失敗策略：run 內指數退避 3 次；跨 run 每週重試最多 4 週後 `parked` 並列入 `TODO.md`；**熔斷**：最近 50 次請求 >20% 為 `waf_403` 即中止並標 `⚠ WAF blocked`。
- **verify**：md 數 = pdf 數 = `ok` 數；無 0 byte/異常小檔；md 皆有 metadata 表；sitemap ID 皆在 `results.jsonl`。
- `fetch.lock`：週排程與 IM 即時抓取共用同一個 Chrome/profile，不並行。

### 3.2 需登入 SK 的流程（人只做「登入」，其餘 Hermes）
1. 人工執行 `cpsk_login.sh`（開 headed 瀏覽器，**使用者自己輸入帳密／MFA**；帳密不經過 Hermes、不進容器、不進 repo），登入狀態存在專用 profile。
2. Hermes 的 `login_check()` 驗證 session 是否有效；有效 → `fetch_login_sk(ids)` 批次抓 `login_required` 清單（沿用 `cpsk_auth_fetch.py`）。
3. session 失效 → 工具回 `session_expired`，Hermes 在 IM 通知「請重新登入（執行 `cpsk_login.sh`）；待抓 N 篇」，不重試硬撞。
4. 週排程最後一步：若有 `login_required` 且 session 有效就自動抓；無效則只在週報提醒。

### 3.3 Hermes 的 host 端 MCP：`chkp_sk_fetch`（stdio，薄包裝）
不讓 Discord 會話使用通用 terminal，而是只開放有界工具：

| Tool | 用途 |
|---|---|
| `fetch_sk(ids, refresh=false)` | 抓指定公開 SK（md＋pdf），完成後通知容器索引；已存在且未過期則略過 |
| `fetch_login_sk(ids)` | 用已登入 profile 抓需登入 SK |
| `login_check()` | session 是否有效；無效時回登入指引 |
| `sync_now(dry_run=true)` | 立即執行一次增量同步（預設只預覽；`dry_run=false` 才實抓） |

「搜尋 SK」：先 `search_sk`（庫內）→ 庫內沒有才由 Hermes 用自己的 web/browser 工具到 support.checkpoint.com 找 SK 編號（**站內搜尋是否可被自動化需實測**；不行就請使用者提供 SK 編號或關鍵字，並用 sitemap 編號 `fetch_sk`）。
IM 流程：`search_sk` 無果 → 找到 SK 編號 → `fetch_sk` → 容器自動索引 → `get_sk`（由 Hermes 的模型摘要）。

## 4. 容器端 `sk-api`

### 4.1 MCP tools（唯讀＋摘要）

| Tool | 用途 |
|---|---|
| `search_sk(query, product?, version?, limit=8)` | 檢索：ID／標題／Last Modified／Status／命中章節／Source URL |
| `get_sk(sk_id, section?)` | 取全文或章節；單次 ≤ ~30 KB（Hermes `tool_output.max_bytes=50000`），超過回 `truncated`＋章節清單 |
| `related_sk(sk_id, limit=10, mode="all\|links\|similar")` | **關聯 SK**（§4.3） |
| `summarize_sk(sk_id, lang="zh-TW", style="brief\|detailed")` | **摘要**（§4.4），有快取 **（選用：需 `.env` 設 LLM；Hermes 不掛）** |
| `ask_sk(question, product?, version?)` | 檢索＋關聯擴充＋整理成含 `[skNNN]` 引用的回答；命中過低時拒答並列最接近項 **（選用：需 `.env` 設 LLM；Hermes 不掛）** |
| `get_sk_file(sk_id, format="md\|pdf\|both")` | 複製到 outbox 並回傳 `MEDIA:` 行（§4.5） |
| `recent_sk(days=7, product?)` | 近期新增／更新 |
| `sync_status(failures=false)` | **唯讀**讀取 `.run/*`：最近同步結果、未解決失敗、parked、待登入、**庫外被引用的 SK 候選（供 Hermes 去抓）** |

REST 對應：`/search /sk/{id} /related/{id} /summary/{id} /ask /files/{id}.{md|pdf} /status /failures /reindex /health`（皆 bearer；只綁 127.0.0.1）。

### 4.2 檢索
- Chunking：依 `##` 章節；chunk 前置 `sk-id｜title｜products｜versions`；metadata 存欄位供 `product=`/`version=` 過濾；過長章節再切 ~800 token。
- **P1 僅 FTS5 BM25**（精準命中 `fw ctl zdebug`、錯誤字串、SK ID、`R81.20`）；是否加向量由 P2 評測決定（≥80% hit@5 就不加；不足加多語 `bge-m3`＋RRF）。
- 中文提問 × 英文文件：BM25 對中文無效 → `ask_sk` 內部先用 LLM 改寫成英文關鍵字；Hermes 直接呼叫 `search_sk` 時由 tool description 要求英文關鍵字。

### 4.3 關聯 SK 查找
三種來源，分組回傳並標註原因：
1. **明確引用**：內文 `/results/sk/skNNN` 與 `skNNN` → 建 `links(src,dst)`，同時提供**被引用（backlinks）**。
2. **相似**：以該 SK 的標題＋Symptoms 關鍵詞做 BM25 "more like this"（若有 embedding 則併入），同 Products 加權、Versions 有交集加權。
3. **庫外引用**：被引用但未收錄 → 列出，供 Hermes `fetch_sk`。

**Hub 處理**（實測 `sk92739` 被 2,706 篇引用）：權重 ∝ 1/log(2+入度)；入度 >500 的 SK 不參與「相似」排序，另列「常用參考 SK（cpinfo、Recommended version…）」避免淹沒結果。
因中位數出邊僅 1，**沒連結的 SK 也要靠相似度給得出結果**，不可空手而回。

### 4.4 摘要與自訂 Provider
- **LiteLLM**，provider 全由 `.env` 決定（OpenAI-compatible、Anthropic、Ollama、自架 vLLM…）。
- 固定輸出結構：**一句話結論／症狀／原因／解法（指令原文保留）／適用版本／注意事項／相關 SK**。
- **防幻覺**：摘要中的 code span／指令必須逐字出現在原文，否則標記 `⚠ 未在原文找到` 並降級為直接引用原文章節。
- 長 SK（> ~12k token）分章節 map-reduce。
- **快取**：`summaries(sk_id, file_hash, model, prompt_ver, lang, style)`；SK 更新（hash 變）自動失效；不做全庫預先摘要（12.6k 篇成本不必要）。
- **未設定 LLM 時優雅降級**：`summarize_sk`/`ask_sk` 回 `LLM_NOT_CONFIGURED`，其餘工具照常；Hermes 可改用 `get_sk` 自己摘要。
- 可選 compose profile `local-llm`（Ollama）供離線使用。

```env
# --- 路徑 ---
SK_DATA_DIR=./data                  # 既有使用者改指向現有 archive 目錄
INDEX_DIR=./index
OUTBOX_DIR=/abs/host/path/outbox    # 絕對路徑、不可含空格；同一路徑也是 Hermes 看到的 MEDIA: 路徑（make init 預設 ~/.chkp-sk/outbox）
SCAN_INTERVAL=300
# --- 安全 ---
MCP_TOKEN=                          # make init 自動產生
# --- Provider（LiteLLM 格式）---
LLM_MODEL=anthropic/claude-sonnet-5-5   # openai/… 、ollama/qwen3 、openai/<自架>
LLM_API_BASE=
LLM_API_KEY=
LLM_SUMMARY_MODEL=                  # 可選：摘要用較便宜模型
SUMMARY_LANG=zh-TW
# --- P2 評測不足才需要 ---
EMBED_MODEL=
EMBED_API_BASE=
# --- IM 檔案 ---
IM_MAX_FILE_MB=10                   # 超過只送 md＋官方連結
```

### 4.5 `get_sk_file` 與 `MEDIA:`
容器路徑 ≠ host 路徑，原檔名長且含空格 → 複製到 outbox 並改短名（`sk123456.pdf`），回 `MEDIA:${HOST_OUTBOX_DIR}/sk123456.pdf`。超過 `IM_MAX_FILE_MB` 只回 md＋Source URL 並說明。前提：Hermes gateway 與 outbox 同機（否則以相同絕對路徑掛載）。**P1 必驗**：Discord 實際收到 md/pdf 附件，且 `MEDIA:` 行未被模型改寫。

## 5. compose（只有一個服務）

```yaml
services:
  sk-api:
    build: ./api            # python:3.12-slim + fastapi + litellm + mcp（無 Chromium）
    env_file: .env
    volumes:
      - "${SK_DATA_DIR}:/data:ro"
      - "${INDEX_DIR:-./index}:/index"
      - "${OUTBOX_DIR:-./outbox}:/outbox"
    ports: ["127.0.0.1:8765:8765"]
    extra_hosts: ["host.docker.internal:host-gateway"]
    healthcheck: { test: ["CMD","curl","-fs","localhost:8765/health"], interval: 30s }
    restart: unless-stopped
    logging: { driver: json-file, options: { max-size: "10m", max-file: "5" } }
  ollama:                   # 可選：docker compose --profile local-llm up
    image: ollama/ollama
    profiles: ["local-llm"]
    volumes: ["ollama:/root/.ollama"]
volumes: { ollama: {} }
```
`/health` 回報：索引篇數 vs md 篇數（漂移）、LLM 是否可達（非致命）、距上次成功同步天數（>8 天為 warning，非致命）。

## 6. Hermes 設定建議

```yaml
# ~/.hermes/config.yaml
mcp_servers:
  chkp_sk:                          # 容器（HTTP）；底線避免工具名含 "-"
    url: http://127.0.0.1:8765/mcp
    headers: { Authorization: "Bearer <MCP_TOKEN>" }
    timeout: 120
    connect_timeout: 15
    tools:
      include: [search_sk, get_sk, related_sk, get_sk_file, recent_sk, sync_status]   # summarize_sk/ask_sk 為選用，已有 Hermes 時不掛
  chkp_sk_fetch:                    # host（stdio），抓取／登入
    command: ~/.hermes/venvs/cpsk/bin/python3.12
    args: [~/.hermes/scripts/chkp_fetch_mcp.py]
    env: { SK_DATA_DIR: "<abs>", SK_API_URL: "http://127.0.0.1:8765", SK_API_TOKEN: "<MCP_TOKEN>", BROWSER_PROFILE: "<abs>" }
    timeout: 600                    # 批次抓取
    tools:
      include: [fetch_sk, fetch_login_sk, login_check, sync_now]
```
1. **`mcp_discovery_timeout: 1.5`**：容器尚未 ready 時 tools 會缺席。順序＝先 `make up` 等 healthy 再重啟 gateway；仍偶發缺失則 `lazy: true`（需先成功連線一次）。
2. **`platform_toolsets` 目前只列 `cli`**：要確認 Discord 會話看得到兩個 MCP 的 tools（P1 驗收項），**不要為此開 terminal**。
3. **cron**：沿用並升級既有 `004ac1dcc2b7`（`script`→新 `cpsk_weekly.sh`，`no_agent: true`，`catch_up: true` 已有）；腳本 stdout 即週報（含異常；有熔斷／verify 失敗／session 失效時標題加 `⚠`）。不另建第二個週報 job。
4. **模型**：主模型與 fallback 都需穩定 tool-calling；fallback 品質較差，所以摘要交給容器端（固定 prompt＋provider 可控），Hermes 只負責呼叫工具與轉述。
5. **SOUL／skill**（`hermes/skills/chkp-sk.md`）：
   - 查詢：`search_sk`（模糊時換 2–3 組同義英文關鍵字）→`get_sk`→由 Hermes 整理；**不得憑記憶補 SK 內容**。
   - 「相關／還有哪些 SK」→ `related_sk`。「給我 PDF/md」→ `get_sk_file`，`MEDIA:` 行原樣輸出。
   - 庫內沒有 → 找 SK 編號 → `fetch_sk` →（若 `login_required`）`login_check`→`fetch_login_sk`/請使用者登入。
   - 「同步正常嗎／哪些下載失敗」→ `sync_status(failures=true)`，依 kind 分組。
   - 回覆格式：`**結論**／症狀／原因／解法（指令 code block）／適用版本（⚠ Status 非 Approved 或 >2 年未更新要標示）／來源 skNNN＋URL`；重點 ≤15 行，超過給結論＋連結並問要展開哪一篇。
6. 專用 profile／skill 避免污染通用助理（是否能依頻道路由依版本確認）。`config.yaml` 含 token，`chmod 600`。

## 7. 參考 repo 結構與全新使用者流程

```
chkp-sk-assistant/
├─ docker-compose.yml  .env.example  Makefile  README.md
├─ api/             Dockerfile, app/（indexer, search, related, summarize, mcp, files, status）
├─ hermes/
│   ├─ scripts/     sync.py, cpsk_archive.py, cpsk_auth_fetch.py, cpsk_login.sh, verify.py,
│   │               chkp_fetch_mcp.py, cpsk_weekly.sh（皆由現有腳本移植）
│   ├─ skills/      chkp-sk.md
│   ├─ config.snippet.yaml, cron.job.json
│   └─ install.sh   預設只 print；--apply 備份後複製 scripts、建 venv、寫入 config.yaml
├─ clients/         claude-code.mcp.json, obsidian.md, CLAUDE.md
├─ tests/           smoke.sh, eval/questions.yaml（檢索／關聯／摘要評測）
├─ docs/            troubleshooting.md（依 §2 每個 kind 對照處理）
└─ data/ index/ outbox/   （.gitignore）
```
1. `cp .env.example .env && make init`（產 token、檢查 Docker／連接埠／outbox 路徑無空格）
2. `make up`
3. `make hermes`（印出填好的設定）→ `hermes/install.sh --apply`（需 host 有 Chrome/Brave、Python 3.12）
4. `make seed`：`import`（**既有使用者預設**：驗證並索引現有 md/pdf）／`sample`（~200 篇，約 10 分鐘體驗）／`full`（全量，依現有速率估約 4–6 小時，可中斷續跑；P0 實測修正）。`sample`/`full` 由 **host 腳本**執行。
5. （選用）需登入 SK：`cpsk_login.sh` 登入一次。
6. `make doctor`：Docker／資料目錄／`/health`／MCP handshake／LLM ping／同步狀態＋verify／Hermes config 含兩個 MCP／outbox 路徑／host Chrome 抓 1 篇測試 SK／登入 session 狀態，✅/❌＋修復指令。

`make` 目標：`init up down seed sync reindex status failures doctor hermes llm-test logs`。

## 8. 階段與驗收

| # | 工作 | 驗收 |
|---|---|---|
| **P0 ✅（已完成，見 tests/test_sync.py）** | Hermes 端：移植腳本、`sync.py` 加 lastmod 偵測、events/failures/熔斷/verify/lock、`--dry-run`（**不需任何容器 Chromium 測試**） | `--dry-run` 列出 18 篇更新＋6 篇新 ID；人為製造斷網／壞檔後各 kind 被正確記錄、重試、parked |
| **P1 ✅ 完成（容器、Hermes 掛載、Discord 工具實測均通過）** | `sk-api`：FTS5 索引（掃描＋`/reindex`）、`search_sk` `get_sk` `get_sk_file` `recent_sk` `sync_status`；Hermes 掛 `chkp_sk`；MEDIA 驗證 | Discord 中文問 5 題得到重點＋連結；要 PDF 收得到附件（含 >8 MB 降級）；Discord 看得到 tools；全量索引 <10 分鐘；Hermes 新抓一篇後 ≤5 分鐘可被搜尋 |
| **P2 ✅ 完成**（`related_sk`、`links` 表、`tests/eval.py`；評測 30 題 hit@5=87%：貼近標題 20/20、模糊改寫 6/10，達標故**不加 embedding**；模糊問法由 skill 要求 Hermes 先改寫成多組英文關鍵字，P3 `ask_sk` 內建改寫；若實際使用常 miss 再加 `bge-m3`＋RRF） | `related_sk`（連結圖＋相似＋hub 處理）；30 題檢索評測 | 抽測 20 篇：無連結 SK 也有合理關聯；cpinfo 類 hub 不佔前列；hit@5 ≥80%（不足才加 embedding） |
| **P3 ✅ 選用（已有 Hermes 時不需要）**：程式與假 LLM 端到端驗證完成，**預設不啟用、不掛進 Hermes**（Hermes 的模型自己做摘要與關鍵字改寫）；僅在不經 Hermes 獨立使用時於 `.env` 設 `LLM_MODEL`，再跑 `make llm-test` | `summarize_sk`／`ask_sk`＋LiteLLM provider＋快取＋逐字檢查；`make llm-test` | 換 `LLM_MODEL` 重啟即可換 provider；10 篇摘要人工抽查指令無誤；更新 SK 後快取失效；未設 LLM 時優雅降級 |
| **P4 ✅ 完成**（`auth_fetch.py --check`/session 失效不無限重試、`sync.py --login`、`sk_login.sh`、`hermes/mcp/chkp_fetch_mcp.py`；真實公開 SK 抓取已用 sk1000310／sk92447 在暫存目錄驗證；**新 payload 格式（products 為 dict、日期 `Oct 23, 2026`、無 versions）已加 `normalize_meta`**；已掛進 Hermes，Discord 實測（同步狀態、關聯、sync_now 預覽、fetch_sk）通過；**登入抓取 sk1000505 已驗證**：登入視窗（port 9333）session 有效，md＋pdf 入庫、`failures.json` 清空、容器 15 秒內可搜尋） | Hermes 端 `chkp_sk_fetch`（`fetch_sk` `fetch_login_sk` `login_check` `sync_now`）＋skill；IM 實測「庫外 SK→抓取→摘要」「login_required→抓取」「session 過期→通知登入」 | `sk1000505` 登入後成功入庫並可被搜尋；session 過期時 IM 收到明確指引 |
| **P5 ✅ 完成**（真實同步已跑：新增 5、更新 23＋登入 7 篇入庫，失敗紀錄清空，容器索引一致 12,648；cron job 沿用 `004ac1dcc2b7`，`~/.hermes/scripts/cpsk_weekly.sh` 改為指向 repo `hermes/scripts/cpsk_weekly.sh` 的 shim，舊版備份在 `~/.chkp-sk/backup-pre-p5/`；`deliver` 已改為 Discord home channel（原 `origin` 投遞失敗），手動觸發一次 `delivery=delivered`（原 jobs.json 備份：`jobs.json.before-deliver`）；沿途修掉 3 個 bug：`--force` 被 archiver 吞掉、macOS 大小寫不分造成改標題誤刪新檔、verify 區分大小寫） | 升級既有 cron job `004ac1dcc2b7`、週報含異常、`docker compose up -d` 開機自啟 | 隔週日自動執行（含錯過補跑）並在 IM 收到週報 |
| **P6 ✅ 完成** | **全新環境驗證**：乾淨資料夾＋乾淨 Hermes（`HERMES_HOME` 指到空目錄）＋另一個埠（`SK_PORT=18765`），只照 README 走完：`make init → up → fetch-venv → hermes-install --apply → doctor`，19 項通過（唯一 WARN＝尚無週報）；`sync` 公開抓取 sk1000310 後 `search_sk`／`get_sk`／`related_sk`／`get_sk_file`(MEDIA)／`sync_status` 皆正常。**沿途修掉 5 個問題**：Makefile 把 `.env` 行尾空白帶進 `INDEX_DIR`（容器曾掛到 `index   ` 目錄，已搬回 `./index`）、首次 `make init` 因 make 預先展開而失敗、`.env` 含空格路徑、只有 md/pdf 沒有 `results.jsonl` 時 `sync` 會把 12,646 篇全當新增（新增 `adopt_existing` 收編＋測試）、repo 的 skill 落後 Hermes 實際使用版（併回 v1.1.0）。新增 `make doctor`（`--login` 測登入視窗）、`hermes/install.py`（預覽／`--apply`，保留註解並備份）、`SK_PORT`、`README.md`、`docs/troubleshooting.md`（每個 kind）、`clients/`。**未驗證**：乾淨 Hermes 的 IM 對話（沒有第二個 gateway／模型金鑰，改以 MCP 直接呼叫等效驗證）；登入抓取在乾淨環境因登入視窗 session 已過期而回報 session_expired（訊息正確，需你重新登入後再測） | `make doctor` 全綠，IM 完成：檢索、關聯、摘要（由 Hermes 模型做）、下載 md/pdf、抓取（含登入）、查失敗清單 |

**完成定義**：P6 通過，且 `docs/troubleshooting.md` 涵蓋每個 kind。

## 9. 風險

- **host 相依**：Hermes 端依賴 host 的 Chrome/Brave 與路徑（現為 macOS）；repo 以 env 設定路徑，Linux 需自備 Chrome。
- **session 過期**：登入無法自動化（也不應該），靠 `login_check`＋IM 通知；週報列出待抓篇數。
- **索引一致性**：Hermes 寫、容器讀；以 rename 原子寫入＋定期掃描補償；`/health` 回報漂移。
- **摘要品質／成本**：固定 prompt＋逐字檢查＋快取；不全庫預摘要；`LLM_SUMMARY_MODEL` 可降成本。
- **站內搜尋可否自動化**未知：退路＝以 SK 編號／sitemap 為準，由使用者提供編號。
- **Hermes 版本差異**（toolset、`MEDIA:`、profile 路由）以實測為準，記入 troubleshooting。
- **機密**：`.env`、`config.yaml` 不進版控；服務只綁 127.0.0.1；帳密只存在使用者登入的瀏覽器 profile。

## 10. 刻意不做

容器內抓取／瀏覽器、獨立向量庫服務、全庫預先摘要、多使用者權限、PDF 內容索引（md 已含全文）、讓 IM 會話使用通用 terminal、自動輸入帳密。
