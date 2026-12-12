# =============================================================================
# src/shell/doctor.sh — the repairs that are safe to automate (framework + checks: checks.sh).
#
# GET /doctor           read-only, run as the person who owns the machine
# (only the read-only pass: what needs root is reported as skipped)
# POST /doctor/fix     repair what CAN be repaired: refresh the GPU's CDI
#                           specification, re-apply Wake-on-LAN, restore file
#                           permissions. Repairs that need root are re-executed
#                           through the privileged helper, so a fix is never a
#                           silent sudo.
#
# The framework and every check live in src/shell/checks.sh, shared with the
# privileged helper: one implementation, two entry points, so 'doctor' can never
# disagree with what the installer did.
# =============================================================================
# shellcheck shell=bash

doctor_usage() {
    cat <<'EOF'
The diagnostic: run by the provisioner for GET /doctor, with repairs for
POST /doctor/fix.

  (no option)  the read-only pass, as a user
  --fix        repair what can be repaired without root: the GPU CDI specification,
               the permissions of the shared state files. Repairs that need root are
               reported as skipped.
EOF
}

# --- repairs -----------------------------------------------------------------
# Each repair is idempotent and reports what it did. They run through the
# privileged helper, which is the only place allowed to change anything.
doctor_fix() {
    local fixed=0
    log_step "Repairs"

    if ! doctor_have_root; then
        # A DRY_RUN must not reach the helper: exec_admin re-execs through sudo, which
        # resets the environment, so DRY_RUN would not survive the crossing and the
        # "repairs" would be performed for real under a flag that promised otherwise.
        # So a dry run says what it WOULD hand over and stops here.
        if [ "${DRY_RUN:-0}" = 1 ]; then
            log_info "[dry-run] would re-run the repairs through the helper (POST /doctor/fix)"
            return 0
        fi
        # The privileged helper is gone from an API-only install; the repairs it carried
        # need root, while the ones that do NOT (the CDI specification, the state files'
        # modes) run right here. A repair skipped in silence is a machine that stays
        # broken, so the skip is said out loud.
        if [ -x "${CADGER_ADMIN_BIN:-}" ]; then
            log_info "the repairs need root — re-running them through the helper"
            exec_admin doctor --fix
        else
            log_warn "no privileged helper on this install: root-needing repairs are skipped (the CDI spec and the file modes are done here)"
        fi
    fi

    # 1. GPU CDI. This is the one piece an OS update silently invalidates: the
    # driver is updated with the system image, and the container device
    # specification is generated FROM the running driver. Regenerating it in the
    # service account's own ~/.config/cdi needs no /etc edit and no global change.
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
        if command -v nvidia-ctk >/dev/null 2>&1; then
            local drv; drv="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ')"
            run install -d -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$CADGER_LLM_HOME/.config/cdi"
            if run_as_llm nvidia-ctk cdi generate --output="$CADGER_LLM_HOME/.config/cdi/nvidia.yaml"; then
                # The RAW value, like the installer writes it (installer/lib/checks.sh):
                # the readers compare it with nvidia-smi, so a kv_set call here stored
                # '550.54.14=0644' and made every later check disagree with itself.
                # Under DRY_RUN, run_as_llm above prints its intent and returns 0, so this
                # branch used to log a regeneration nobody performed - and this write, the
                # one line here not wrapped in `run`, really did change the host.
                if [ "${DRY_RUN:-0}" = 1 ]; then
                    log_info "[dry-run] would record the driver in $CADGER_STATE_DIR/gpu.driver"
                else
                    printf '%s\n' "$drv" | write_atomic "$CADGER_STATE_DIR/gpu.driver" 0664
                    chgrp "$CADGER_GROUP" "$CADGER_STATE_DIR/gpu.driver" 2>/dev/null || true
                    log_ok "CDI specification regenerated for driver ${drv:-unknown} (in the service account's home)"
                fi
                fixed=1
            else
                log_warn "nvidia-ctk cdi generate failed — the GPU spec is unchanged"
            fi
        else
            log_warn "nvidia-ctk is not installed (NVIDIA Container Toolkit) — cannot refresh the GPU spec"
        fi
    fi

    # 2. Permissions of the shared state files: they are the contract that lets
    # the human edit them without root, and a single chmod elsewhere breaks it.
    local f
    for f in "$CADGER_MODELS_CONF" "$CADGER_SETTINGS_CONF" "$CADGER_KNOWN_LIST" "$CADGER_ENGINE_ENV"; do
        [ -e "$f" ] || continue
        if ! file_is_group_writable "$f"; then
            if [ "${DRY_RUN:-0}" = 1 ]; then
                log_info "[dry-run] would restore permissions on $(basename "$f")"
            elif run chgrp "$CADGER_GROUP" "$f" && run chmod 0664 "$f"; then
                log_ok "permissions restored on $(basename "$f")"
            else
                # Without this the failure is silent AND the summary at the end reads
                # "nothing needed a repair": a file that needed one, whose repair did not
                # work, reported as a file that needed nothing.
                log_warn "could not restore permissions on $f — re-run: sudo ./install.sh"
            fi
            fixed=1
        fi
    done
    # The state directory's setgid mode is the contract that keeps the group on the
    # files the human writes without root. This chmod ran on EVERY --fix and never set
    # fixed=1, so a run whose only repair was restoring it still ended by telling the
    # user nothing needed a repair. Gate it on the mode really being wrong, and count
    # it as a repair when it is.
    if [ -e "$CADGER_STATE_DIR" ] && [ "$(stat -c '%a' "$CADGER_STATE_DIR" 2>/dev/null)" != 2770 ]; then
        if [ "${DRY_RUN:-0}" = 1 ]; then
            log_info "[dry-run] would restore mode 2770 on $CADGER_STATE_DIR"
        elif run chmod 2770 "$CADGER_STATE_DIR"; then
            log_ok "mode 2770 restored on $CADGER_STATE_DIR"
        else
            log_warn "could not restore mode 2770 on $CADGER_STATE_DIR — re-run: sudo ./install.sh"
        fi
        fixed=1
    fi

    # 3. Wake-on-LAN, applied now as well as persistently.
    if command -v nmcli >/dev/null 2>&1; then
        local conn; conn="$(nm_active_connection)"
        if [ -n "$conn" ]; then
            if [ "${DRY_RUN:-0}" = 1 ]; then
                log_info "[dry-run] would enable Wake-on-LAN on the profile '$conn'"
            elif run nmcli connection modify "$conn" 802-3-ethernet.wake-on-lan magic; then
                log_ok "Wake-on-LAN enabled on the NetworkManager profile '$conn'"
                fixed=1
            fi
        fi
    fi

    if [ "$fixed" = 1 ]; then
        log_step "Restarting the services so the repairs take effect"
        run systemctl --user -M "$CADGER_LLM_USER@.host" restart "$CADGER_CONTROLLER_UNIT" "$CADGER_LLM_UNIT" || \
            log_warn "restart failed — check: GET /doctor"
    else
        log_info "nothing needed a repair"
    fi
}

