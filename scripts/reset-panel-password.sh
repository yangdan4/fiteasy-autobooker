#!/usr/bin/env bash
# Reset the control panel password (e.g. you forgot it, or it leaked).
#   ./scripts/reset-panel-password.sh            # prompts for a new password
#   ./scripts/reset-panel-password.sh --generate # makes a random one
# Asks whether to log out other devices (default: no).
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/_render.sh

NEW=""
if [ "${1:-}" != "--generate" ]; then
  read -r -s -p "New panel password (blank = generate one): " NEW; echo
  if [ -n "$NEW" ]; then
    read -r -s -p "Repeat it: " AGAIN; echo
    [ "$NEW" = "$AGAIN" ] || { echo "Passwords don't match. Nothing changed."; exit 1; }
    [ ${#NEW} -ge 8 ] || { echo "Use at least 8 characters. Nothing changed."; exit 1; }
  fi
fi
GENERATED=0
if [ -z "$NEW" ]; then
  NEW="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"
  GENERATED=1
fi

read -r -p "Also log out every device that's logged in now? [y/N] " LOGOUT
RENDER_KEY="$(render_key)"
put_env PANEL_PASSWORD "$NEW"
set_dotenv PANEL_PASSWORD "$NEW"
echo "  ✓ Password updated (saved in .env as PANEL_PASSWORD)"
if [[ "$LOGOUT" =~ ^[Yy] ]]; then
  put_env SESSION_SECRET "$(openssl rand -hex 32)"
  echo "  ✓ All devices will be logged out after the redeploy"
fi
redeploy
if [ "$GENERATED" = 1 ]; then
  printf '%s' "$NEW" | pbcopy 2>/dev/null && echo "  New password copied to clipboard." \
    || echo "  New password: $NEW"
fi
echo "Old password keeps working until the redeploy finishes. Panel: $PANEL_URL"
