# Troubleshooting

First step, always: `make doctor`. It checks every part and prints the fix for each problem.
Failures of the weekly sync are recorded in `<SK_DATA_DIR>/.run/` (`events.jsonl` history, `failures.json` open items,
`last_report.md` the report Hermes sends). In chat: ask Hermes "which downloads failed" (`sync_status(failures=true)`).

## Failure kinds (what the weekly report and `sync_status` show)

| kind | meaning | what happens | what you do |
|---|---|---|---|
| `waf_403` | Check Point's WAF blocked us (HTTP 403) | retried in-run; if >20% of a batch is blocked the run aborts (circuit breaker); retried next week, parked after 4 attempts | wait a few hours, then `sync_now` again. Do not lower the delays in `cpsk_archive.py` |
| `http_5xx` / `http_error` | server error / other HTTP status | retried next week | transient; usually nothing |
| `timeout` | request or Chrome timed out | retried next week | check your network |
| `no_result` | the fetch returned nothing for that SK | retried | if it is a real SK and stays, it is probably login-walled: `login_check` then `fetch_login_sk` |
| `not_found` | SK does not exist (any more) | 2 attempts, then parked | none (final) |
| `deleted` | SK is flagged deleted by Check Point | parked at once | none (final). Old copy stays in the KB until you remove it |
| `login_required` | SK is only visible when signed in | never retried automatically | `make login`, sign in yourself, tell Hermes "ready" (runs `fetch_login_sk`) |
| `session_expired` | the login window is gone or its session expired | run stops asking, no loops | `make login`, sign in again, retry |
| `login_profile_missing` | the login browser profile is missing | same | `make login` |
| `parse_error` | the API answered with something that is not JSON | retried | if it repeats for many SKs, Check Point changed its API: see "New API shape" below |
| `empty_content` | the SK exists but the body is empty (also: login fetch returned an empty article) | 2 attempts, then parked | open it in a browser; if it is empty there too, nothing to fix |
| `md_failed` / `pdf_failed` | markdown conversion / PDF printing failed | retried | `chrome_crash` style problems: make sure Brave/Chrome is installed and not stuck (`pkill -f remote-debugging` is NOT needed; just rerun) |
| `chrome_crash` | headless Chrome died | retried | rerun `sync_now`; check free disk and RAM |
| `unknown_error` | none of the above | retried | read the line in `events.jsonl` for that SK |
| `md_pdf_mismatch` | only one of .md/.pdf exists, or `results.jsonl` says ok but a file is missing | cleared automatically once the next sync sees both | `sync.py --ids skNNN` or `sync_now` |
| `file_too_small` / `missing_metadata` | file is a stub / has no metadata table | cleared when fixed | refetch: `fetch_sk(ids="skNNN", refresh=true)` |
| `orphan_file` | file with no matching result row | reported only | ignore, or delete the file |
| `sitemap_http_error` / `sitemap_too_small` | could not read the SK list, or it looked truncated | the run stops without touching anything | retry later |
| `reindex_notify_failed` | the container could not be told to reindex | harmless: the container rescans every 5 minutes | `make status` |

## Setup problems

**`make doctor` says the container is not healthy** - `make logs`. Common causes: `SK_DATA_DIR` does not exist; port taken
(set `SK_PORT=18765` in `.env`, `make up`, then rerun `make hermes-install ARGS=--apply --force` so Hermes gets the new URL);
Docker Desktop not running (Settings > General > Start Docker Desktop when you sign in; the container itself restarts automatically).

**`.env` values with spaces** are fine for `SK_DATA_DIR` (e.g. `/Users/me/My Docs/SK`). `OUTBOX_DIR` must NOT contain spaces
(Hermes `MEDIA:` lines break on spaces). Never `source .env`; every script reads it as data.

**Index looks wrong / empty** - the index is disposable: `make down`, delete `index/sk.db`, `make up` (full rebuild in a few minutes).
Never point two containers at the same `index/` folder (SQLite WAL is not shared safely).

**The Discord bot never comes online / does not answer** - this is a Hermes setup issue, not this project: most often **Message Content Intent**
(and Server Members Intent) is off in the Discord Developer Portal, or your user id is not in `DISCORD_ALLOWED_USERS` in `~/.hermes/.env`.
In a server channel you must @mention the bot. `hermes gateway status` and `~/.hermes/logs/gateway.log` say what Discord refused.

**"browser not found" / Chrome errors on Linux** - install Chrome, Chromium or Brave and set `CHROME_BIN=/path/to/browser` (fetching, PDFs)
and `SK_BROWSER_BIN` (login window) in `.env` (the weekly job and `make login` read it) and in the `chkp_sk_fetch` > `env` block of `~/.hermes/config.yaml` (the chat tools). On a headless server the login window needs a display (use a desktop session or X forwarding);
without it only public SKs can be fetched. Linux is untested: please report what you had to change.

**Hermes does not show the tools** - the gateway must be restarted after the config changed: `hermes gateway restart`.
Start the container first (tools are discovered at gateway start; if `chkp_sk` is missing, restart again once the container is healthy).
`hermes mcp test chkp_sk` and `hermes mcp test chkp_sk_fetch` show what Hermes sees. If the token was regenerated, rerun
`make hermes-install ARGS="--apply --force"`.

**Wrong token (401)** - the token in `.env` must match the container (`make down && make up` after changing it) and Hermes' config.

**The weekly report never arrives in chat** - `hermes cron list`: the job's `Deliver:` must be `discord:<chat_id>` (or another
platform target), not `origin` (a cron job has no originating chat). Fix: `hermes cron edit <id> --deliver discord:<chat_id>`.

**File downloads (`get_sk_file`)**: the attachment is a `MEDIA:/abs/path` line in the reply. Files over `IM_MAX_FILE_MB` (10) are
not attached; Hermes gives the official URL instead. If nothing arrives, check that `OUTBOX_DIR` in `.env` is the same folder
Hermes can read.

## Login-walled SKs

Sign-in cannot and should not be automated: you type the credentials and MFA yourself in the window opened by `make login`
(a dedicated browser profile, debugging port 9333 bound to 127.0.0.1 only). Leave the window open: the session lives in that process.
Hermes/`auth_fetch.py` only attaches to it to read a token and call the SK API. Nobody, including Hermes, ever asks for your password.

**`login_check` false negative** (says not logged in, but you are): Check Point changed which API call the page makes on load, so
the token sniff in `hermes/scripts/auth_fetch.py` (`mint_token`) saw nothing. Reload any `support.checkpoint.com/results/sk/skNNN`
page in that window and run `login_check` again. If it still fails, widen the URL match in `mint_token` (it currently accepts
any `iapi-services-ucs` or `getSK` request that carries `x-access-token`).

## New API shape

If many SKs fail with `parse_error` or lose products/versions in their metadata table, Check Point changed the payload.
`normalize_meta()` in `hermes/scripts/cpsk_archive.py` folds the known shapes into the flat form; extend it and run
`python3 tests/test_meta.py`.

## macOS notes

The filesystem is case-insensitive: a title change that differs only by case keeps the old file name; sync handles that
(case-folded comparison) and `verify` is case-insensitive too.
