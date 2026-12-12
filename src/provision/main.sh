# =============================================================================
# src/provision/main.sh - the host side of a provisioning request.
#
# The controller cannot build or pull ANYTHING: its container mounts no home and
# holds no container runtime. So a request to change the machine is a plain FILE
# the controller leaves under <state>/provision/request; a systemd PATH UNIT
# notices it and starts this, as the service account, where podman and the state
# directory both live. systemd is the queue - cadger adds no daemon of its own.
#
# It carries out the action WORD and nothing else, then removes the request so the
# path unit re-arms. The outcome is written to <state>/provision/result, which
# GET /provision hands back.
# =============================================================================
# shellcheck shell=bash

provision_dir() { printf '%s' "$CADGER_STATE_DIR/provision" ; }

# provision_result ACTION OK NOTE - the answer GET /provision reads back.
# JSON by hand: this may run on a machine with no python, and printf is the one
# thing every host has.
provision_result() {   # provision_result ACTION OK NOTE
    local dir tmp note
    dir="$(provision_dir)"
    mkdir -p "$dir" 2>/dev/null || true
    note="$(printf '%s' "$3" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr -d '\n\r')"
    tmp="$dir/.result.$$"
    if printf '{"action":"%s","ok":%s,"at":%s,"note":"%s"}\n' \
            "$1" "$2" "$(date +%s)" "$note" > "$tmp" 2>/dev/null; then
        mv "$tmp" "$dir/result" 2>/dev/null || rm -f "$tmp"
        chmod 0664 "$dir/result" 2>/dev/null || true
    fi
}

# Pull every engine's image, then recreate the engine unit so it runs the new one.
# The image is resolved from the descriptor by the SAME rule the installer uses
# (engine_image: the flavor and the digest chosen from THIS machine's GPU).
provision_engines_update() {
    local name img good="" bad="" rc=0
    for conf in "$CADGER_ENGINES_DIR"/*.conf; do
        [ -e "$conf" ] || continue
        name="$(basename "$conf" .conf)"
        img="$(engine_image "$name")"
        if [ -z "$img" ]; then
            # A source-built engine pins no registry image: it cannot be pulled, and
            # cadger says so rather than reporting an update it did not make.
            bad="$bad $name"
            rc=1
            continue
        fi
        if podman pull "$img" >/dev/null 2>&1; then
            good="$good $name"
        else
            bad="$bad $name"
            rc=1
        fi
    done
    if [ "$rc" = 0 ]; then
        # The unit was created with the old image: recreate it, or the new pull is a
        # file on disk nothing runs.
        systemctl --user restart "$CADGER_LLM_UNIT" >/dev/null 2>&1 || rc=1
    fi
    if [ "$rc" = 0 ]; then
        provision_result engines-update true "updated:$good"
    else
        provision_result engines-update false "failed:$bad"
    fi
}

provision_main() {
    local request action
    request="$(provision_dir)/request"
    action="$(head -n1 "$request" 2>/dev/null || true)"
    [ -n "$action" ] || return 0
    case "$action" in
        engines-update) provision_engines_update ;;
        *) provision_result "$action" false "unknown action" ;;
    esac
    rm -f "$request" 2>/dev/null || true
}

provision_main "$@"
