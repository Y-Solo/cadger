# =============================================================================
# src/shell/checks.sh — the one diagnostic engine.
#
# cadger ships a lot of moving parts that live on a machine nobody watches: an
# immutable OS that updates itself, a GPU driver that updates with it, two
# containers, a shared directory, a polkit rule. The answer to "does it still
# work after the update?" is a diagnostic that is part of the product, not a
# 200-line script someone has to find.
#
# Design rules:
#   * READ-ONLY. Nothing here changes anything; repairs live in cmd_doctor.sh
#     behind --fix, which re-executes with the privileges that step needs.
#   * Every check declares whether it needs root. A check that cannot run says
#     so and is counted as "skipped", never as a failure: `cadger doctor` must be
#     useful to the person who owns the machine, as a plain user.
#   * A missing optional piece (the polkit rule when idle power-off is disabled,
#     the Wake-on-LAN link when NetworkManager is used instead) is INFO, not a
#     failure. A diagnostic that cries wolf gets ignored.
# =============================================================================
# shellcheck shell=bash

DOCTOR_PASS=0 DOCTOR_FAIL=0 DOCTOR_WARN=0 DOCTOR_SKIP=0
DOCTOR_HINTS=()

doctor_section() { printf '\n%s== %s ==%s\n' "$C_STEP" "$1" "$C_OFF"; }
doctor_ok()   { printf '  %s[ OK ]%s %s\n' "$C_OK"   "$C_OFF" "$*"; DOCTOR_PASS=$((DOCTOR_PASS+1)); }
doctor_fail() { printf '  %s[FAIL]%s %s\n' "$C_ERR"  "$C_OFF" "$*"; DOCTOR_FAIL=$((DOCTOR_FAIL+1)); }
doctor_warn() { printf '  %s[WARN]%s %s\n' "$C_WARN" "$C_OFF" "$*"; DOCTOR_WARN=$((DOCTOR_WARN+1)); }
doctor_info() { printf '  %s[ -- ]%s %s\n' "$C_DIM"  "$C_OFF" "$*"; }
doctor_skip() { printf '  %s[skip]%s %s\n' "$C_DIM"  "$C_OFF" "$*"; DOCTOR_SKIP=$((DOCTOR_SKIP+1)); }

# A hint is printed once, at the end, so the fast path stays readable.
doctor_hint() { DOCTOR_HINTS+=("$1"); }

doctor_have_root() { [ "$(id -u)" = 0 ]; }

# Run a check that needs root: reports a skip (not a failure) otherwise.
doctor_require_root() {  # doctor_require_root "what needs root"
    if doctor_have_root; then return 0; fi
    doctor_skip "$1 (needs root: sudo cadger doctor --root)"
    return 1
}

# --- run everything ----------------------------------------------------------
doctor_run_all() {
    doctor_check_identity
    doctor_check_groups
    doctor_check_files
    doctor_check_state
    doctor_check_engines
    doctor_check_settings
    doctor_check_gpu
    doctor_check_wol
    doctor_check_api
    doctor_check_flags
    doctor_check_disk
    doctor_check_units
    doctor_check_journal
}

doctor_summary() {
    printf '\n%s== summary ==%s\n' "$C_STEP" "$C_OFF"
    printf '  %d ok, %d failed, %d warning, %d skipped\n' \
        "$DOCTOR_PASS" "$DOCTOR_FAIL" "$DOCTOR_WARN" "$DOCTOR_SKIP"
    if [ "${#DOCTOR_HINTS[@]}" -gt 0 ]; then
        printf '\n  %sTo fix:%s\n' "$C_WARN" "$C_OFF"
        local h; for h in "${DOCTOR_HINTS[@]}"; do printf '    - %s\n' "$h"; done
    fi
    [ "$DOCTOR_FAIL" -eq 0 ] || return 1
    return 0
}

