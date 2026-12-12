# =============================================================================
# src/installer/lib/deploy.sh — putting the files where they belong.
#
# Two groups of files, two owners, and the distinction matters:
#   * the build contexts, the container environment file, the Quadlets, the plain
#     user units and the PROVISIONER all belong to the SERVICE ACCOUNT (they are its
#     containers, its units, and the worker that runs as it);
#   * the UNINSTALLER is ROOT-owned, because it is the one thing a human runs to
#     remove this machine's install - a user-writable one would be a way to run
#     arbitrary code as the next person who types it.
#
# Nothing is ever copied into /usr except that one file, and /usr/local on an
# immutable distribution is a symlink into /var, so even it survives OS updates.
# =============================================================================
# shellcheck shell=bash

installer_deploy_env() {
    log_step "Container environment and Quadlets"
    run install -d -m 0700 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$CADGER_ENV_DIR"
    # 0600: this file is the containers' environment. It is DERIVED from the
    # package on every install, so an edit here is overwritten by design — the
    # values a human is allowed to change live in settings.conf, which they can
    # read and edit, and which always wins.
    run install -m 0600 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" \
        "$SELF/config/cadger.env" "$CADGER_ENV_DIR/cadger.env"
    installer_deploy_api_token
    log_ok "$CADGER_ENV_DIR/cadger.env (0600)"
}

# The client token: ONE credential for the whole API, read by the controller from
# CADGER_API_KEY. Generated once and KEPT across re-installs - a rotation would
# silently lock the Hermes plugin out of the machine it was told to drive.
installer_new_token() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    else
        od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
    fi
}

installer_deploy_api_token() {
    local deployed="$CADGER_ENV_DIR/cadger.env" token
    token="$(sed -n 's/^CADGER_API_KEY=//p' "$deployed" 2>/dev/null | tail -1 || true)"
    if [ -z "$token" ]; then
        token="$(installer_new_token)"
        {
            printf '\n# --- Client authentication ---\n'
            printf '# The token every API caller must present: "Authorization: Bearer *** # Generated once, kept across re-installs, 0600. The ONE credential of this API.\n'
            printf 'CADGER_API_KEY=%s\n' "$token"
        } >> "$deployed"
        chown "$CADGER_LLM_USER:$CADGER_LLM_USER" "$deployed" 2>/dev/null || true
        chmod 0600 "$deployed" 2>/dev/null || true
    fi
    CADGER_API_TOKEN="$token"
}

# The substitution table, in ONE place: the Quadlets and the polkit rule are
# rendered from it, and a test renders every template with it to prove that no
# @@PLACEHOLDER@@ is left behind. A template holding an unknown placeholder would
# otherwise fail at boot, as "service failed to start", far from its cause.
# A value going into a sed REPLACEMENT is not a value: '&' there means "the matched
# text", so `/home/a&b` renders as something else entirely, and '|' ends the expression
# and aborts the render. Escaped once, here, rather than at twelve call sites.
installer_subst_escape() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g' ; }

