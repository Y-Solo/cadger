# =============================================================================
# src/cli/cmd_runtime.sh — status, settings, and the two knobs that change
# behaviour without root.
#
# Everything here reads the same files the controller and the supervisor read, so
# what you see is what will happen: settings.conf (idle timeout, allowlist, port,
# engine) is re-read by the controller within seconds, and editing it needs no
# restart and no root.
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
    if ! api_models 10; then printf '(unavailable — token set? machine off?)\n'; fi
    printf '\n'
}

cmd_config() {
    [ -d "$CADGER_STATE_DIR" ] || cadger_die "$CADGER_STATE_DIR not found (is cadger installed?)"
    local engine; engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"; engine="${engine:-llamacpp}"
    printf 'ENGINE=%s\n' "$engine"
    printf 'PROXY_PORT=%s\n' "$(api_port)"
    if [ -r "$CADGER_SETTINGS_CONF" ]; then
        grep -v '^ENGINE=' "$CADGER_SETTINGS_CONF" | grep -v '^PROXY_PORT='
    else
        echo "(no settings.conf yet)"
    fi
    printf '\nfile: %s   (edit directly, or use: cadger set <idle|clients|engine>)\n' "$CADGER_SETTINGS_CONF"
}

# IPv4 and IPv6, both strict: the allowlist is a security control, so "almost an
# address" must be refused here rather than silently never matching. Exact
# strings are compared by the controller, so a typo means a client that cannot
# connect — the error message must be about the address, not about the network.
validate_clients() {  # validate_clients "ip,ip,..."
    local list="$1" tok oct
    local -a toks=()
    oct='(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])'
    IFS=',' read -ra toks <<< "$list"
    [ "${#toks[@]}" -gt 0 ] || cadger_die "empty list"
    for tok in "${toks[@]}"; do
        # A NETWORK, not only an address: on a LAN where a machine's address can change,
        # allowing the subnet is what keeps a relay working after a DHCP lease moves. The
        # failure it prevents is nasty because the client cannot tell it apart from
        # "still starting up" - both are simply a refused connection.
        case "$tok" in
            */*)
                net="${tok%%/*}"; pfx="${tok##*/}"
                case "$pfx" in ''|*[!0-9]*) cadger_die "not a prefix length: '$tok'" ;; esac
                if grep -qE "^(${oct}[.]){3}${oct}$" <<< "$net"; then
                    [ "$pfx" -le 32 ] || cadger_die "prefix out of range for IPv4: '$tok'"
                    continue
                fi
                if grep -qE '^[0-9A-Fa-f:.]+$' <<< "$net" && [ "$(tr -cd ':' <<< "$net" | wc -c)" -ge 2 ]; then
                    [ "$pfx" -le 128 ] || cadger_die "prefix out of range for IPv6: '$tok'"
                    continue
                fi
                cadger_die "not a network: '$tok'"
                ;;
        esac
        if grep -qE "^(${oct}\.){3}${oct}$" <<< "$tok"; then continue; fi   # IPv4
        case "$tok" in *:::) cadger_die "not an IP address: '$tok'" ;; esac   # '::' may not repeat 3 times
        if grep -qE '^[0-9A-Fa-f:.]+$' <<< "$tok" \
           && [ "$(tr -cd ':' <<< "$tok" | wc -c)" -ge 2 ] \
           && [ "$(grep -oF '::' <<< "$tok" | wc -l)" -le 1 ] \
           && ! grep -qE '[0-9A-Fa-f]{5,}' <<< "$tok"; then continue; fi   # IPv6
        cadger_die "not an IP address: '$tok'"
    done
}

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
        clients)
            [ -n "${2:-}" ] || cadger_die "usage: cadger set clients <ip,ip,...>"
            validate_clients "$2"
            kv_set "$CADGER_SETTINGS_CONF" ALLOWED_CLIENTS "$2"
            log_ok "allowed clients -> $2 (applies within a few seconds)"
            ;;
        '')  cadger_die "usage: cadger set <engine|idle|clients> ..." ;;
        *)   cadger_die "unknown setting: $1 (engine, idle, clients)" ;;
    esac
}