# --- 1. the service account --------------------------------------------------
doctor_check_identity() {
    doctor_section "1. service account"
    if id "$CADGER_LLM_USER" >/dev/null 2>&1; then
        doctor_ok "account '$CADGER_LLM_USER' exists (uid=$(id -u "$CADGER_LLM_USER"))"
    else
        doctor_fail "account '$CADGER_LLM_USER' is missing — is cadger installed?"
        return 0
    fi
    local uid; uid="$(id -u "$CADGER_LLM_USER")"
    [ -f "/var/lib/systemd/linger/$CADGER_LLM_USER" ] \
        && doctor_ok "linger enabled (the containers start at boot, without a login)" \
        || doctor_fail "linger is NOT enabled: nothing would start at boot"
    grep -q "^$CADGER_LLM_USER:" /etc/subuid 2>/dev/null \
        && doctor_ok "subuid: $(grep "^$CADGER_LLM_USER:" /etc/subuid)" \
        || doctor_fail "no subuid range: rootless podman cannot work"
    grep -q "^$CADGER_LLM_USER:" /etc/subgid 2>/dev/null \
        && doctor_ok "subgid: $(grep "^$CADGER_LLM_USER:" /etc/subgid)" \
        || doctor_warn "no subgid range"
    [ -d "/run/user/$uid" ] \
        && doctor_ok "runtime dir /run/user/$uid" \
        || doctor_warn "runtime dir /run/user/$uid is missing (the user manager may be down)"
}

# --- 2. the human's groups ---------------------------------------------------
# Membership matters twice: in the shell (writing models.conf) and in the
# systemd session (passing the group into the 'try' container).
doctor_check_groups() {
    doctor_section "2. groups of the human user"
    local caller="${SUDO_USER:-$(id -un)}"
    getent group "$CADGER_GROUP" >/dev/null 2>&1 \
        && doctor_ok "group '$CADGER_GROUP' exists (gid=$(getent group "$CADGER_GROUP" | cut -d: -f3))" \
        || doctor_fail "group '$CADGER_GROUP' is missing — nobody could manage models"
    if [ "$caller" = root ]; then
        doctor_skip "group membership of the human user (running as root)"
        return 0
    fi
    id -nG "$caller" 2>/dev/null | tr ' ' '\n' | grep -qx "$CADGER_GROUP" \
        && doctor_ok "$caller is in '$CADGER_GROUP' (models can be managed with no root)" \
        || doctor_fail "$caller is NOT in '$CADGER_GROUP' — log out and back in"
    id -nG "$caller" 2>/dev/null | tr ' ' '\n' | grep -qx systemd-journal \
        && doctor_ok "$caller is in 'systemd-journal' (cadger logs)" \
        || doctor_warn "$caller is not in 'systemd-journal': 'cadger logs' will fail"
    if user_manager_has_group "$caller"; then
        doctor_ok "the systemd session carries '$CADGER_GROUP' ('cadger try' can reach the store)"
    else
        doctor_fail "the systemd session does NOT carry '$CADGER_GROUP' — 'cadger try' would fail.
    Log out fully and back in (or reboot); 'newgrp' is not enough for a service."
    fi
}

# --- 3. deployed files -------------------------------------------------------
# This list IS the host footprint. If a check here fails, the machine has drifted
# from what the installer promised.
doctor_check_files() {
    doctor_section "3. deployed files"
    local f
    for f in "$CADGER_UNIT_DIR/cadger-llm.container" \
             "$CADGER_UNIT_DIR/cadger-controller.container" \
             "$CADGER_ENV_DIR/cadger.env" \
             "$CADGER_BIN" "$CADGER_ADMIN_BIN"; do
        if [ -f "$f" ]; then
            doctor_ok "$f"
        elif [ -r "$(dirname "$f")" ]; then
            doctor_fail "$f is MISSING (re-run: sudo ./install.sh)"
        else
            # Present but unreachable: cadger.env is 0600 root-owned inside a 0700
            # directory, so a non-root user cannot even look at it. Calling such a file
            # "MISSING (re-run the installer)" sends the human to fix a non-problem,
            # which is worse than admitting the check cannot see.
            doctor_info "$f: cannot check as this user (its directory is not readable)"
        fi
    done
    # The same reasoning as above, and it bit for real: /etc/polkit-1/rules.d is
    # drwxr-x--- root:polkitd on a stock system, so a plain user cannot even SEARCH it.
    # '[ -f ]' then answers "no" for a rule that is sitting right there, and this check
    # reported a machine with no power-off grant while it had one - a diagnostic crying
    # wolf, which the header above says gets ignored. Only a check that could look gets
    # to conclude anything; '-x' on the directory is exactly "can I stat a name in it".
    if [ -f "$CADGER_POLKIT_FILE" ]; then
        doctor_ok "$CADGER_POLKIT_FILE (idle power-off + restart grant)"
    elif [ -x "$(dirname "$CADGER_POLKIT_FILE")" ]; then
        doctor_info "$CADGER_POLKIT_FILE absent (idle power-off is disabled)"
    else
        doctor_skip "$CADGER_POLKIT_FILE: cannot check as this user (its directory is not searchable)"
    fi
    # Wake-on-LAN: NetworkManager keeps it in the connection profile (no file at
    # all), the .link file is only the fallback for systems without NM.
    if [ -f "$CADGER_WOL_FALLBACK" ] && grep -q 'WakeOnLan=magic' "$CADGER_WOL_FALLBACK" 2>/dev/null; then
        doctor_ok "$CADGER_WOL_FALLBACK (Wake-on-LAN, systemd-networkd fallback)"
    elif command -v nmcli >/dev/null 2>&1 && nmcli -g 802-3-ethernet.wake-on-lan connection show "$(nm_active_connection)" 2>/dev/null | grep -qi magic; then
        doctor_ok "Wake-on-LAN enabled on the NetworkManager profile '$(nm_active_connection)'"
    else
        doctor_warn "no Wake-on-LAN configuration found: the machine cannot be woken from power off"
        doctor_hint "enable Wake-on-LAN:  sudo ./install.sh  (or: nmcli connection modify <name> 802-3-ethernet.wake-on-lan magic)"
    fi
}

