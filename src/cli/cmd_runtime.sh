# =============================================================================
# src/cli/cmd_runtime.sh — status, settings, and the two knobs that change
# behaviour without root.
#
# Everything here reads the same files the controller and the supervisor read, so
# what you see is what will happen: settings.conf (idle timeout, port, engine) is
# re-read by the controller within seconds, and editing it needs no restart and no
# root.
# =============================================================================
# shellcheck shell=bash

# `cadger status` prints the controller's JSON verbatim, with a few labelled lines in
# front of it. Deliberately machine-readable: the remote agent's setup prompt tells it to
# call these endpoints, and a human can read them too. The JSON is passed through
# untouched - no reformatting that could hide a field - and the labels above it say
# whether the controller answered at all.
cmd_status() {
    printf 'controller: '
    if api_health 3; then printf 'up\n'; else printf 'DOWN\n'; fi
    printf 'endpoint  : %s\n' "$(api_base)"
    printf 'models    : '
    if ! api_models 10; then printf '(unavailable — controller down, or the engine still loading)\n'; fi
    printf '\n'
}

cmd_config() {
    [ -d "$CADGER_STATE_DIR" ] || cadger_die "$CADGER_STATE_DIR not found (is cadger installed?)"
    local engine; engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"; engine="${engine:-llamacpp}"
    printf 'ENGINE=%s\n' "$engine"
    printf 'PROXY_PORT=%s\n' "$(api_port)"
    if [ -r "$CADGER_SETTINGS_CONF" ]; then
        # '|| true': a settings.conf holding ONLY ENGINE= and PROXY_PORT= would make
        # the second grep return 1 and, under pipefail, abort a read-only report.
        grep -v '^ENGINE=' "$CADGER_SETTINGS_CONF" | grep -v '^PROXY_PORT=' || true
    else
        echo "(no settings.conf yet)"
    fi
    printf '\nfile: %s   (edit directly, or use: cadger set <idle|engine|context>)\n' "$CADGER_SETTINGS_CONF"
}

# The settings a human changes without root. Each value is validated here (a whole
# number of seconds, a known engine, a token count) and written with kv_set, so the
# file keeps its comments, its mode and its group.
cmd_set() {
    require_state_dir
    case "${1:-}" in
        engine)  cmd_engine "${2:-}" ;;
        idle)
            [ -n "${2:-}" ] || cadger_die "usage: cadger set idle <seconds>   (0 = never power off)"
            case "$2" in ''|*[!0-9]*) cadger_die "seconds must be a whole number" ;; esac
            kv_set "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT "$2"
            if [ "$2" = 0 ]; then
                log_ok "idle timeout -> never power off automatically"
            else
                log_ok "idle timeout -> ${2}s (applies within a few seconds, no restart)"
            fi
            ;;
        context) cmd_set_context "${2:-}" ;;
        '')  cadger_die "usage: cadger set <engine|idle|context> ..." ;;
        *)   cadger_die "unknown setting: $1 (engine, idle, context)" ;;
    esac
}

# The context window the engine is asked for. It lives in models.conf, not in
# settings.conf: it belongs to the MODEL, and the descriptor hands it to the engine
# while a model is being set up. So a change restarts the engine and re-runs that
# setup - seconds, and no re-download. Nothing else is needed: the descriptor notices
# that the context it is given is not the one the model was set up with, and drops the
# recorded one so setup applies the new value. (Before that it did not, and a machine
# asking for 256k quietly served 32k for good.)
cmd_set_context() {
    local arg="${1:-}" bare num
    [ -n "$arg" ] || cadger_die "usage: cadger set context <tokens>   (e.g. 131072, or 128k)"
    bare="$arg"
    case "$bare" in *[kK]) bare="${bare%[kK]}" ;; esac
    case "$bare" in ''|*[!0-9]*) cadger_die "the context is a token count: 131072, or 128k" ;; esac
    num="$bare"
    case "$arg" in *[kK]) num=$(( bare * 1024 )) ;; esac
    # The engine's own bound (setup.py: 'takes 16 to 1048576 tokens'). The floor is
    # set higher on purpose: a few thousand tokens cannot hold an agent's prompt, and
    # the engine refuses an over-long prompt rather than truncating it.
    if [ "$num" -lt 4096 ] || [ "$num" -gt 1048576 ]; then
        cadger_die "the engine takes 4096 to 1048576 tokens of context, got $num"
    fi
    [ -f "$CADGER_MODELS_CONF" ] || cadger_die \
        "no $CADGER_MODELS_CONF yet: choose a model first (cadger pull <model>)"
    kv_set "$CADGER_MODELS_CONF" CONTEXT "$num" 0664
    # An engine that does NOT take its window from models.conf must not be left believing
    # it did. llama.cpp's descriptor is empty on purpose - it reads a NUMBER through
    # LLAMA_ARG_CTX_SIZE - so say where the value goes instead of reporting a window the
    # engine will never be given.
    local eng tuning; eng="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"; eng="${eng:-llamacpp}"
    tuning="$(engine_get "$eng" TUNING_ENV)"
    case "$tuning" in
        *'{context}'*) log_ok "context -> ${num} tokens (the engine restarts within seconds and re-runs the model's setup)" ;;
        *) log_warn "the active engine ($eng) does not take the window from models.conf: set the option it reads instead, e.g. cadger arg LLAMA_ARG_CTX_SIZE=${num}"
           log_ok "context -> ${num} tokens in models.conf (unused by $eng until its descriptor carries {context})" ;;
    esac
}
