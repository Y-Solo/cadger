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

# `cadger status` prints the controller's JSON verbatim. It is deliberately
# machine-readable: the remote agent's setup prompt tells it to call these
# endpoints, and a human can read them too. JSON in, JSON out — no reformatting
# that could hide a field.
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
    printf '\nfile: %s   (edit directly, or use: cadger set <idle|engine>)\n' "$CADGER_SETTINGS_CONF"
}

# The two settings a human changes without root. Each value is validated here (a
# whole number of seconds, a known engine) and written with kv_set, so the file
# keeps its comments, its mode and its group.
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
        '')  cadger_die "usage: cadger set <engine|idle> ..." ;;
        *)   cadger_die "unknown setting: $1 (engine, idle)" ;;
    esac
}