# The interface the default route would use. This one-liner used to live three times in
# the tree (here twice, once in the CLI's agent prompt), and a reading of the live network
# that differs between its callers is how two diagnostics come to describe the same machine
# differently.
default_iface() {
    ip -o route get 1.1.1.1 2>/dev/null | sed -n 's/.*dev \([^ ]*\).*/\1/p' | head -1
}

# Is CADGER_GROUP present in a user manager's OWN process? That process is what starts the
# container, and keep-groups forwards ITS group list - so a membership in the login session
# is not the same thing. Written once because it existed twice (here and in the CLI's `try`),
# and two readings of /proc drift apart while both look right.
user_manager_has_group() {  # user_manager_has_group [USER]
    local user="${1:-$(id -u)}" gid pid
    gid="$(getent group "$CADGER_GROUP" | cut -d: -f3 || true)"
    [ -n "$gid" ] || return 1
    pid="$(ps -u "$user" -o pid=,args= 2>/dev/null | awk '/systemd --user/ && !/awk/ {print $1; exit}')"
    [ -n "$pid" ] || return 1
    awk -v g="$gid" '/^Groups:/{for (i = 2; i <= NF; i++) if ($i == g) f = 1} END{exit(f ? 0 : 1)}' "/proc/$pid/status"
}

# The active NetworkManager connection name of the default-route interface.
nm_active_connection() {
    local iface
    iface="$(default_iface)"
    [ -n "$iface" ] || return 0
    nmcli -g GENERAL.CONNECTION device show "$iface" 2>/dev/null | head -1
}

doctor_check_state() {
    doctor_section "4. shared state directory"
    if [ ! -d "$CADGER_STATE_DIR" ]; then
        doctor_fail "$CADGER_STATE_DIR is missing"
        return 0
    fi
    doctor_ok "$CADGER_STATE_DIR ($(stat -c '%A %U:%G' "$CADGER_STATE_DIR" 2>/dev/null))"
    local f
    for f in "$CADGER_MODELS_CONF" "$CADGER_SETTINGS_CONF" "$CADGER_KNOWN_LIST" "$CADGER_ENGINE_ENV"; do
        if [ ! -e "$f" ]; then doctor_warn "$f is absent (re-install to recreate it)"; continue; fi
        if file_is_group_writable "$f"; then
            doctor_ok "$(basename "$f") ($(stat -c '%A %U:%G' "$f"))"
        else
            doctor_warn "$(basename "$f") is not group-writable: editing it with no root would fail"
            doctor_hint "fix permissions:  sudo ./install.sh  (idempotent)"
        fi
    done
    [ -d "$CADGER_DATA_DIR" ] \
        && doctor_ok "$CADGER_DATA_DIR ($(du -sh "$CADGER_DATA_DIR" 2>/dev/null | cut -f1) of models)" \
        || doctor_warn "$CADGER_DATA_DIR is missing (models would be re-downloaded)"
    [ -d "$CADGER_GGUF_DIR" ] \
        && doctor_ok "$CADGER_GGUF_DIR (GGUF shared by every engine)" \
        || doctor_info "$CADGER_GGUF_DIR absent (only GGUF engines need it)"
}

