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

# The diagnostic, on demand: the SAME checks the installer runs (src/shell/checks.sh)
# and the same repairs (src/shell/doctor.sh), so an answer read through the API cannot
# disagree with what the installer did. The full text is kept beside the result.
provision_doctor() {   # provision_doctor ACTION
    local action="$1" dir report
    dir="$(provision_dir)"
    report="$dir/doctor.txt"
    DRY_RUN=0
    {
        printf 'doctor - %s\n\n' "$(uname -sr)"
        doctor_run_all
        doctor_summary
    } > "$report" 2>&1 || true
    if [ "$action" = "doctor-fix" ]; then
        { printf '\n== repairs ==\n'; doctor_fix; } >> "$report" 2>&1 || true
    fi
    chmod 0664 "$report" 2>/dev/null || true
    provision_result "$action" true "report written"
}

# Deploy an engine: pull its image, wrap it with the supervisor, start the unit. This
# is what the INSTALLER used to do, moved to the host side of an API request - which is
# why a bare install can deploy nothing and still end up serving.
#
# The engine container's unit is engine-AGNOSTIC: it runs one fixed tag
# (localhost/cadger-llm:latest) and the supervisor inside renders the descriptor's CMD
# at every start. So installing an engine is wrapping THAT image around it, and the
# container needs no rewriting.
provision_engine_install() {
    local name="$1" img
    if [ -z "$name" ]; then
        provision_result engine-install false "no engine named"
        return 0
    fi
    if ! engine_exists "$name"; then
        provision_result engine-install false "no descriptor for '$name'"
        return 0
    fi
    img="$(engine_image "$name")"
    if [ -z "$img" ]; then
        # A source-built engine pins no registry image: it is COMPILED, for a quarter of
        # an hour, and that is not something an HTTP request should start.
        provision_result engine-install false "'$name' pins no registry image (it is built from source, which the API does not do)"
        return 0
    fi
    if ! podman pull "$img" >/dev/null 2>&1; then
        provision_result engine-install false "could not pull $img"
        return 0
    fi
    # The wrap: the same build the installer would have run, from the build context it
    # deployed into the service account's home.
    if ! podman build --build-arg "ENGINE_IMAGE=$img" -t "$CADGER_LLM_IMAGE" \
            "$CADGER_BUILD_DIR/supervisor" >/dev/null 2>&1; then
        provision_result engine-install false "could not wrap $img"
        return 0
    fi
    systemctl --user daemon-reload >/dev/null 2>&1 || true
    if ! systemctl --user restart "$CADGER_LLM_UNIT" >/dev/null 2>&1; then
        provision_result engine-install false "the engine unit would not start (journalctl --user -u $CADGER_LLM_UNIT)"
        return 0
    fi
    provision_result engine-install true "installed $name"
}

provision_main() {
    local request action arg
    request="$(provision_dir)/request"
    action="$(sed -n '1p' "$request" 2>/dev/null | tr -d '\r' || true)"
    # The second line is what the action acts ON. It is written even when empty, so a
    # timestamp can never be read as an engine name.
    arg="$(sed -n '2p' "$request" 2>/dev/null | tr -d '\r' || true)"
    [ -n "$action" ] || return 0
    case "$action" in
        engines-update) provision_engines_update ;;
        engine-install) provision_engine_install "$arg" ;;
        doctor)         provision_doctor doctor ;;
        doctor-fix)     provision_doctor doctor-fix ;;
        *) provision_result "$action" false "unknown action" ;;
    esac
    rm -f "$request" 2>/dev/null || true
}

provision_main "$@"