cmd_doctor() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --root)   DOCTOR_WANT_ROOT=1; shift ;;
            --fix)    DOCTOR_WANT_FIX=1; shift ;;
            -h|--help) doctor_usage; return 0 ;;
            *) cadger_die "unknown option: $1" ;;
        esac
    done
    if [ "${DOCTOR_WANT_FIX:-0}" = 1 ]; then
        DRY_RUN="${DRY_RUN:-0}" doctor_fix
        # When it was not root, doctor_fix re-execs through the helper (so this point is
        # only reached as root). Run the SAME read-only pass the helper runs, so '--fix'
        # reports the state AFTER the repair on both paths, as TROUBLESHOOTING says.
        trap - ERR
        doctor_run_all
        local rcfix=0
        doctor_summary || rcfix=$?
        return "$rcfix"
    fi
    if [ "${DOCTOR_WANT_ROOT:-0}" = 1 ] && ! doctor_have_root; then
        exec_admin doctor
    fi
    # The doctor PROBES things, so its probes fail by design - a missing file, an
    # unreachable API, a disabled setting. With the ERR trap armed (set -E), every one of
    # those fired "cadger stopped at line N / nothing is half-done: re-running is safe",
    # i.e. the installer's crash message printed over a diagnostic that had simply looked
    # at a machine and reported what it saw. Its exit status is DATA here, so the trap goes
    # quiet for the duration: the summary below is the answer.
    trap - ERR
    printf 'GET /doctor — %s%s\n' "$(uname -sr)" "$([ "$(id -u)" = 0 ] && echo ' (root)' || echo ' (as a user)')"
    doctor_run_all
    # A non-zero summary IS the answer here (problems were found), not a crash: handed
    # back through the shell's ERR trap it printed "cadger stopped at line N / Nothing is
    # half-done: re-running is safe" - the installer's reassurance, printed by a
    # diagnostic that had simply done its job. The `|| rc=$?` is what keeps the trap out.
    local rc=0
    doctor_summary || rc=$?
    return "$rc"
}