# --- 5. engine descriptors ---------------------------------------------------
# A descriptor is data, and data can be wrong. Every check here corresponds to a
# way the supervisor could fail at startup with a message nobody understands.
doctor_check_engines() {
    doctor_section "5. engines"
    local names; names="$(engine_names)"
    if [ -z "$names" ]; then
        doctor_fail "no engine descriptor in $CADGER_ENGINES_DIR"
        return 0
    fi
    doctor_ok "descriptors: $(printf '%s' "$names" | tr '\n' ' ')"
    local n cmd img url
    for n in $names; do
        cmd="$(engine_get "$n" CMD)"
        if [ -z "$cmd" ]; then
            doctor_fail "$n: no CMD — the supervisor could not start anything"
            continue
        fi
        # The RESOLVED image, not the raw descriptor line: 'IMAGE=...:{flavor}@{digest}'
        # is a template whose {flavor}/{digest} the resolver fills in. Checking the
        # template reported "not digest-pinned" for an engine that IS pinned - a
        # diagnostic calling a healthy thing broken.
        img="$(engine_image "$n")"
        url="$(engine_get "$n" BUILD_URL)"
        if [ -z "$img" ] && [ -z "$url" ]; then
            doctor_fail "$n: neither IMAGE nor BUILD_URL (nothing to run)"
        elif [ -z "$img" ]; then
            doctor_ok "$n: built from $(basename "$url") @ $(engine_built_get "$n" ref || echo 'not built yet')"
        else
            case "$img" in
                *'{'*|*:@*|*:)
                    # The resolver could not complete the reference - either a placeholder
                    # is still standing, or the flavour and digest were substituted with
                    # nothing, which leaves a tag like "engine:" behind. This host has no
                    # flavour for this engine in that case, and no digest can be judged:
                    # calling it "not digest-pinned" claims something the check cannot
                    # know, which is the same mistake as judging the raw template.
                    doctor_info "$n: image not resolved for this host ($img)" ;;
                *:latest)   doctor_fail "$n: pins a MOVING tag ($img) — it can change under you" ;;
                *@sha256:*) doctor_ok "$n: image digest-pinned" ;;
                *)          doctor_warn "$n: image $img is not digest-pinned" ;;
            esac
        fi
        # Every {placeholder} must be one the renderer knows. Comments and the
        # IMAGE line are excluded on purpose: comments may mention a placeholder to
        # document it, and {flavor}/{digest} on the IMAGE line are resolved by the
        # image resolver (engine_image), not by the command renderer.
        local ph
        for ph in $(grep -v -e '^#' -e '^IMAGE=' "$(engine_conf "$n")" 2>/dev/null \
                    | grep -o '{[a-z_]*}' | sort -u); do
            # The surrounding spaces make this a pattern match, and SC2194 cannot
            # tell that from a typo: it is the standard way to match a word in a
            # case statement.
            # shellcheck disable=SC2194
            case " {ref} {family} {model} {name} {path} {context} {kv} {vision} {store} \
                   {port} {gguf} {engine_ref} {commit} {flavor} {cuda_arch} " in
                *" $ph "*) : ;;
                *) doctor_fail "$n: placeholder $ph is not rendered by the supervisor or the CLI" ;;
            esac
        done
    done
    local eng; eng="$(active_engine)"
    if engine_exists "$eng"; then
        doctor_ok "active engine: $eng"
    else
        doctor_fail "active engine '$eng' has no descriptor in $CADGER_ENGINES_DIR"
    fi
}

