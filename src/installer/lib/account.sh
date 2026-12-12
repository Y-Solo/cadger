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
        # Record that WE created it, so the uninstaller can tell the difference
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
    if getent group "$CADGER_GROUP" >/dev/null 2>&1; then
        log_ok "group '$CADGER_GROUP' already present (uninstall will leave it alone)"
    else
        run groupadd --system "$CADGER_GROUP"
        CREATED_GROUP=1
        log_ok "group '$CADGER_GROUP' created"
    fi
    if [ -z "${CALLER:-}" ] || [ "$CALLER" = root ]; then
        log_warn "no SUDO_USER: skipping the per-user steps (group membership)"
        return 0
    fi
    # Membership of 'cadger' is what lets the human manage models and settings;
    # 'systemd-journal' is what lets journalctl read the service account's
    # journal without sudo. Both are additive and reversible - but only the
    # memberships cadger actually ADDED are recorded, so uninstall never revokes
    # one the user already had.
    # Recorded the same way the journal membership is, and for the same reason: uninstall
    # revokes what cadger granted, not what the human already had. It used to add the
    # membership without looking and remove it without looking either.
    if id -nG "$CALLER" 2>/dev/null | tr ' ' '\n' | grep -qx "$CADGER_GROUP"; then
        log_ok "$CALLER is already in '$CADGER_GROUP' (uninstall will leave it alone)"
    else
        run usermod -aG "$CADGER_GROUP" "$CALLER"
        ADDED_MEMBERSHIP=1
    fi
    if ! id -nG "$CALLER" 2>/dev/null | tr ' ' '\n' | grep -qx systemd-journal; then
        if run usermod -aG systemd-journal "$CALLER"; then
            ADDED_JOURNAL=1
        else
            log_warn "could not add $CALLER to 'systemd-journal': journalctl will need sudo"
        fi
    fi
    # Only the memberships ADDED this run are announced. The sentence used to name both
    # groups unconditionally, so a caller already in 'cadger' - or one whose journal add
    # was only warned about - was told about a change that never happened. Built from the
    # same markers uninstall reads, so the claim and the record cannot drift.
    local _added=""
    if [ "${ADDED_MEMBERSHIP:-0}" = 1 ]; then _added="$CADGER_GROUP"; fi
    if [ "${ADDED_JOURNAL:-0}" = 1 ]; then _added="${_added:+$_added, }systemd-journal"; fi
    if [ -n "$_added" ]; then
        log_ok "$CALLER added to: $_added (a re-login is needed)"
    else
        log_ok "$CALLER was already in the groups cadger needs (nothing added)"
    fi
}

