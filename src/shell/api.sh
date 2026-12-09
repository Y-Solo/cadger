# =============================================================================
# src/shell/api.sh — the client side of the controller's API.
#
# The API is how everything outside the machine talks to cadger: an
# OpenAI-compatible endpoint on the LAN, plus the small control routes for status
# and model selection. The CLI uses the same endpoints it documents, so a bug in
# the documented interface shows up in `cadger status` rather than only in a
# remote client.
#
# Everything here is curl, with a timeout on every call: a command that talks to
# the controller must never hang because the machine is busy loading a model.
# =============================================================================
# shellcheck shell=bash

# The effective port: CADGER_PROXY_PORT from the environment wins (it is what the test
# suite uses to keep off the real one), then settings.conf (group-readable, changed with no
# root), then the default. The comment used to name a precedence the code never implemented
# — a third source read by nothing.
api_port() {
    local p="${CADGER_PROXY_PORT:-}"
    [ -n "$p" ] || p="$(kv_get "$CADGER_SETTINGS_CONF" PROXY_PORT)"
    printf '%s' "${p:-$CADGER_PROXY_PORT_DEFAULT}"
}

api_host() { printf '%s' "${CADGER_API_HOST:-127.0.0.1}"; }
api_base() { printf 'http://%s:%s' "$(api_host)" "$(api_port)"; }

# api_curl METHOD PATH [BODY] [TIMEOUT] -> the body on stdout. The HTTP status is not
# printed at all: curl's own exit status is what callers branch on, and a failure has
# to be distinguishable from an empty answer. A caller that wants the status asks curl
# for it with --write-out, which is what the routes that need one do.
api_curl() {
    local method="$1" path="$2" body="${3:-}" timeout="${4:-10}"
    local -a args=(-fsS -m "$timeout" -X "$method" "$(api_base)$path")
    if [ -n "$body" ]; then
        args+=(-H 'Content-Type: application/json' --data-binary "$body")
    fi
    curl "${args[@]}"
}

api_health()     { api_curl GET /health "" "${1:-3}" >/dev/null 2>&1; }
api_models()     { api_curl GET /models "" "${1:-10}"; }
