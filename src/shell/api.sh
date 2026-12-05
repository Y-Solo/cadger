# =============================================================================
# src/shell/api.sh — the client side of the controller's API.
#
# The API is how everything outside the machine talks to cadger: an
# OpenAI-compatible endpoint on the LAN, plus three small endpoints for status
# and model selection. The CLI uses the same endpoints it documents, so a bug in
# the documented interface shows up in `cadger status` rather than only in a
# remote client.
#
# Everything here is curl, with a timeout on every call: a command that talks to
# the controller must never hang because the machine is busy loading a model.
# =============================================================================
# shellcheck shell=bash

# The effective port: settings.conf (group-readable, changed with no root) wins
# over the container environment file, and the environment wins over both — that
# last one is what the test suite uses.
api_port() {
    local p="${CADGER_PROXY_PORT:-}"
    [ -n "$p" ] || p="$(kv_get "$CADGER_SETTINGS_CONF" PROXY_PORT)"
    printf '%s' "${p:-$CADGER_PROXY_PORT_DEFAULT}"
}

api_host() { printf '%s' "${CADGER_API_HOST:-127.0.0.1}"; }
api_base() { printf 'http://%s:%s' "$(api_host)" "$(api_port)"; }

# The bearer token, when one is configured. It lives in the service account's
# 0600 environment file, so an ordinary user cannot read it: this returns empty
# and the request goes out without a token (which the controller accepts only
# when the allowlist is the whole authentication).
api_token() {
    local env_file="$CADGER_ENV_DIR/cadger.env"
    [ -r "$env_file" ] || return 0
    sed -n 's/^CLIENT_API_KEY=//p' "$env_file" | tail -1
}

# api_curl METHOD PATH [BODY] [TIMEOUT] -> body on stdout, HTTP status on
# stderr? No: curl's exit status is what callers branch on, and a failure must
# be distinguishable from an empty answer. Status code is printed to stdout only
# with api_status().
api_curl() {
    local method="$1" path="$2" body="${3:-}" timeout="${4:-10}" token
    local -a args=(-fsS -m "$timeout" -X "$method" "$(api_base)$path")
    token="$(api_token)"
    [ -n "$token" ] && args+=(-H "Authorization: Bearer $token")
    if [ -n "$body" ]; then
        args+=(-H 'Content-Type: application/json' --data-binary "$body")
    fi
    curl "${args[@]}"
}

api_health()     { api_curl GET /health "" "${1:-3}" >/dev/null 2>&1; }
api_config()     { api_curl GET /config "" "${1:-10}"; }
api_models()     { api_curl GET /models "" "${1:-10}"; }

# api_select FAMILY MODEL — the controller validates the names again; the
# escaping here is only so a strange reference cannot break the JSON.
api_select() {
    local family="$1" model="$2"
    api_curl POST /models/select \
        "$(printf '{"family":"%s","model":"%s"}' \
            "$(json_escape "$family")" "$(json_escape "$model")")" 10
}

# Minimal JSON string escaping: the five characters that can end or corrupt a
# string, plus control characters. Inputs are already restricted to a safe
# alphabet by valid_name/valid_slug, this is defence in depth.
json_escape() {
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//$'\n'/\\n}"
    s="${s//$'\r'/\\r}"
    s="${s//$'\t'/\\t}"
    printf '%s' "$s"
}