# --- 6. settings -------------------------------------------------------------
doctor_check_settings() {
    doctor_section "6. runtime settings"
    local idle engine port
    idle="$(kv_get "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT)"
    case "$idle" in
        ''|*[!0-9]*) doctor_warn "IDLE_TIMEOUT='$idle' is not a whole number (the controller would use its default)" ;;
        *)           doctor_ok "idle power-off after ${idle}s$([ "$idle" = 0 ] && echo ' (disabled)')" ;;
    esac
    # The machine's OWN power management, which competes with ours. GNOME suspends
    # an idle desktop; cadger powers the machine off when nobody is at the keyboard.
    # When both exist it is not a draw: a suspend parks the engine with the GPU still
    # loaded, and a handful of them in a row is how an NVIDIA display comes back
    # black — the machine is alive, the compositor is not. Say it once, where the
    # idle timeout is already being discussed.
    if command -v gsettings >/dev/null 2>&1; then
        local desk
        # dconf is PER USER, and root's is empty - so `gsettings get` as root answers with the
        # schema's default, 'suspend', and the doctor warned about a setting it had never read
        # on a machine whose owner had already set 'nothing'. Measured: the same doctor, same
        # machine, said 'nothing' as the user and 'suspend' under sudo. This file already has
        # the honest form of this for the polkit rule - say you cannot check, rather than
        # report a value that belongs to somebody else.
        if [ "$(id -u)" = 0 ]; then
            desk=""
        else
            desk="$(gsettings get org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 2>/dev/null || true)"
        fi
        case "$desk" in
            suspend|hibernate|"'suspend'"|"'hibernate'")
                doctor_warn "this desktop suspends the machine when idle ('sleep-inactive-ac-type' is $desk) — the engine is parked mid-flight and the display may not survive the resume"
                doctor_hint "let cadger own the idle policy instead:  gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'"
                ;;
            "") doctor_info "the desktop's idle policy is not readable as this user (dconf is per user): check it as the person who uses this machine" ;;
            *) : ;;
        esac
    fi
    engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"
    doctor_ok "engine: ${engine:-llamacpp (default)}"
    port="$(api_port)"
    # The effective port has three possible sources - CADGER_PROXY_PORT, settings.conf,
    # the built-in default - and api_port() does not say which one won. The old line
    # named settings.conf unconditionally, a source this check never read; the value
    # is what the doctor can honestly report.
    doctor_ok "API port: $port"
    doctor_info "client auth: none — any host that can reach this port is served (trusted LAN)"
}

# --- 7. GPU + CDI ------------------------------------------------------------
# The driver is updated by the IMMUTABLE OS, in lockstep with the kernel, and a
# container GPU runs through a CDI spec generated from that driver. A stale spec
# is the single most likely way an OS update breaks cadger: the containers would
# fail to start with a message about a missing device. So the driver version the
# spec was generated from is recorded at install time and compared here.
doctor_check_gpu() {
    doctor_section "7. GPU"
    if ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi -L >/dev/null 2>&1; then
        if [ -d /dev/dri ]; then
            doctor_ok "GPU without NVIDIA tooling (AMD/Intel): /dev/dri is present"
        else
            doctor_warn "no GPU detected by nvidia-smi, and no /dev/dri"
        fi
        return 0
    fi
    local drv; drv="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ')"
    doctor_ok "NVIDIA driver ${drv:-unknown}"
    local spec=""
    local cand
    for cand in "$CADGER_LLM_HOME/.config/cdi/nvidia.yaml" /etc/cdi/nvidia.yaml /var/run/cdi/nvidia.yaml; do
        [ -f "$cand" ] && { spec="$cand"; break; }
    done
    if [ -z "$spec" ]; then
        doctor_fail "no NVIDIA CDI specification found: the containers cannot see the GPU"
        doctor_hint "generate it:  sudo cadger-admin doctor --fix   (writes it in the service account's home, no /etc edit)"
        return 0
    fi
    doctor_ok "CDI specification: $spec"
    local recorded=""
    [ -r "$CADGER_STATE_DIR/gpu.driver" ] && recorded="$(cat "$CADGER_STATE_DIR/gpu.driver" 2>/dev/null)"
    if [ -z "$recorded" ]; then
        doctor_info "no driver version recorded at install time (an older install)"
    elif [ "$recorded" = "$drv" ]; then
        doctor_ok "CDI generated for the running driver ($drv)"
    else
        doctor_warn "the driver changed since the CDI spec was generated ($recorded -> $drv)"
        doctor_hint "refresh it:  sudo cadger-admin doctor --fix"
    fi
}

