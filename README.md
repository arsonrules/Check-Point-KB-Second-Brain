# Check Point SK Assistant

[繁體中文](README.zh-TW.md) · [Troubleshooting](docs/troubleshooting.md) · [Design record](docs/design.md) · MIT licensed

Turn your own copy of **Check Point SecureKnowledge (SK)** into a searchable knowledge base you can ask from chat
(Discord, Telegram, Slack, …), from Claude Code, or from Obsidian.

* **Hermes agent** (on your machine) fetches SK articles as Markdown + PDF, including login-walled ones, and runs the weekly update.
* **`sk-api` container** indexes the files (SQLite FTS5) and serves them over MCP: search, read, related SKs, file delivery, sync status.
* Ask in chat: *"ClusterXL failover keeps flapping after upgrade, what do the SKs say?"* and get a short answer with SK numbers, affected versions and links. Ask for the PDF and it arrives as an attachment.

```
      Chat (Discord, Telegram, ...)        Claude Code / Obsidian
                  │                                  │
               Hermes ───── MCP over HTTP ─────►  sk-api container (data mounted read-only)
   host side: fetch, login, weekly cron           search_sk  get_sk  related_sk  get_sk_file
   fetch_sk  fetch_login_sk                       recent_sk  sync_status      (SQLite FTS5 index)
   login_check  sync_now
                  │  the only writer
                  ▼
        SK_DATA_DIR  =  Markdown/  PDF/  .run/ (sync log, failure list, weekly report)
```

The container has no browser, no Check Point credentials and no fetch logic. Login happens in a browser window **you** sign in to;
neither Hermes nor the container ever sees your password or MFA code.

## Read this first (legal and scope)

This is an unofficial, community project. It is **not affiliated with or endorsed by Check Point**. SK content is Check Point's:
this repository contains none of it and you must not republish what you download. You are responsible for complying with
Check Point's terms of use and for having the right to access any login-walled content you fetch. The fetcher is rate limited and
stops on WAF blocks; do not tune it to be more aggressive. Summaries and answers can be wrong: check the cited SK before acting on a production firewall.
The software is provided as is (see [LICENSE](LICENSE)).

## Requirements

| Need | Notes |
|---|---|
| Docker with Compose v2 | Docker Desktop (macOS/Windows) or Docker Engine (Linux) |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent) | developed and tested with **v1.0.3**; any chat platform it supports |
| An LLM provider for Hermes | your own key, OpenRouter, Nous Portal, a local model, … (configured in Hermes, not in this project) |
| Python 3.12 | for the host-side fetch scripts (`make fetch-venv`) |
| Chrome, Chromium or Brave | headless fetching/PDF and the login window. Set `CHROME_BIN` / `SK_BROWSER_BIN` if it is not auto-detected |
| `make`, `curl`, `git` | |

Tested on **macOS**. Linux should work (browser paths are auto-detected) but is untested. On Windows use WSL2 (untested).

## Installation

### 1. Get the code and Docker

```bash
git clone https://github.com/arsonrules/Check-Point-KB-Second-Brain.git && cd Check-Point-KB-Second-Brain
```

Install Docker from <https://docs.docker.com/get-docker/>. On Docker Desktop enable *Settings > General > Start Docker Desktop when you sign in*
so the service comes back after a reboot (the container itself uses `restart: unless-stopped`).

### 2. Install Hermes Agent and pick a model

Skip this if `hermes --version` already works.

```bash
curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash     # Linux, macOS, WSL2
source ~/.zshrc     # or ~/.bashrc, so `hermes` is on PATH
hermes model        # choose your LLM provider and model (needs a model that is good at tool calling)
hermes              # say hello in the terminal to confirm it works
```