installer_subst() {   # installer_subst < TEMPLATE > RENDERED
    local v_user v_home v_state v_data v_env v_llm_image v_ctrl_image v_group v_ctrl_unit v_llm_unit v_prov_bin v_prov_unit
    v_user=$(installer_subst_escape "$CADGER_LLM_USER")
    v_home=$(installer_subst_escape "$CADGER_LLM_HOME")
    v_state=$(installer_subst_escape "$CADGER_STATE_DIR")
    v_data=$(installer_subst_escape "$CADGER_DATA_DIR")
    v_env=$(installer_subst_escape "$CADGER_ENV_DIR/cadger.env")
    v_llm_image=$(installer_subst_escape "$CADGER_LLM_IMAGE")
    v_ctrl_image=$(installer_subst_escape "$CADGER_CONTROLLER_IMAGE")
    v_group=$(installer_subst_escape "$CADGER_GROUP")
    v_ctrl_unit=$(installer_subst_escape "$CADGER_CONTROLLER_UNIT")
    v_llm_unit=$(installer_subst_escape "$CADGER_LLM_UNIT")
    v_prov_bin=$(installer_subst_escape "$CADGER_PROVISION_BIN")
    v_prov_unit=$(installer_subst_escape "$CADGER_PROVISION_UNIT")
    sed -e "s|@@LLM_USER@@|$v_user|g" \
        -e "s|@@LLM_HOME@@|$v_home|g" \
        -e "s|@@STATE_DIR@@|$v_state|g" \
        -e "s|@@DATA_DIR@@|$v_data|g" \
        -e "s|@@ENV_FILE@@|$v_env|g" \
        -e "s|@@LLM_IMAGE@@|$v_llm_image|g" \
        -e "s|@@CONTROLLER_IMAGE@@|$v_ctrl_image|g" \
        -e "s|@@LLM_PORT@@|$(installer_subst_escape "$LLM_PORT")|g" \
        -e "s|@@GROUP@@|$v_group|g" \
        -e "s|@@CONTROLLER_UNIT@@|$v_ctrl_unit|g" \
        -e "s|@@LLM_UNIT@@|$v_llm_unit|g" \
        -e "s|@@PROVISION_BIN@@|$v_prov_bin|g" \
        -e "s|@@PROVISION_UNIT@@|$v_prov_unit|g"
}