# --- 8. Wake-on-LAN ----------------------------------------------------------
doctor_check_wol() {
    doctor_section "8. wake on demand"
    local iface mac
    iface="$(default_iface)"
    # A glob rather than 'ls | grep': an interface name is a file name, and one
    # may contain characters ls would escape.
    # shellcheck disable=SC2010
    [ -n "$iface" ] || iface="$(ls /sys/class/net | grep -vE '^lo$' | head -1)"
    mac="$(cat "/sys/class/net/${iface}/address" 2>/dev/null)"
    doctor_ok "interface $iface, MAC ${mac:-unknown}"
    if command -v ethtool >/dev/null 2>&1; then
        local wol; wol="$(ethtool "$iface" 2>/dev/null | sed -n 's/.*Wake-on: \(.*\)/\1/p')"
        case "$wol" in
            *g*) doctor_ok "Wake-on-LAN armed right now (ethtool: $wol)" ;;
            '')  doctor_info "ethtool reports nothing for $iface" ;;
            *)   doctor_warn "Wake-on-LAN is not armed right now (ethtool: $wol) — it applies at the next boot if configured" ;;
        esac
    else
        doctor_info "ethtool not installed: the 'armed right now' state cannot be read (the persistent setting is what matters)"
    fi
}

# --- 9. the API --------------------------------------------------------------
doctor_check_api() {
    doctor_section "9. API"
    local port; port="$(api_port)"
    if api_health 3; then
        doctor_ok "http://$(api_host):$port/health -> ok"
    else
        doctor_warn "the controller does not answer on port $port (the machine may be off, or the service is down)"
        doctor_hint "if this machine should be serving:  systemctl --user -M $CADGER_LLM_USER@.host status $CADGER_CONTROLLER_UNIT"
        return 0
    fi
    local models
    if models="$(api_models 10)"; then
        doctor_ok "GET /models answered"
        doctor_info "$(printf '%s' "$models" | tr -d '\n' | cut -c1-160)"
    else
        doctor_warn "GET /models failed (is the controller up? the engine may still be loading)"
    fi
}

# --- 10. the two flags -------------------------------------------------------
# They explain the current behaviour better than any status: 'stop' means a human
# is at the keyboard (the LLM is paused on purpose), 'try' means a test instance
# holds the GPU.
doctor_check_flags() {
    doctor_section "10. state flags"
    if [ -e "$CADGER_STOP_FLAG" ]; then
        doctor_info "$CADGER_STOP_FLAG present: a human is logged in, the engine is paused (this is normal)"
    else
        doctor_info "no stop flag: the engine is allowed to serve"
    fi
    if [ -e "$CADGER_TRY_FLAG" ]; then
        doctor_info "$CADGER_TRY_FLAG present: a 'cadger try' instance holds the GPU"
    fi
}

# --- 11. disk ----------------------------------------------------------------
# The model store is 10-40 GB. Running out of space looks like a network problem
# ("the download stopped"), so it is worth checking before blaming the network.
doctor_check_disk() {
    doctor_section "11. disk"
    local avail
    avail="$(df -Pk "$CADGER_STATE_DIR" 2>/dev/null | awk 'NR==2 {printf "%.1f", $4/1048576}')"
    if [ -n "$avail" ]; then
        if [ "${avail%%.*}" -lt 5 ]; then
            doctor_warn "${avail} GB free on $CADGER_STATE_DIR — a model download may not fit"
        else
            doctor_ok "${avail} GB free on $CADGER_STATE_DIR"
        fi
    fi
}

# --- 12. systemd units (root) ------------------------------------------------
doctor_check_units() {
    doctor_section "12. services"
    doctor_require_root "service state" || return 0
    local u; u="$CADGER_LLM_USER@.host"
    systemctl --user -M "$u" is-active "$CADGER_CONTROLLER_UNIT" >/dev/null 2>&1 \
        && doctor_ok "$CADGER_CONTROLLER_UNIT active" \
        || doctor_fail "$CADGER_CONTROLLER_UNIT is NOT active"
    if systemctl --user -M "$u" is-active "$CADGER_LLM_UNIT" >/dev/null 2>&1; then
        doctor_ok "$CADGER_LLM_UNIT active"
    else
        doctor_info "$CADGER_LLM_UNIT inactive (expected while a human is logged in)"
    fi
    local images
    images="$(run_as_llm podman images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '^localhost/cadger' || true)"
    if [ -n "$images" ]; then
        doctor_ok "images: $(printf '%s' "$images" | tr '\n' ' ')"
    else
        doctor_warn "no cadger image in the service account's storage"
    fi
    # The failure this project is prone to: everything LOOKS installed, and the
    # machine serves the image from three days ago because a rebuild was never
    # restarted. Comparing the container's image ID with the ID the tag points to
    # now is the only check that sees the difference.
    local unit_f want want_id run_id
    unit_f="${CADGER_LLM_HOME:-/home/$CADGER_LLM_USER}/.config/containers/systemd/${CADGER_LLM_UNIT%.service}.container"
    if [ -r "$unit_f" ]; then
        want="$(sed -n 's/^Image=//p' "$unit_f" | head -1)"
        if [ -n "$want" ]; then
            run_id="$(run_as_llm podman inspect --format '{{.Image}}' "${CADGER_LLM_UNIT%.service}" 2>/dev/null | head -1)"
            want_id="$(run_as_llm podman image inspect --format '{{.Id}}' "$want" 2>/dev/null | head -1)"
            if [ -z "$run_id" ]; then
                doctor_info "${CADGER_LLM_UNIT%.service} has no container right now (expected while a human is logged in)"
            elif [ -z "$want_id" ]; then
                # want is the tag the unit names; when the service account's storage cannot
                # resolve it (a pruned image, a failed inspect) there is no second id to
                # compare. This used to fall through to OK - a successful comparison this
                # check never made. An empty read is 'cannot check', never a pass.
                doctor_info "the image ${want} is not in the service account's storage: cannot compare it with the running container"
            elif [ "$want_id" != "$run_id" ]; then
                doctor_warn "the engine running is NOT the image ${want} names now — a rebuild was not restarted: cadger restart"
            else
                doctor_ok "the running engine is the image ${want} names now"
            fi
        fi
    else
        doctor_info "unit file not readable as this user: $unit_f"
    fi
}

