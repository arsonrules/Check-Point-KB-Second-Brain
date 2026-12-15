# Check Point SK Assistant（繁體中文）

[English](README.md) · [疑難排解](docs/troubleshooting.md)（英文）· [設計紀錄](docs/design.md) · MIT 授權

把你自己下載的 **Check Point SecureKnowledge（SK）** 變成可檢索的知識庫，在聊天軟體（Discord、Telegram、Slack…）、Claude Code、Obsidian 裡直接問。

* **Hermes agent**（跑在你的機器上）負責抓 SK（Markdown＋PDF，含需登入的）與每週更新。
* **`sk-api` 容器**用 SQLite FTS5 建索引，透過 MCP 提供：檢索、讀取、關聯 SK、檔案投遞、同步狀態。
* 在聊天裡問「升級後 ClusterXL failover 一直抖動怎麼辦？」，會得到附 SK 編號、適用版本與連結的重點；要 PDF 就以附件送出。

架構圖見英文版。容器內沒有瀏覽器、沒有 Check Point 帳密、沒有抓取邏輯；登入由**你**在瀏覽器視窗自己完成，Hermes 與容器都看不到密碼與 MFA。

## 請先閱讀（法律與範圍）

本專案是非官方的社群專案，**與 Check Point 無關，也未獲其背書**。SK 內容屬於 Check Point：本 repo 不含任何 SK 內容，你下載的內容不得再散布。
你須自行遵守 Check Point 的使用條款，並確認你有權存取所抓取的需登入內容。抓取程式有速率限制，遇到 WAF 封鎖會停止，請勿調得更激進。
摘要與回答可能有誤，在正式環境的防火牆上動手前請核對引用的 SK。軟體依現狀提供（見 [LICENSE](LICENSE)）。

## 需求

| 項目 | 說明 |
|---|---|
| Docker（Compose v2） | macOS／Windows 用 Docker Desktop，Linux 用 Docker Engine |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent) | 以 **v1.0.3** 開發與測試；支援的聊天平台皆可 |
| Hermes 用的 LLM provider | 自己的 API key、OpenRouter、Nous Portal、本機模型…（在 Hermes 設定，不在本專案） |
| Python 3.12 | host 端抓取腳本用（`make fetch-venv`） |
| Chrome／Chromium／Brave | 無頭抓取、轉 PDF、登入視窗。偵測不到時設 `CHROME_BIN`／`SK_BROWSER_BIN` |
| `make`、`curl`、`git` | |

只在 **macOS** 測過。Linux 應可運作（瀏覽器路徑會自動偵測）但未測；Windows 請用 WSL2（未測）。

## 安裝

### 1. 取得程式碼與 Docker

```bash
git clone https://github.com/arsonrules/Check-Point-KB-Second-Brain.git && cd Check-Point-KB-Second-Brain
```

Docker 安裝：<https://docs.docker.com/get-docker/>。Docker Desktop 請勾「*Settings > General > Start Docker Desktop when you sign in*」，重開機後服務才會自動回來（容器本身已設 `restart: unless-stopped`）。

### 2. 安裝 Hermes Agent 並選模型

`hermes --version` 已可用就跳過。

```bash
curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash     # Linux、macOS、WSL2
source ~/.zshrc     # 或 ~/.bashrc，讓 hermes 進 PATH
hermes model        # 選 LLM provider 與模型（需要 tool calling 表現好的模型）
hermes              # 在終端機打個招呼確認可用
```