# Render the Quadlet templates. A template that still holds a @@PLACEHOLDER@@ after
# rendering is a hard error: podman would refuse the unit, and the failure would
# appear as "service failed to start" much later.
installer_render_quadlets() {
    run install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$CADGER_UNIT_DIR"
    local tpl name rendered any=0
    for tpl in "$SELF"/systemd/*.container.in; do
        [ -e "$tpl" ] || continue
        name="$(basename "$tpl" .in)"
        rendered="$(mktemp)"
        installer_subst < "$tpl" > "$rendered"
        if grep -q '@@[A-Z_]*@@' "$rendered"; then
            local left; left="$(grep -o '@@[A-Z_]*@@' "$rendered" | sort -u | tr '\n' ' ')"
            rm -f "$rendered"
            cadger_die "$name: unrendered placeholder(s): $left — the installer and the template disagree"
        fi
        run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$rendered" "$CADGER_UNIT_DIR/$name"
        log_ok "unit $name"
        rm -f "$rendered"
        any=1
    done
    [ "$any" = 1 ] || cadger_die "no Quadlet template in $SELF/systemd (the package is incomplete)"
    installer_remove_stale_units
}

# The provisioner: the host side of a request that needs podman. Assembled from the
# same shared shell layer as everything else and installed in the SERVICE ACCOUNT's
# own home - it runs as that account, so it needs no root. The path unit beside it is
# the queue; the oneshot it starts is the worker.
installer_deploy_provision() {
    log_step "Provisioner"
    run install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$CADGER_USER_UNIT_DIR"
    run sh "$SELF/tools/assemble.sh" --manifest "$SELF/src/provision/MANIFEST" --base "$SELF" \
        --out "$CADGER_PROVISION_BIN" --syntax bash --shebang '#!/usr/bin/env bash' \
        --define "@VERSION@=$VERSION"
    run chown "$CADGER_LLM_USER:$CADGER_LLM_USER" "$CADGER_PROVISION_BIN"
    run chmod 0755 "$CADGER_PROVISION_BIN"
    log_ok "$CADGER_PROVISION_BIN"
    local tpl name rendered
    for tpl in "$SELF"/systemd/cadger-provision.*.in; do
        [ -e "$tpl" ] || continue
        name="$(basename "$tpl" .in)"
        rendered="$(mktemp)"
        installer_subst < "$tpl" > "$rendered"
        if grep -q '@@[A-Z_]*@@' "$rendered"; then
            local left; left="$(grep -o '@@[A-Z_]*@@' "$rendered" | sort -u | tr '\n' ' ')"
            rm -f "$rendered"
            cadger_die "$name: unrendered placeholder(s): $left — the installer and the template disagree"
        fi
        run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$rendered" "$CADGER_USER_UNIT_DIR/$name"
        log_ok "unit $name"
        rm -f "$rendered"
    done
}

# Names this project has used since its first release, and rules it installed.
# Re-running the installer must MOVE the machine forward, which includes getting
# rid of what it used to put there: a leftover engine unit is not inert, systemd
# keeps starting it, and two engines compete for the same GPU.
CADGER_LEGACY_UNITS="llm-headless llm-controller"

# A name is "ours" only if this project has actually used it. The alternative -
# assuming every file in that directory is ours - is one careless command away
# from deleting something somebody else put there.
installer_unit_is_ours() {
    case "$1" in
        cadger-*) return 0 ;;
        llm-headless*|llm-controller*) return 0 ;;
        *) return 1 ;;
    esac
}
CADGER_LEGACY_RULES="50-mooch.rules 50-llm-headless.rules 50-llm-controller.rules"

# Two different places, two different levels of nerve:
#   * inside the service account's own unit directory, created by this installer
#     and written by nobody else, anything the current package does not render is
#     a leftover - removed, and said out loud one by one;
#   * on the host, only the names this project has actually used. A directory
#     scan that GUESSES which unit is ours is how you delete somebody's service.
installer_remove_stale_units() {
    log_step "Leftovers (units and rules an earlier version installed)"
    local dir="$CADGER_UNIT_DIR" f base t name want gone=0
    if [ -d "$dir" ]; then
        for f in "$dir"/*.container "$dir"/*.service "$dir"/*.socket; do
            [ -e "$f" ] || continue
            base="$(basename "$f")"
            if ! installer_unit_is_ours "$base"; then
                log_warn "not mine, left alone: $dir/$base (remove it yourself if you disagree)"
                continue
            fi
            want=0
            for t in "$SELF"/systemd/*.container.in; do
                [ -e "$t" ] || continue
                name="$(basename "$t" .in)"
                [ "$base" = "$name" ] && want=1
            done
            [ "$want" = 1 ] && continue
            run rm -f "$f"
            log_ok "removed $base (this version no longer ships it)"
            gone=$((gone + 1))
        done
    fi
    local u r sys="${CADGER_SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}" rel="${CADGER_POLKIT_DIR:-/etc/polkit-1/rules.d}"
    for u in $CADGER_LEGACY_UNITS; do
        for r in "$sys/$u.service" "$sys/$u.container"; do
            [ -e "$r" ] || continue
            # Best-effort on purpose: the file may be the .container variant, which
            # systemd never loaded as a unit, and 'systemctl stop' then fails. Under
            # the installer's 'set -e' that would abort the whole reinstall - on the
            # very machines this cleanup exists for.
            run systemctl stop "$u.service" 2>/dev/null || true
            run rm -f "$r"
            log_ok "removed a unit from an earlier name: $r"
            gone=$((gone + 1))
            run systemctl daemon-reload 2>/dev/null || true
        done
    done
    for r in $CADGER_LEGACY_RULES; do
        [ -e "$rel/$r" ] || continue
        run rm -f "$rel/$r"
        log_ok "removed an earlier privilege rule: $rel/$r"
        gone=$((gone + 1))
    done
    [ "$gone" -gt 0 ] || log_ok "nothing left from an earlier version"
}

# The build contexts: what the container images are built FROM. The supervisor is
# assembled here into a single file, because the image it goes into is an engine
# image that must receive exactly one script and nothing else.
installer_deploy_build_context() {
    log_step "Build contexts (owned by $CADGER_LLM_USER)"
    local ctl="$CADGER_BUILD_DIR/controller" sup="$CADGER_BUILD_DIR/supervisor"
    # The build directory FIRST, as a TARGET of this command rather than as a leading
    # component of a deeper path: 'install -d' applies -o/-g to the directory it is
    # given, NOT to the parents it creates on the way there. Relying on that left a
    # root-owned 'build/' inside the account's own environment, so the account could
    # not clone the engine sources into it - "cannot create work tree ...
    # Permission denied" - while every other step of the install worked fine.
    run install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$CADGER_BUILD_DIR"
    run install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$ctl" "$sup"
    # Repair a machine installed by the broken order above. Harmless when it is
    # already right, and it is what lets a re-run get past a first run's failure.
    run chown -R "$CADGER_LLM_USER:$CADGER_LLM_USER" "$CADGER_BUILD_DIR"
    run sh "$SELF/tools/assemble.sh" --manifest "$SELF/src/supervisor/MANIFEST" --base "$SELF" \
        --out "$CADGER_BUILD_DIR/supervisor/supervise.sh" --syntax sh --shebang '#!/bin/sh'
    run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" \
        "$SELF/src/supervisor/Containerfile" "$sup/Containerfile"
    # The controller is a real Python package (several modules), so its whole
    # directory tree is copied: the image must build from the same source the
    # checkout has, module by module.
    run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" \
        "$SELF/src/controller/Containerfile" "$ctl/Containerfile"
    run install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$ctl/ctrl"
    run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" \
        "$SELF"/src/controller/ctrl/*.py "$ctl/ctrl/"
    # The release the controller IS, so GET /version can name the deployment without the
    # engine - the same `version` file the CLI's build is stamped from, dropped beside the
    # package. The controller reads it at start (ctrl/api.py) and answers "unknown" if it is
    # absent, so nothing hard-codes a number that would drift from the release tag.
    run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" \
        "$SELF/version" "$ctl/ctrl/VERSION"
    log_ok "contexts in $CADGER_BUILD_DIR (supervisor assembled from $(grep -cv '^#\|^$' "$SELF/src/supervisor/MANIFEST") parts)"
}

# The one file that still lands outside the state directory: the way back out.
# cadger has no local CLI any more - everything after the install is done through
# the API by the Hermes plugin - so the uninstaller is the only user-facing tool.
installer_install_tools() {
    log_step "Uninstaller"
    run install -d "$CADGER_LIBEXEC_DIR/cadger"
    run install -m 0755 -o root -g root "$SELF/src/installer/uninstall.sh" "$CADGER_UNINSTALL_PATH"
    log_ok "$CADGER_UNINSTALL_PATH"
}

# The privilege grant. ONE file, written only when the idle power-off is enabled:
# without it the controller cannot power the machine off, and cadger would leave a
# gaming PC running all night for nothing.
installer_install_polkit() {
    if [ "${POWEROFF_BACKEND:-auto}" = none ]; then
        # "no polkit rule installed" has to mean no rule EXISTS. Re-running with =none
        # after a normal install used to leave the privilege grant live in the file while
        # telling the operator it was off.
        if [ -e "$CADGER_POLKIT_FILE" ]; then
            log_step "Idle power-off: disabled on request - removing the privilege grant"
            rm -f "$CADGER_POLKIT_FILE" || log_warn "cannot remove $CADGER_POLKIT_FILE"
        else
            log_step "Idle power-off: disabled on request (no polkit rule installed)"
        fi
        return 0
    fi
    log_step "Privilege grant (polkit)"
    # Test the directory we are about to write into, which honours CADGER_ROOT,
    # not the host's /etc (a rooted/test install was judged by the host's layout).
    if [ ! -d "$(dirname "$CADGER_POLKIT_FILE")" ]; then
        log_warn "polkit is not installed on this system."
        log_warn "Without it, the idle power-off cannot work. Install polkit, or re-run with --poweroff-backend=none."
        return 0
    fi
    # Rendered, not copied: the rule names the service account, and a rule that
    # matches nothing is IGNORED by polkitd in silence. Substituting the name here
    # turns a silent no-op into an impossible state.
    local rendered; rendered="$(mktemp)"
    installer_subst < "$SELF/polkit/50-cadger.rules" > "$rendered"
    if grep -q '@@[A-Z_]*@@' "$rendered"; then
        rm -f "$rendered"
        cadger_die "the polkit rule holds an unrendered placeholder — the installer and the rule disagree"
    fi
    run install -m 0644 -o root -g root "$rendered" "$CADGER_POLKIT_FILE"
    rm -f "$rendered"
    log_ok "$CADGER_POLKIT_FILE"
}