# --- 13. journal (root) ------------------------------------------------------
# How far back 'recent errors' looks. The heading names this window, so the label and the
# query agree: the section used to ask for the tail of the journal with no time bound, which
# on an idle machine is lines from days before - presented under the word 'recent'.
CADGER_JOURNAL_WINDOW=24h

# The journal lines worth reporting, from journalctl's output on stdin.
#
# Asked as `journalctl -p warning` this check warned on every clean run, because journald
# gives a service's STDERR priority 3 (err) - and cadger's own log goes to stderr through
# Python's StreamHandler. So the filter selected every line the controller ever wrote, INFO
# included, and the doctor cried wolf about a machine that had just started normally. The
# level is in the message itself (`[cadger] INFO ...`), so that is what gets asked here.
controller_journal_findings() {
    grep -E ' (WARNING|ERROR|CRITICAL) ' || true
}

doctor_check_journal() {
    doctor_section "13. recent errors (last $CADGER_JOURNAL_WINDOW)"
    doctor_require_root "journals" || return 0
    local out
    # -q matters: without it journalctl prints "-- No entries --" on STDOUT and exits 0, so
    # a machine with a perfectly clean journal was told it had warnings or errors. That is
    # the crying-wolf failure this file's own header says ends with nobody reading it.
    #
    # --since matters for the same reason, one step further out: asking for the last 200
    # lines with no time bound means that on an idle machine the tail of the journal is
    # days old, and this section was calling those lines 'recent'. A label the code cannot
    # back, in a section meant to be read when something is wrong. The window is named in
    # the heading, so a reader knows what 'recent' means here.
    out="$(journalctl -q "_SYSTEMD_USER_UNIT=$CADGER_CONTROLLER_UNIT" --since "$CADGER_JOURNAL_WINDOW ago" \
           -n 200 --no-pager 2>/dev/null | controller_journal_findings)"
    if [ -n "$out" ]; then
        printf '%s\n' "$out" | sed 's/^/  /'
        doctor_warn "warnings or errors in the controller journal (above)"
    else
        doctor_ok "no warning in the controller journal in the last $CADGER_JOURNAL_WINDOW"
    fi
}

# run_as_llm: run a command as the service account with the environment podman
# needs. A transient systemd unit is used because it gives a correct loginuid and
# HOME — with 'setpriv' podman resolves the wrong subuid range, and Bluefin has no
# 'runuser' at all.
run_as_llm() {
    local uid gid
    uid="$(id -u "$CADGER_LLM_USER")"; gid="$(id -g "$CADGER_LLM_USER")"
    if command -v systemd-run >/dev/null 2>&1; then
        run systemd-run --collect --wait --pipe --quiet --uid="$uid" --gid="$gid" \
            --setenv=HOME="$CADGER_LLM_HOME" \
            --setenv=XDG_RUNTIME_DIR="/run/user/$uid" \
            --setenv=DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@"
    else
        run su -l "$CADGER_LLM_USER" -s /bin/bash -c "$(printf '%q ' "$@")"
    fi
}
