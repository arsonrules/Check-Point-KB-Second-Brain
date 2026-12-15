#!/bin/bash
# Open the browser window used for login-walled SKs. YOU type the Check Point credentials / MFA in it;
# nothing here (or Hermes, or the container) ever sees them. Leave the window open: the session cookie lives only
# in that process, and auth_fetch.py attaches to it through the local debugging port (127.0.0.1 only).
PORT="${SK_LOGIN_PORT:-9333}"
PROFILE="${SK_PROFILE_DIR:-$HOME/.chkp-sk/browser-profile}"
for B in "${SK_BROWSER_BIN:-}" "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser" "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" "$(command -v brave-browser)" "$(command -v google-chrome)" "$(command -v chromium)" "$(command -v chromium-browser)"; do
  [ -n "$B" ] && [ -x "$B" ] && break
done
[ -x "$B" ] || { echo "No Brave/Chrome found; set SK_BROWSER_BIN"; exit 1; }
if curl -s "http://127.0.0.1:$PORT/json/version" >/dev/null; then
  echo "The login window is already running (port $PORT). Log in there if you have not."; exit 0
fi
mkdir -p "$PROFILE"
nohup "$B" --remote-debugging-port="$PORT" --remote-debugging-address=127.0.0.1 --user-data-dir="$PROFILE" \
  --no-first-run --no-default-browser-check "https://support.checkpoint.com/" >/dev/null 2>&1 &
echo "Opened $(basename "$B") with a dedicated profile ($PROFILE)."
echo "1) Sign in to Check Point SecureKnowledge in that window (MFA included).  2) Leave the window open."
echo "3) Ask Hermes to run login_check, or: python3 auth_fetch.py --check"
