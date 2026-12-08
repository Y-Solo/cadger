# =============================================================================
# src/installer/lib/account.sh — the service account, the group, and the shared
# state directory.
#
# Everything cadger owns on the host lives in ONE directory (/var/lib/cadger) and
# in one service account's home. That is the whole footprint outside the two
# container images, and it is why uninstalling is a short, checkable operation
# rather than an archaeology project.
#
# Ownership is the security model in miniature:
#   * the directory is group-writable (2770) for the 'cadger' group, so the human
#     can change models with NO root;
#   * it is owned by the service account, which owns nothing of the human's;
#   * setgid (the '2' in 2770) is not decoration: it makes every file created in
#     there belong to the group, so an atomic replace by the human does not lose
#     the group and lock the service account out.
# =============================================================================
# shellcheck shell=bash

installer_ensure_account() {
    log_step "Service account '$CADGER_LLM_USER'"
    if id "$CADGER_LLM_USER" >/dev/null 2>&1; then
        log_ok "already present (uid=$(id -u "$CADGER_LLM_USER"))"
    else
        run useradd --create-home --shell /bin/bash "$CADGER_LLM_USER"
        log_ok "created"
        # Record that WE created it, so 'cadger uninstall' can tell the difference
        # between an account of ours and one that was already there.
        run install -d "$CADGER_STATE_DIR"
        run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" /dev/null \
            "$CADGER_STATE_DIR/account-created"
    fi
    # Linger is what starts the account's containers at BOOT, with nobody logged
    # in. Without it the machine would only serve after someone logged in — the
    # opposite of the whole idea.
    run loginctl enable-linger "$CADGER_LLM_USER"
    run systemctl start "user@$(id -u "$CADGER_LLM_USER").service" 2>/dev/null || true
    if [ "${DRY_RUN:-0}" = 0 ]; then
        local uid; uid="$(id -u "$CADGER_LLM_USER")"
        local i; i=0
        while [ "$i" -lt 20 ] && [ ! -d "/run/user/$uid" ]; do sleep 0.5; i=$((i + 1)); done
        [ -d "/run/user/$uid" ] || cadger_die \
            "the runtime directory /run/user/$uid never appeared: the user manager for '$CADGER_LLM_USER' is not running"
        log_ok "runtime directory /run/user/$uid ready"
    fi
    # Rootless podman maps container identities through a subuid/subgid range.
    # Missing ranges fail much later, inside a container, with a confusing error.
    if [ "${DRY_RUN:-0}" = 0 ]; then
        grep -q "^$CADGER_LLM_USER:" /etc/subuid || log_warn \
            "no subuid range for '$CADGER_LLM_USER' (rootless podman may fail): usermod --add-subuids 100000-165535 --add-subgids 100000-165535 $CADGER_LLM_USER"
    fi
}

# The human group and the human's own memberships. Two groups are involved and
# both need a RE-LOGIN to take effect, which is why the installer says so at the
# end instead of letting the first command fail mysteriously.
installer_ensure_group() {
    log_step "Human access (group '$CADGER_GROUP')"
    getent group "$CADGER_GROUP" >/dev/null 2>&1 || run groupadd --system "$CADGER_GROUP"
    if [ -z "${CALLER:-}" ] || [ "$CALLER" = root ]; then
        log_warn "no SUDO_USER: skipping the per-user steps (CLI in ~/.local/bin, group membership)"
        return 0
    fi
    # Membership of 'cadger' is what lets the human manage models and settings;
    # 'systemd-journal' is what lets 'cadger logs' read the service account's
    # journal without sudo. Both are additive and reversible.
    run usermod -aG "$CADGER_GROUP" "$CALLER"
    if ! id -nG "$CALLER" 2>/dev/null | tr ' ' '\n' | grep -qx systemd-journal; then
        run usermod -aG systemd-journal "$CALLER" || \
            log_warn "could not add $CALLER to 'systemd-journal': 'cadger logs' will need sudo"
    fi
    log_ok "$CALLER added to '$CADGER_GROUP' and 'systemd-journal' (a re-login is needed)"
}

# The shared state directory and its files. Every file is created with the mode
# and the group the runtime needs, and NEVER overwritten if it already exists:
# re-running the installer must not throw away models, settings or extra engine
# settings.
installer_ensure_state() {
    log_step "Shared state directory ($CADGER_STATE_DIR)"
    run install -d -m 2770 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$CADGER_STATE_DIR"
    run install -d -m 2775 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$CADGER_ENGINES_DIR"
    run install -d -m 2770 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$CADGER_DATA_DIR"
    # The shared GGUF folder only makes sense for engines that declare it, but
    # creating it unconditionally keeps 'cadger fetch' working before the first
    # engine start — and it costs one empty directory.
    run install -d -m 2775 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$CADGER_GGUF_DIR"
    [ -e "$CADGER_KNOWN_LIST" ] || \
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" /dev/null "$CADGER_KNOWN_LIST"
    [ -e "$CADGER_ENGINE_ENV" ] || \
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$SELF/config/engine.env" "$CADGER_ENGINE_ENV"
    if [ ! -e "$CADGER_MODELS_CONF" ]; then
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" \
            "$SELF/config/models.conf" "$CADGER_MODELS_CONF"
        # The shipped default model belongs to the default engine. On any other
        # engine that reference may be unknown, so the engine's own DEFAULT_MODEL
        # wins when it declares one — a fresh install must never start on a model
        # its engine cannot resolve.
        local dmodel; dmodel="$(engine_get "$ENGINE" DEFAULT_MODEL)"
        if [ -n "$dmodel" ]; then
            installer_set_model_ref "$dmodel"
            log_ok "default model for $ENGINE: $dmodel"
        fi
    fi
    if [ ! -e "$CADGER_SETTINGS_CONF" ]; then
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" \
            "$SELF/config/settings.conf" "$CADGER_SETTINGS_CONF"
    fi
    # The descriptors are the interface to every engine: refreshed on every
    # install (a fixed bug in a descriptor must reach the machine), while the
    # '.built' files next to them record what each built engine came from.
    run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" \
        "$SELF"/engines/*.conf "$CADGER_ENGINES_DIR/"
    log_ok "models, settings, engine descriptors and the store are in place"
}

