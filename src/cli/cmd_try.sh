# =============================================================================
# src/cli/cmd_try.sh — ask THIS machine's own engine to serve, now.
#
# 'cadger try' used to start a SECOND engine container in your session: its own
# copy of the descriptor's command line, its own environment file, its own
# systemd unit, and its own view of the store - code and files duplicated to
# reproduce what the service already does, with two engines competing for one GPU.
# That is gone. What is left is a REQUEST.
#
# The engine, the store, the model and the settings are the machine's own. The one
# thing a caller cannot arrange through the routes that already exist is whether
# the engine may run while a human is at the keyboard - so that is what this asks
# for, through the API, like every other change: POST /engine/hold (the flag the
# supervisor watches; it parks on /ctrl/stop alone, so a request wins).
#
# Settings and model choices go through the routes that own them (/engine/env,
# /config, /models/select) instead of being smuggled into a command line here: a
# CLI that reimplemented any of it would be a second source of truth, and the
# first one to drift.
# =============================================================================
# shellcheck shell=bash

try_usage() {
    cat <<'EOF'
cadger try - ask the engine on THIS machine to serve now, and keep serving.

  cadger try                     ask it to run, even while you are logged in
  cadger try --stop              let it park again when a human is here
  cadger try --env CONTEXT=64k   change a setting first (it stays: POST /engine/env)
  cadger try --engine llamacpp   run another engine this machine has installed

The engine served is the machine's own, on the API port - there is no second
engine, and nothing is copied anywhere. A setting changed with --env stays until
it is changed back, because it is written where the background service reads.
EOF
}

json_escape() {  # json_escape STRING - one JSON string body, quotes and backslashes escaped
    printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

try_report() {  # try_report BODY - where to reach the engine, and how to let it go
    local is_held
    is_held="$(printf '%s' "$1" | sed -n 's/.*"hold": *\(true\|false\).*/\1/p')"
    echo "Endpoint: $(api_base)/v1   (OpenAI-compatible; this LAN needs no key)"
    echo "Hold    : ${is_held:-unknown}"
    echo "Stop    : cadger try --stop   (it parks again while a human is here)"
}

try_cleanup_legacy() {
    # A 'cadger try' from before this change left a user unit, an environment file and a
    # copy of the store, all in the caller's own places - so all removable without root.
    # Nothing reads them now, and leaving them would be a stale second engine waiting to be
    # started by hand, which is exactly what this command no longer does.
    local found=0 leftover
    for leftover in "$HOME/.config/containers/systemd/$CADGER_TRY_CONTAINER.container" \
                    "$HOME/.config/cadger/try.env"; do
        [ -e "$leftover" ] || continue
        rm -f "$leftover" && found=1
    done
    if [ -d "$CADGER_TRY_HOME" ]; then
        rm -rf "$CADGER_TRY_HOME" && found=1
    fi
    [ "$found" = 1 ] && \
        log_info "removed what an older 'cadger try' left behind (a unit, an env file, a store copy)"
    return 0
}

cmd_try() {
    local stop=0 engine="" pair key value json="" body
    local -a settings=()
    while [ $# -gt 0 ]; do
        case "$1" in
            --stop|-s)   stop=1; shift ;;
            --engine)    [ $# -ge 2 ] || cadger_die "--engine needs a name"; engine="$2"; shift 2 ;;
            --engine=*)  engine="${1#*=}"; shift ;;
            --env)       [ $# -ge 2 ] || cadger_die "--env needs KEY=VALUE"; settings+=("$2"); shift 2 ;;
            --env=*)     settings+=("${1#*=}"); shift ;;
            -h|--help)   try_usage; return 0 ;;
            --)          shift; break ;;
            -*)          cadger_die "unknown option: $1 (see: cadger try --help)" ;;
            *)           break ;;
        esac
    done

    require_state_dir
    api_health 3 || cadger_die \
        "the controller is not answering on $(api_base).
  'cadger try' asks THIS machine's engine to serve, so it needs cadger running
  here. Check it with: cadger doctor"

    if [ "$stop" = 1 ]; then
        api_curl POST /engine/hold '{"on":false}' 10 >/dev/null \
            || cadger_die "the controller refused to drop the hold"
        echo "the engine parks again while a human is here."
        return 0
    fi

    # A setting first, the engine choice second, the hold last: each through the
    # route that owns it, and the hold only when there is something to hold.
    if [ ${#settings[@]} -gt 0 ]; then
        for pair in "${settings[@]}"; do
            key="${pair%%=*}"; value="${pair#*=}"
            [ "$key" != "$pair" ] || cadger_die "--env expects KEY=VALUE, got: $pair"
            case "$key" in [A-Za-z_]*) ;; *) cadger_die "not a setting name: $key" ;; esac
            case "$key" in *[!A-Za-z0-9_]*) cadger_die "not a setting name: $key" ;; esac
            # A newline would break the JSON body; 'cadger arg' refuses one too.
            case "$value" in *$'\n'*|*$'\r'*) cadger_die "a value may not contain a newline" ;; esac
            [ -n "$json" ] && json="$json,"
            json="$json\"$(json_escape "$key")\":\"$(json_escape "$value")\""
        done
        api_curl POST /engine/env "{\"set\":{$json}}" 20 >/dev/null \
            || cadger_die "the controller refused the setting (GET /engine shows what it holds)"
    fi
    if [ -n "$engine" ]; then
        api_curl POST /config "{\"engine\":\"$(json_escape "$engine")\"}" 15 >/dev/null \
            || cadger_die "the controller refused engine '$engine' (cadger engines lists the installed ones)"
    fi

    body="$(api_curl POST /engine/hold '{"on":true}' 15)" \
        || cadger_die "the controller refused to hold the engine up"
    try_cleanup_legacy
    if printf '%s' "$body" | grep -q '"changed": *false'; then
        echo "the engine was already asked for."
    else
        echo "asking the engine to serve."
    fi
    try_report "$body"
}