# What this install CREATED (as opposed to adopted): the group, a systemd-journal
# membership cadger granted, and WHO it granted them to. The uninstaller reads this file
# before it removes the state directory, and revokes only what is listed here.
#
# The caller is recorded because the uninstaller cannot always see it: `sudo cadger
# uninstall` re-execs through sudo, which resets SUDO_USER to root, and the per-user step
# then had no idea whose memberships to revoke - it skipped them and left the human in
# 'systemd-journal'. The name is kept across re-installs, so a later run without a caller
# does not erase the earlier record.
installer_record_created() {
    # ACCUMULATE, never reset. On a re-install the group and the journal membership
    # already exist, so this run creates neither and the bare markers would not be
    # re-emitted - and truncating here threw the earlier install's record away. An
    # uninstall then read an empty file and left a cadger-made group behind for ever,
    # which is the one thing the reversibility contract promises not to do.
    local _created _kept_group _kept_journal _kept_membership _kept_caller _record_caller
    _created="$CADGER_STATE_DIR/created"
    _kept_group=0; _kept_journal=0; _kept_membership=0; _kept_caller=""
    if grep -qx 'group' "$_created" 2>/dev/null; then _kept_group=1; fi
    if grep -qx 'journal' "$_created" 2>/dev/null; then _kept_journal=1; fi
    if grep -qx 'membership' "$_created" 2>/dev/null; then _kept_membership=1; fi
    # Read a previous record if there is one. GUARDED, not just `2>/dev/null`: the
    # installer runs under `set -o pipefail`, so a sed that fails on the MISSING file (a
    # first install has no 'created' yet) made this assignment non-zero and `set -e`
    # aborted the whole install right here - after the account was created and before
    # anything was installed. A test runs this under the installer's own strict mode.
    _kept_caller=""
    if [ -r "$_created" ]; then
        _kept_caller="$(sed -n 's/^caller=//p' "$_created" | tail -1)"
    fi
    : > "$_created"
    if [ "${CREATED_GROUP:-0}" = 1 ] || [ "$_kept_group" = 1 ]; then printf 'group\n' >> "$_created"; fi
    if [ "${ADDED_JOURNAL:-0}" = 1 ] || [ "$_kept_journal" = 1 ]; then printf 'journal\n' >> "$_created"; fi
    if [ "${ADDED_MEMBERSHIP:-0}" = 1 ] || [ "${_kept_membership:-0}" = 1 ]; then printf 'membership\n' >> "$_created"; fi
    _record_caller="${CALLER:-}"
    [ -n "$_record_caller" ] && [ "$_record_caller" != root ] || _record_caller="$_kept_caller"
    [ -n "$_record_caller" ] && printf 'caller=%s\n' "$_record_caller" >> "$_created"
    chown "$CADGER_LLM_USER:$CADGER_GROUP" "$_created" 2>/dev/null || true
    chmod 0664 "$_created" 2>/dev/null || true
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
    # creating it unconditionally keeps POST /models/select working before the first
    # engine start — and it costs one empty directory.
    run install -d -m 2775 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$CADGER_GGUF_DIR"
    [ -e "$CADGER_KNOWN_LIST" ] || \
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" /dev/null "$CADGER_KNOWN_LIST"
    [ -e "$CADGER_ENGINE_ENV" ] || \
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$SELF/config/engine.env" "$CADGER_ENGINE_ENV"
    if [ ! -e "$CADGER_MODELS_CONF" ]; then
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" \
            "$SELF/config/models.conf" "$CADGER_MODELS_CONF"
    fi
    # The engine's own DEFAULT_MODEL is deliberately NOT written here. It used to be, and
    # the ORDER was the whole problem: written before the download this install is about to
    # perform, it was already the machine's selection by the time an offer finished arriving
    # - and installer_set_model_ref never overrides a selection - so the machine served a
    # model it might not even hold (the engine's default) while the 32 GB the human had just
    # ticked sat in the store, unused and unserved. The selection is decided after the
    # downloads now: installer_model_default (model.sh, called from main.sh once
    # installer_fetch_model is done) writes it only when nothing was downloaded, and keeps
    # the engine-switch behaviour this block existed for (a reference made for ANOTHER
    # engine is stale and still gets replaced).
    if [ ! -e "$CADGER_SETTINGS_CONF" ]; then
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" \
            "$SELF/config/settings.conf" "$CADGER_SETTINGS_CONF"
    fi
    # The descriptors are the interface to every engine: refreshed on every
    # install (a fixed bug in a descriptor must reach the machine), while the
    # '.built' files next to them record what each built engine came from.
    run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" \
        "$SELF"/engines/*.conf "$CADGER_ENGINES_DIR/"
    # 'install -d' applies -o/-g to the directory it is GIVEN, not to the parents
    # it creates on the way: a deeper leaf left '~/.config' root-owned inside the
    # account's own home, so a later 'mkdir -p ~/.config/<x>' as that user failed.
    # Create the intermediate directories explicitly, owned by the account.
    run install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" \
        "$CADGER_LLM_HOME/.config" "$CADGER_LLM_HOME/.config/containers"
    # Record what this install CREATED (as opposed to adopted): the group, and a
    # systemd-journal membership cadger added. Uninstall reads this file before it
    # removes the state directory, and deletes only what is listed here.
    if [ "${DRY_RUN:-0}" = 0 ]; then
        installer_record_created
        # kv_set wrote models.conf as root; restore the owner 'install -o llm' gives.
        chown "$CADGER_LLM_USER:$CADGER_GROUP" "$CADGER_MODELS_CONF" 2>/dev/null || true
    fi
    # What this machine IS, for the API: the controller shares the kernel and can read the
    # CPU, the RAM and the disk by itself, but NOT the graphics card - the device is
    # mounted only into the engine's container. So the card is recorded here, where the
    # tools that know about it exist.
    installer_record_host
    log_ok "models, settings, engine descriptors and the store are in place"
}

