# Shared helpers for the setup scripts (source, don't run).
SERVICE_ID="${RENDER_SERVICE_ID:-srv-dcb762jrjlhs73c99920}"
PANEL_URL="https://sauna60-panel.onrender.com"
PY=".venv/bin/python"; [ -x "$PY" ] || PY=python3

render_key() {
  render whoami >/dev/null  # refreshes the CLI's API key if needed
  awk '/^api:/{a=1} a && /^ *key:/{print $2; exit}' ~/.render/cli.yaml
}

# put_env KEY VALUE: set a Render env var. The value goes over stdin, never argv.
put_env() {
  local key="$1" value="$2" rk
  rk="${RENDER_KEY:-$(render_key)}"
  printf '%s' "$value" | "$PY" -c 'import json,sys; print(json.dumps({"value": sys.stdin.read()}))' |
    curl -sf -X PUT "https://api.render.com/v1/services/$SERVICE_ID/env-vars/$key" \
      -H @<(printf 'Authorization: Bearer %s' "$rk") \
      -H 'Content-Type: application/json' --data @- >/dev/null \
    || { echo "  ✗ Render rejected $key (try: render login)"; return 1; }
}

# env_has KEY: does the Render service already have this env var?
env_has() {
  local rk="${RENDER_KEY:-$(render_key)}"
  curl -sf -H @<(printf 'Authorization: Bearer %s' "$rk") \
    "https://api.render.com/v1/services/$SERVICE_ID/env-vars?limit=100" |
    "$PY" -c 'import json,sys; k=sys.argv[1]; sys.exit(0 if any(e["envVar"]["key"]==k for e in json.load(sys.stdin)) else 1)' "$1"
}

# set_dotenv KEY VALUE: replace/append KEY in the local, git-ignored .env
set_dotenv() {
  touch .env
  if grep -q "^$1=" .env; then sed -i '' "/^$1=/d" .env; fi
  printf '%s=%s\n' "$1" "$2" >> .env
}

redeploy() {
  render deploys create "$SERVICE_ID" --confirm -o text >/dev/null &&
    echo "  ✓ Panel redeploying, live in ~2 min"
}
