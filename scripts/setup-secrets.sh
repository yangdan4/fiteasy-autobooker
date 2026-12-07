#!/usr/bin/env bash
# One-time secrets setup for the bot (GitHub) and the control panel (Render).
# Run it yourself in a terminal from the repo root:  ./scripts/setup-secrets.sh
# Secrets are typed at hidden prompts and go straight to GitHub/Render.
set -euo pipefail
cd "$(dirname "$0")/.."

SERVICE_ID="${RENDER_SERVICE_ID:-srv-dcb762jrjlhs73c99920}"
PANEL_URL="https://sauna60-panel.onrender.com"
REPO="yangdan4/fiteasy-autobooker"
PY=".venv/bin/python"; [ -x "$PY" ] || PY=python3

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
envval() { grep -E "^$1=" .env | head -1 | cut -d= -f2- | sed -E 's/^["'\'']//; s/["'\'']$//'; }

# ---------------------------------------------------------------- inputs
[ -f .env ] || { echo "No .env found (needs FITEASY_EMAIL / FITEASY_PASSWORD)"; exit 1; }
export FITEASY_EMAIL FITEASY_PASSWORD
FITEASY_EMAIL="$(envval FITEASY_EMAIL)"; FITEASY_PASSWORD="$(envval FITEASY_PASSWORD)"
[ -n "$FITEASY_EMAIL" ] && [ -n "$FITEASY_PASSWORD" ] || { echo "FitEasy login missing in .env"; exit 1; }

say "1/4  Gmail"
read -r -p "Gmail address that sends + receives alerts: " SMTP_USER
read -r -s -p "Gmail app password (16 letters, spaces ok): " SMTP_PASSWORD; echo
SMTP_PASSWORD="${SMTP_PASSWORD// /}"
export SMTP_USER SMTP_PASSWORD
echo "Sending a test email…"
"$PY" - <<'EOF'
import asyncio
from backend.notify import Mailer
asyncio.run(Mailer().send("Sauna60 bot: email works",
    "Setup test: alerts will arrive like this.", "<p>Setup test: alerts will arrive like this.</p>"))
print("  ✓ sent. Check your inbox")
EOF

say "2/4  GitHub token for the panel"
echo "A browser page opens to create a fine-grained token. Set:"
echo "  • Repository access: Only select repositories → fiteasy-autobooker"
echo "  • Permissions: Contents = Read and write, Actions = Read and write"
echo "Then click Generate and copy the token."
open "https://github.com/settings/personal-access-tokens/new?name=sauna60-panel&description=Sauna60%20control%20panel%20on%20Render&target_name=yangdan4&expires_in=none&contents=write&actions=write" 2>/dev/null || true
read -r -s -p "Paste the token: " GH_TOKEN; echo
for path in "contents/preferences.json" "actions/workflows/bot.yml"; do
  code=$(curl -s -o /dev/null -w '%{http_code}' -H @- "https://api.github.com/repos/$REPO/$path" <<<"Authorization: Bearer $GH_TOKEN")
  [ "$code" = 200 ] || { echo "  ✗ token can't read $path (HTTP $code). Check repo + permissions"; exit 1; }
done
echo "  ✓ token works"

say "3/4  Panel password"
read -r -s -p "Choose a password for the control panel (blank = generate one): " PANEL_PASSWORD; echo
if [ -z "$PANEL_PASSWORD" ]; then
  PANEL_PASSWORD="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"
  echo "  Generated: $PANEL_PASSWORD   (also saved to .env as PANEL_PASSWORD)"
fi
grep -q '^PANEL_PASSWORD=' .env && sed -i '' '/^PANEL_PASSWORD=/d' .env
echo "PANEL_PASSWORD=$PANEL_PASSWORD" >> .env
SESSION_SECRET="$(openssl rand -hex 32)"

# ---------------------------------------------------------------- store
say "4/4  Saving secrets"
printf '%s' "$SMTP_USER" | gh secret set SMTP_USER --repo "$REPO"
printf '%s' "$SMTP_PASSWORD" | gh secret set SMTP_PASSWORD --repo "$REPO"
gh variable set PANEL_URL --repo "$REPO" --body "$PANEL_URL" >/dev/null
echo "  ✓ GitHub secrets set"

render whoami >/dev/null  # refreshes the CLI's API key if needed
RENDER_KEY="$(awk '/^api:/{a=1} a && /^ *key:/{print $2; exit}' ~/.render/cli.yaml)"
put_env() {  # key, value (value sent on stdin, never on the command line)
  printf '%s' "$2" | "$PY" -c 'import json,sys; print(json.dumps({"value": sys.stdin.read()}))' |
    curl -sf -X PUT "https://api.render.com/v1/services/$SERVICE_ID/env-vars/$1" \
      -H @<(printf 'Authorization: Bearer %s' "$RENDER_KEY") \
      -H 'Content-Type: application/json' --data @- >/dev/null \
    || { echo "  ✗ Render rejected $1 (try: render login)"; exit 1; }
}
put_env PANEL_PASSWORD "$PANEL_PASSWORD"
put_env SESSION_SECRET "$SESSION_SECRET"
put_env GH_TOKEN "$GH_TOKEN"
put_env FITEASY_EMAIL "$FITEASY_EMAIL"
put_env FITEASY_PASSWORD "$FITEASY_PASSWORD"
echo "  ✓ Render env vars set"
render deploys create "$SERVICE_ID" --confirm -o text >/dev/null && echo "  ✓ Render redeploying (~2 min)"
gh workflow enable bot.yml --repo "$REPO" 2>/dev/null || true
gh workflow run bot.yml --repo "$REPO" && echo "  ✓ Bot run started"

say "Done. Panel: $PANEL_URL"
