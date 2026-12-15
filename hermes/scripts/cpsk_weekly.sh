#!/bin/bash
# Cron entry for the Hermes job (no_agent): weekly incremental SK sync. Report goes to stdout (Hermes delivers it).
# Settings come from the repo's .env (read as data, not sourced: values may contain spaces); env vars win.
set -u
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"   # cron/launchd start with a minimal PATH
get() { sed -n -E "s/^$1=//p" "$REPO/.env" 2>/dev/null | head -1 | sed -E 's/[[:space:]]+#.*$//; s/[[:space:]]+$//'; }
for v in CHROME_BIN SK_BROWSER_BIN SK_LOGIN_PORT; do [ -n "${!v:-}" ] || { x="$(get $v)"; [ -z "$x" ] || export "$v=$x"; }; done
export SK_DATA_DIR="${SK_DATA_DIR:-$(get SK_DATA_DIR)}"
export SK_API_TOKEN="${SK_API_TOKEN:-$(get MCP_TOKEN)}"
PORT="$(get SK_PORT)"
export SK_API_URL="${SK_API_URL:-http://127.0.0.1:${PORT:-8765}}"
: "${SK_DATA_DIR:?set SK_DATA_DIR in $REPO/.env}"
exec "${SK_PYTHON:-$REPO/.venv-hermes/bin/python}" "$REPO/hermes/scripts/sync.py" "$@"