Windows 原生安裝、Docker 等其他方式請見 [Hermes README](https://github.com/NousResearch/hermes-agent) 與[文件](https://hermes-agent.nousresearch.com/docs/)。Hermes 的資料都在 `~/.hermes`。

### 3. 把聊天平台接到 Hermes

Hermes 用一個 *gateway* 行程連接你的聊天軟體。任何它支援的平台都能用；這裡以本專案實際開發與測試的 Discord 為例。
Telegram、Slack、Signal、WhatsApp、Matrix 等請執行 `hermes gateway setup` 照提示做，或看 [Hermes 文件](https://hermes-agent.nousresearch.com/docs/)（User Guide > Messaging）。

**Discord**（摘自 Hermes 的 Discord 指南；Discord 介面若改版以 Hermes 文件為準）：

1. 開 [Discord Developer Portal](https://discord.com/developers/applications) > **New Application**，取個名字。
2. **Bot** 分頁：**Public Bot** 開（使用 Discord 提供的邀請連結需要），**Require OAuth2 Code Grant** 關。
3. 同頁 **Privileged Gateway Intents**：開啟 **Message Content Intent** 與 **Server Members Intent** 並儲存。Message Content 沒開，bot 永遠不會上線。
4. **Reset Token**，複製 bot token（只顯示一次；當密碼保管，不要進版控）。
5. 邀請 bot：*Installation* 分頁 > Guild Install，scopes 選 `bot`＋`applications.commands`，權限至少 View Channels、Send Messages、Embed Links、**Attach Files**（送 PDF 需要）、Read Message History
   （建議再加 Create Public Threads、Send Messages in Threads、Add Reactions）。開啟安裝連結加入你的伺服器。
6. Discord **設定 > 進階 > 開發者模式**開啟，對自己按右鍵 > **複製使用者 ID**；對放週報的頻道按右鍵 > **複製頻道 ID**。
7. 設定 Hermes：用精靈（`hermes gateway setup` > Discord，貼上 token），或手動編輯 `~/.hermes/.env`：

   ```bash
   DISCORD_BOT_TOKEN=<步驟 4 的 token>
   DISCORD_ALLOWED_USERS=<你的使用者 ID>            # 逗號分隔；沒設白名單就沒有人能用
   DISCORD_HOME_CHANNEL=<放週報的頻道 ID>           # 選填但方便
   ```
8. 啟動 gateway：`hermes gateway run`（前景），或 `hermes gateway install` 裝成登入時自動啟動的服務。
   在伺服器頻道要 `@提及` bot（私訊不用）。

先傳訊息確認 bot 會回應，再繼續。

### 4. 啟動 SK 服務

```bash
make init            # 產生 .env（隨機 MCP token、你的 uid、outbox 路徑）。接著編輯 .env：設定 SK_DATA_DIR
make up              # 建置並啟動容器；make status 應顯示 "ok":true
make fetch-venv      # 建抓取腳本與 chkp_sk_fetch MCP 用的 Python venv
```

`SK_DATA_DIR` 是放 `Markdown/` 與 `PDF/` 的資料夾（路徑可含空格；`OUTBOX_DIR` 不可含空格）。
已有檔名為 `skNNNN - 標題.md/.pdf` 的檔案庫就指過去，幾分鐘內完成索引；第一次同步會收編這些檔案，不會整批重抓。

### 5. 接進 Hermes

```bash
make hermes-install                                              # 預覽：列出會改什麼，不寫入
make hermes-install ARGS="--apply --deliver discord:<頻道 ID>"      # 或 --deliver discord 用 DISCORD_HOME_CHANNEL
hermes gateway restart                                           # gateway 啟動時才載入 MCP server
make doctor                                                      # 應全為 OK
```

`--apply` 會先備份 `~/.hermes/config.yaml`，再（保留你的註解與既有設定）寫入：

| 內容 | 位置 | 用途 |
|---|---|---|
| MCP server `chkp_sk`（HTTP＋bearer token） | `config.yaml` > `mcp_servers` | 讀取端：`search_sk get_sk related_sk get_sk_file recent_sk sync_status` |
| MCP server `chkp_sk_fetch`（stdio，用本 repo 的 venv） | `config.yaml` > `mcp_servers` | 寫入端：`fetch_sk fetch_login_sk login_check sync_now` |
| Skill `chkp-sk` | `~/.hermes/skills/chkp-sk/SKILL.md` | 教 Hermes 怎麼回答、用什麼格式、不得憑記憶回答 |
| 每週排程 | `hermes cron`（週日 03:00、不呼叫 LLM、停機後補跑） | 跑 `hermes/scripts/sync.py`，報告送到 `--deliver`。請用 `discord:<id>` 這類平台目標，**不要用 `origin`**（排程沒有來源聊天） |

想手動改：`make hermes` 會印出填好的設定片段，skill 在 `hermes/skills/chkp-sk/SKILL.md`。沒加 `--apply` 時 `make hermes-install` 不會動 `~/.hermes`。

### 6. 填入知識庫

* 已有檔案庫：不用做任何事（步驟 4）。
* 從零開始：`make sync ARGS="--dry-run"` 預覽；`make sync ARGS="--limit 200"` 抓 200 篇樣本（約 10 分鐘）；
  `make sync` 全量（約 12,600 篇，數小時，可中斷續跑）。也可以對 Hermes 說「立刻同步」。

### 7. 在聊天裡試試

問你的 bot（伺服器頻道要提及它）：「用 SK 知識庫查 ClusterXL cluster flapping 的 SK 怎麼說？」
應看到呼叫 `search_sk`／`get_sk`，並得到附 SK 編號的回答。bot 不認得這些工具時：`hermes gateway restart`，再 `make doctor`。

### 8. 選用：需登入的 SK

部分 SK 要登入才看得到。`make login` 會開一個專用瀏覽器視窗（本機除錯埠 9333，只綁 127.0.0.1）。
**你自己**在裡面登入 Check Point（含 MFA）並保持視窗開著。之後對 Hermes 說「抓 sk1000505」：公開的直接抓，需登入的走這個視窗（`login_check`／`fetch_login_sk`）。
session 過期時 Hermes 會請你重新登入，不會要帳密。`make doctor ARGS=--login` 可測試登入狀態。

## 使用方式

| 你說 | 發生什麼 |
|---|---|
| 「升級後 ClusterXL failover 一直抖動怎麼辦？」 | `search_sk`（Hermes 會換 2–3 組英文關鍵字）→ `get_sk` → 結論、原因、解法、適用版本、來源 |
| 「這篇還有哪些相關 SK？」 | `related_sk`：引用／被引用／內容相似；cpinfo 這類 hub 另外列 |
| 「給我 sk12345 的 PDF／md」 | `get_sk_file` → 附件（>10 MB 改給官方連結） |
| 「這週有什麼更新？」 | `recent_sk` |
| 「同步正常嗎？哪些失敗？」 | `sync_status`，依失敗類型分組（見[疑難排解](docs/troubleshooting.md)） |
| 「庫裡沒有 sk99999，幫我抓」 | `fetch_sk`；需登入則 `login_check` → `fetch_login_sk` 或請你登入 |
| 「立刻同步」 | `sync_now` 先預覽（dry run），你確認才真的跑 |

Claude Code 與 Obsidian 設定見 [`clients/`](clients/)。

## 每週更新

週日 03:00：讀 sitemap 的 `lastmod` → 抓新增與有更新的 SK（md＋pdf）→ 驗證檔案 → 通知容器重新索引 → 送出報告（新增／更新數、失敗類型、待登入篇數、verify 結果）。
WAF 封鎖超過一批的 20% 會中止（熔斷）。每次異常寫進 `SK_DATA_DIR/.run/events.jsonl`，未解決的在 `failures.json`。

## 指令

| 指令 | 用途 |
|---|---|
| `make doctor` | 檢查所有環節並附修復指令（`ARGS=--login` 另測登入視窗） |
| `make status`／`make failures` | 索引狀態／同步與失敗摘要 |
| `make sync ARGS="--dry-run"` | 預覽下一次同步 |
| `make reindex` | 要求容器立刻重新掃描 |
| `make logs`／`make up`／`make down` | 日誌／啟動／停止 |
| `make login` | 開登入視窗 |
| `make hermes`／`make hermes-install` | 印出 Hermes 設定片段／預覽或套用 Hermes 設定 |
| `make test`／`make smoke` | 單元測試（離線）／對執行中容器的端對端檢查 |

## 設定（`.env`）

`SK_DATA_DIR`、`INDEX_DIR`、`OUTBOX_DIR`（不可含空格）、`SK_PORT`（預設 8765，只綁 127.0.0.1）、`MCP_TOKEN`、`SCAN_INTERVAL`、`IM_MAX_FILE_MB`。
一律以資料讀取，不要 `source`。選用的 `LLM_*` 讓 `summarize_sk`／`ask_sk` 可在**沒有 Hermes** 時獨立使用（SK 文字會送到該 provider）；有 Hermes 用它的模型即可，留空。

## 安全

* 服務只綁 127.0.0.1，MCP 需 bearer token。`.env` 與 `~/.hermes/config.yaml` 含此 token：維持 `chmod 600` 並勿進 git（`.gitignore` 已排除 `.env`）。
* 容器以唯讀掛載資料，沒有任何 Check Point 帳密。
* Check Point 登入只發生在你操作的瀏覽器視窗；Hermes 被指示永不索取密碼或 MFA。
* 限制誰能對 bot 說話（`DISCORD_ALLOWED_USERS` 或其他平台的等效設定）：能用 bot 的人就能讀你的知識庫並觸發抓取。

## 目錄

`api/` 容器 · `hermes/` host 端（`scripts/` 同步與抓取、`mcp/` stdio 工具、`skills/`、`install.py`、`config.snippet.yaml`）· `tools/doctor.py` · `clients/` · `docs/` · `tests/` · `.github/workflows/ci.yml`。

## 授權

[MIT](LICENSE)。Check Point、SecureKnowledge 等名稱為其所有者之商標。