Native Windows installer, Docker and other options: see the [Hermes README](https://github.com/NousResearch/hermes-agent)
and [docs](https://hermes-agent.nousresearch.com/docs/). Everything Hermes keeps lives in `~/.hermes`.

### 3. Connect a chat platform to Hermes

Hermes has one *gateway* process that connects to your chat apps. Any platform works; Discord is walked through here because
it is what this project was built and tested with. For Telegram, Slack, Signal, WhatsApp, Matrix and the rest run `hermes gateway setup` and follow
its prompts, or read the per-platform page in the [Hermes docs](https://hermes-agent.nousresearch.com/docs/) (User Guide > Messaging).

**Discord** (summary of the Hermes Discord guide; the Hermes docs are authoritative if Discord changes its UI):

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) > **New Application**, give it a name.
2. **Bot** tab: set **Public Bot** ON (needed for the Discord-provided invite link) and **Require OAuth2 Code Grant** OFF.
3. Same tab, **Privileged Gateway Intents**: turn **Message Content Intent** and **Server Members Intent** ON and save. If Message Content is off the bot never comes online.
4. **Reset Token** and copy the bot token (shown once; treat it like a password, never commit it).
5. Invite the bot: *Installation* tab > Guild Install, scopes `bot` + `applications.commands`, permissions View Channels, Send Messages, Embed Links, **Attach Files** (needed to deliver PDFs), Read Message History
   (+ Create Public Threads, Send Messages in Threads, Add Reactions recommended). Open the install link and add it to your server.
6. Discord **Settings > Advanced > Developer Mode** ON, then right-click yourself > **Copy User ID**, and right-click the channel for reports > **Copy Channel ID**.
7. Configure Hermes, either with the wizard (`hermes gateway setup` > Discord, paste the token) or by hand in `~/.hermes/.env`:

   ```bash
   DISCORD_BOT_TOKEN=<token from step 4>
   DISCORD_ALLOWED_USERS=<your user id>          # comma-separated; without an allowlist nobody can use the bot
   DISCORD_HOME_CHANNEL=<channel id for weekly reports>   # optional but handy
   ```
8. Start the gateway: `hermes gateway run` (foreground), or `hermes gateway install` to run it as a login service.
   In a server channel you must `@mention` the bot (DMs need no mention).

Send the bot a message to confirm it answers before you continue.

### 4. Start the SK service

```bash
make init            # creates .env (random MCP token, your uid, outbox path). Then edit .env: set SK_DATA_DIR
make up              # builds and starts the container; `make status` should print "ok":true
make fetch-venv      # Python venv for the fetch scripts and the chkp_sk_fetch MCP server
```

`SK_DATA_DIR` is the folder holding `Markdown/` and `PDF/` (the path may contain spaces; `OUTBOX_DIR` may not).
If you already have an archive named `skNNNN - <title>.md/.pdf`, point `SK_DATA_DIR` at it and it is indexed within minutes;
the first sync adopts those files instead of downloading everything again.

### 5. Wire it into Hermes

```bash
make hermes-install                                              # preview: shows what would change, writes nothing
make hermes-install ARGS="--apply --deliver discord:<channel id>"   # or --deliver discord to use DISCORD_HOME_CHANNEL
hermes gateway restart                                           # the gateway loads MCP servers at start
make doctor                                                      # everything should be OK
```

`--apply` first backs up `~/.hermes/config.yaml`, then (keeping your comments and existing entries):

| What | Where | Purpose |
|---|---|---|
| MCP server `chkp_sk` (HTTP, bearer token) | `config.yaml` > `mcp_servers` | read side: `search_sk get_sk related_sk get_sk_file recent_sk sync_status` |
| MCP server `chkp_sk_fetch` (stdio, runs from this repo's venv) | `config.yaml` > `mcp_servers` | write side: `fetch_sk fetch_login_sk login_check sync_now` |
| Skill `chkp-sk` | `~/.hermes/skills/chkp-sk/SKILL.md` | teaches Hermes how to answer, in what format, and never to answer from memory |
| Weekly job | `hermes cron` (Sundays 03:00, no LLM, catches up after downtime) | runs `hermes/scripts/sync.py` and delivers the report to `--deliver`. Use a platform target such as `discord:<id>`, **not** `origin` (a cron job has no origin chat) |

Prefer to edit by hand? `make hermes` prints the filled-in snippet, and the skill is `hermes/skills/chkp-sk/SKILL.md`.
`make hermes-install` only touches `~/.hermes` when you pass `--apply`.

### 6. Fill the knowledge base

* Existing archive: nothing to do (step 4).
* Starting empty: `make sync ARGS="--dry-run"` previews; `make sync ARGS="--limit 200"` fetches a 200-article sample (~10 min);
  `make sync` fetches everything (~12,600 articles, several hours, safe to interrupt and rerun). You can also tell Hermes "run the sync now".

### 7. Try it in chat

Ask your bot (mention it in a server channel): *"Use the SK knowledge base: what does SK for ClusterXL cluster flapping say?"*
You should see tool calls to `search_sk` / `get_sk` and an answer with SK numbers. If the bot does not know the tools, run `hermes gateway restart`, then `make doctor`.

### 8. Optional: login-walled SKs

Some SKs are only visible when signed in. `make login` opens a dedicated browser window (local debugging port 9333, bound to 127.0.0.1).
**You** sign in to Check Point there (MFA included) and leave the window open. Then tell Hermes "fetch sk1000505": public SKs are fetched
directly, login-walled ones through that window (`login_check` / `fetch_login_sk`). When the session expires Hermes asks you to sign in again; it never asks for credentials.
`make doctor ARGS=--login` tests the session.

## Using it

| You say | What happens |
|---|---|
| "ClusterXL failover flaps after upgrade, what now?" | `search_sk` (Hermes retries 2–3 English wordings) → `get_sk` → short answer: conclusion, cause, fix, affected versions, sources |
| "What other SKs are related to this one?" | `related_sk`: cites / cited by / similar content; generic hub SKs (e.g. cpinfo) listed separately |
| "Send me sk12345 as PDF / markdown" | `get_sk_file` → attachment (files over 10 MB: official link instead) |
| "What changed this week?" | `recent_sk` |
| "Is the sync healthy? What failed?" | `sync_status`, grouped by failure kind (see [troubleshooting](docs/troubleshooting.md)) |
| "sk99999 is not in the KB, fetch it" | `fetch_sk`; if login-walled: `login_check` → `fetch_login_sk` or asks you to sign in |
| "Sync now" | `sync_now` previews first (dry run); runs for real only after you confirm |

Claude Code and Obsidian setups are in [`clients/`](clients/).

## Weekly update

Sunday 03:00: read the sitemap's `lastmod`, fetch new and updated SKs (Markdown + PDF), verify the files, tell the container to reindex,
then send a report (new / updated counts, failures by kind, SKs waiting for login, verify result) to the delivery target.
A WAF-block storm (over 20% of a batch) aborts the run (circuit breaker). Every anomaly is logged to `SK_DATA_DIR/.run/events.jsonl`; open items are in `failures.json`.

## Commands

| Command | Purpose |
|---|---|
| `make doctor` | check every moving part and print the fix for each problem (`ARGS=--login` also tests the login window) |
| `make status` / `make failures` | index health / sync and failure summary |
| `make sync ARGS="--dry-run"` | preview the next sync |
| `make reindex` | ask the container to rescan now |
| `make logs` / `make up` / `make down` | container logs / start / stop |
| `make login` | open the login window |
| `make hermes` / `make hermes-install` | print the Hermes snippet / preview or apply the Hermes setup |
| `make test` / `make smoke` | unit tests (offline) / end-to-end checks against the running container |

## Configuration (`.env`)

`SK_DATA_DIR`, `INDEX_DIR`, `OUTBOX_DIR` (no spaces), `SK_PORT` (default 8765, 127.0.0.1 only), `MCP_TOKEN`, `SCAN_INTERVAL`, `IM_MAX_FILE_MB`.
The file is read as data: never `source` it. Optional `LLM_*` settings enable `summarize_sk` / `ask_sk` for use *without* Hermes
(the SK text is then sent to that provider); with Hermes its own model does the summarizing and you can leave them empty.

## Security

* Services bind to 127.0.0.1 only; MCP needs a bearer token. `.env` and `~/.hermes/config.yaml` hold that token: keep them `chmod 600` and out of git (`.gitignore` already excludes `.env`).
* The container mounts the data read-only and holds no Check Point credentials.
* Check Point sign-in only ever happens in the browser window you operate. Hermes is instructed never to ask for passwords or MFA codes.
* Limit who can talk to your bot (`DISCORD_ALLOWED_USERS` or the equivalent for your platform); anyone who can use the bot can read your KB and trigger fetches.

## Layout

`api/` container (indexer, MCP server, related SKs, optional summaries) · `hermes/` host side (`scripts/` sync and fetch, `mcp/` stdio tools, `skills/`, `install.py`, `config.snippet.yaml`) ·
`tools/doctor.py` · `clients/` Claude Code and Obsidian · `docs/` · `tests/` · `.github/workflows/ci.yml`.

## Contributing

`make test` (offline unit tests; needs `make fetch-venv`) and `make smoke` (needs the container running with some data). CI runs the unit tests and builds the image.
Issues and PRs welcome; please never attach SK content or tokens.

## License

[MIT](LICENSE). Check Point, SecureKnowledge and related names are trademarks of their owners.