# Set REF/FAMILY/MODEL in models.conf, keeping the tuning (CONTEXT/KV/VISION).
#
# NEVER over an existing selection. A re-install must not change what the machine
# serves: a human chose that, with 'cadger pull' or the API, and no install has the
# standing to undo it in silence. Two callers used to write here unconditionally -
# the download step ("the engine will serve this file") and the engine's
# DEFAULT_MODEL - and a real install reverted a model a human had selected minutes
# earlier, which also left the file's VISION describing the model that was no longer
# there. A model downloaded by an install is offered (it lands in the store, so it
# appears in 'available'), not imposed.
#
# The exception is an ENGINE change: the reference shapes differ between engines
# ("repo:quant" means nothing to the poly engine), so a selection made for another
# engine is stale and IS replaced.
installer_set_model_ref() {  # installer_set_model_ref REF
    local ref="$1" family model current current_engine
    current="$(kv_get "$CADGER_MODELS_CONF" REF 2>/dev/null || true)"
    current_engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE 2>/dev/null || true)"
    if [ -n "$current" ] && [ "$current_engine" = "${ENGINE:-}" ]; then
        log_info "keeping the model this machine serves: $current  (a re-install does not switch it)"
        return 0
    fi
    if [ -n "$current" ]; then
        log_info "engine changed ($current_engine -> ${ENGINE:-}): replacing the stale reference $current"
    fi
    family="${ref%%/*}"; model="${ref#*/}"; [ "$model" = "$ref" ] && model=""
    # "file:<name>" is a .gguf already in the store (see the CLI's fetch). It holds no
    # slash, so the split above would put the whole reference in FAMILY and leave MODEL
    # empty - and GET /models would report that nonsense to a remote agent. Split it the
    # way the reference actually reads: family 'file', model the file name.
    case "$ref" in
        file:*) family="file"; model="${ref#file:}" ;;
    esac
    kv_set "$CADGER_MODELS_CONF" REF "$ref" 0664
    kv_set "$CADGER_MODELS_CONF" FAMILY "$family" 0664
    kv_set "$CADGER_MODELS_CONF" MODEL "$model" 0664
}

# The runtime settings the human can change without root. The values come from
# the shipped config/ files, and from the command line when the install is
# unattended. settings.conf is the source of truth afterwards: the CLI and the
# controller read it, which is why PROXY_PORT is mirrored here even though the
# container's own environment also carries it.
installer_write_settings() {
    [ "${DRY_RUN:-0}" = 0 ] || return 0
    kv_set "$CADGER_SETTINGS_CONF" ENGINE "$ENGINE" 0664
    kv_set "$CADGER_SETTINGS_CONF" PROXY_PORT "$PROXY_PORT" 0664
    [ -n "${IDLE_TIMEOUT_ARG:-}" ] && kv_set "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT "$IDLE_TIMEOUT_ARG" 0664
    chgrp "$CADGER_GROUP" "$CADGER_SETTINGS_CONF" 2>/dev/null || true
    chmod 0664 "$CADGER_SETTINGS_CONF" 2>/dev/null || true
    log_ok "settings: engine=$ENGINE port=$PROXY_PORT idle=${IDLE_TIMEOUT_ARG:-$IDLE_TIMEOUT}s"
}

# Read the values the containers get from config/cadger.env, so the installer can
# report them and mirror them into settings.conf. The env file itself is installed
# verbatim: it is the one file the containers read at startup.
installer_read_env_config() {
    local env_file="$SELF/config/cadger.env"
    [ -r "$env_file" ] || cadger_die "the package is incomplete: $env_file is missing"
    PROXY_PORT="$(sed -n 's/^PROXY_PORT=//p' "$env_file" | tail -1)"; PROXY_PORT="${PROXY_PORT:-$CADGER_PROXY_PORT_DEFAULT}"
    LLM_PORT="$(sed -n 's/^LLM_PORT=//p' "$env_file" | tail -1)"; LLM_PORT="${LLM_PORT:-$CADGER_LLM_PORT_DEFAULT}"
    IDLE_TIMEOUT="$(sed -n 's/^IDLE_TIMEOUT=//p' "$env_file" | tail -1)"; IDLE_TIMEOUT="${IDLE_TIMEOUT:-$CADGER_IDLE_TIMEOUT_DEFAULT}"
    log_step "API port $PROXY_PORT, engine port $LLM_PORT, idle timeout ${IDLE_TIMEOUT}s"
}