# Was this reference CHOSEN by somebody, or merely written into the file?
#
# known.list is the record of what this PC has been asked to serve: every selection made
# through POST /models/select appends to it (Models.select does), and
# nothing else writes there. A reference that is NOT in it was therefore written by an
# installer - the engine's own DEFAULT_MODEL, or the pre-write a fixed bug did before the
# model question had even been asked. Treating that as "the human's choice" is how a
# machine came to keep serving a model it did not hold while the 32 GB the human had just
# ticked sat in the store: the installer printed "keeping qwen36/UD-Q3_K_M" over a folder
# that held nothing but a Qwen4, and named it in the closing summary as the model served.
_ref_was_chosen() {  # _ref_was_chosen REF
    [ -r "$CADGER_KNOWN_LIST" ] || return 1
    grep -Fxq "$1" "$CADGER_KNOWN_LIST" 2>/dev/null
}

# Set REF/FAMILY/MODEL in models.conf, keeping the tuning (CONTEXT/KV/VISION).
#
# NEVER over an existing selection. A re-install must not change what the machine
# serves: a human chose that, with POST /models/select or the API, and no install has the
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
#
# The second argument is the other exception, and it is the narrow one: a model THIS
# INSTALL just downloaded because the human ticked it is a choice made now, so it wins
# over a stored reference that nobody ever chose (see _ref_was_chosen). A reference
# somebody DID choose is still never switched - that is what makes a re-install safe.
installer_set_model_ref() {  # installer_set_model_ref REF [downloaded]
    local ref="$1" why="${2:-}" family model current current_engine
    current="$(kv_get "$CADGER_MODELS_CONF" REF 2>/dev/null || true)"
    current_engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE 2>/dev/null || true)"
    if [ -n "$current" ] && [ "$current_engine" = "${ENGINE:-}" ]; then
        if [ "$why" = downloaded ] && ! _ref_was_chosen "$current"; then
            log_info "replacing $current: nobody ever chose it, and this install downloaded $ref"
        else
            log_info "keeping the model this machine serves: $current  (a re-install does not switch it)"
            return 0
        fi
    fi
    if [ -n "$current" ]; then
        if [ -n "$current_engine" ]; then
            log_info "engine changed ($current_engine -> ${ENGINE:-}): replacing the stale reference $current"
        else
            log_info "replacing the shipped default with the engine's own: $current -> $ref"
        fi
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
    # kv_set writes through mktemp AS ROOT, so the file ends up root:cadger while
    # every file created with 'install -o llm' is llm:cadger. Same content, but
    # make the ownership uniform so a human reading the store sees one owner.
    chown "$CADGER_LLM_USER:$CADGER_GROUP" "$CADGER_MODELS_CONF" 2>/dev/null || true
}

# The runtime settings the human can change without root. settings.conf is their
# ONLY source: the CLI and the controller read it, and nothing here is a copy of
# the container environment (the API port is not in cadger.env at all).
installer_write_settings() {
    [ "${DRY_RUN:-0}" = 0 ] || return 0
    # No engine line on a bare install: there is nothing to run yet, and the API reads
    # an absent ENGINE as exactly that - "no engine deployed".
    if [ -n "$ENGINE" ]; then
        kv_set "$CADGER_SETTINGS_CONF" ENGINE "$ENGINE" 0664
    fi
    kv_set "$CADGER_SETTINGS_CONF" PROXY_PORT "$PROXY_PORT" 0664
    [ -n "${IDLE_TIMEOUT_ARG:-}" ] && kv_set "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT "$IDLE_TIMEOUT_ARG" 0664
    chgrp "$CADGER_GROUP" "$CADGER_SETTINGS_CONF" 2>/dev/null || true
    chmod 0664 "$CADGER_SETTINGS_CONF" 2>/dev/null || true
    # kv_set runs as root; restore the owner 'install -o llm' would have given it.
    chown "$CADGER_LLM_USER:$CADGER_GROUP" "$CADGER_SETTINGS_CONF" 2>/dev/null || true
    log_ok "settings: engine=$ENGINE port=$PROXY_PORT idle=${IDLE_TIMEOUT_ARG:-$IDLE_TIMEOUT}s"
}

# Only the engine port lives in config/cadger.env. PROXY_PORT and IDLE_TIMEOUT do
# NOT: they are runtime settings, and they live in exactly one place —
# settings.conf (installed from config/settings.conf). Reading them out of
# cadger.env, as this used to, always fell back to the default, because the keys
# are simply not in that file.
installer_read_env_config() {
    local env_file="$SELF/config/cadger.env"
    [ -r "$env_file" ] || cadger_die "the package is incomplete: $env_file is missing"
    # The DEPLOYED settings.conf wins: PROXY_PORT is a setting a human may have
    # changed without root, and a re-install must not silently put the shipped
    # default back - the CLI would then look for a port nothing listens on.
    local deployed_port
    deployed_port="$(kv_get "$CADGER_SETTINGS_CONF" PROXY_PORT 2>/dev/null || true)"
    PROXY_PORT="${deployed_port:-$CADGER_PROXY_PORT_DEFAULT}"
    IDLE_TIMEOUT="$CADGER_IDLE_TIMEOUT_DEFAULT"
    LLM_PORT="$(sed -n 's/^LLM_PORT=//p' "$env_file" | tail -1)"; LLM_PORT="${LLM_PORT:-$CADGER_LLM_PORT_DEFAULT}"
    log_step "API port $PROXY_PORT (settings.conf), engine port $LLM_PORT, idle timeout ${IDLE_TIMEOUT}s"
}

# installer_record_host — write what this machine IS, for the API to hand back.
#
# The controller runs in a container with this machine's kernel: it reads the CPU, the
# RAM, the load and the disk from /proc and its own mounts. The GRAPHICS CARD is the
# exception — the device is mounted only into the engine's container — so it is recorded
# here, at install time, where nvidia-smi and rocminfo exist. GET /host then answers
# "what am I tuning", which is the first question a caller has and the one it cannot
# answer from the API alone.
#
# A machine with no card this installer can NAME is not an error: nothing is written, and
# the API reports an empty gpu block rather than a 500.
installer_record_host() {
    local name="" vram="" driver="" rec
    driver="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ' || true)"
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
        name="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 | tr -d '\r' || true)"
        vram="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' \r' || true)"
    elif command -v rocminfo >/dev/null 2>&1; then
        name="$(rocminfo 2>/dev/null | sed -n 's/^ *Marketing Name: *//p' | head -1 || true)"
    elif [ -d /dev/dri ]; then
        name="Intel GPU"
    fi
    [ -n "$name" ] || return 0
    [ "${DRY_RUN:-0}" = 0 ] || { log_step "host record (dry run): $name"; return 0; }
    rec="$(mktemp)"
    printf 'GPU_NAME=%s\nGPU_VRAM_MIB=%s\nGPU_DRIVER=%s\nRECORDED=%s\n' \
        "$name" "$vram" "$driver" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$rec"
    run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$rec" "$CADGER_STATE_DIR/host"
    rm -f "$rec"
    log_ok "host record: $name${vram:+ (${vram} MiB)}${driver:+, driver $driver}"
}
