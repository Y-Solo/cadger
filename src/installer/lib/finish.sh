# =============================================================================
# src/installer/lib/finish.sh — start the services, prove they answer, and hand
# the human the one thing they still have to do.
#
# cadger never talks to a remote agent by itself: it has no callback, no
# handshake and no state exchange. What it does instead is print a complete setup
# prompt for whatever agent the user runs elsewhere on the LAN, containing
# everything that agent needs — address, MAC, endpoints, and the rules that keep
# the machine off when it should be off.
# =============================================================================
# shellcheck shell=bash

installer_start_services() {
    log_step "Starting the services"
    run_as_llm systemctl --user daemon-reload
    run_as_llm systemctl --user reset-failed "$CADGER_CONTROLLER_UNIT" 2>/dev/null || true
    # RESTART, not start: it is also what picks up a rebuilt image.
    run_as_llm systemctl --user restart "$CADGER_CONTROLLER_UNIT" "$CADGER_LLM_UNIT" || true
    [ "${DRY_RUN:-0}" = 0 ] || return 0
    sleep 4
    if run_as_llm systemctl --user is-active "$CADGER_CONTROLLER_UNIT" >/dev/null 2>&1; then
        log_ok "$CADGER_CONTROLLER_UNIT: active"
    else
        log_warn "$CADGER_CONTROLLER_UNIT is NOT active — inspect: journalctl _SYSTEMD_USER_UNIT=$CADGER_CONTROLLER_UNIT"
    fi
    if curl -fsS -m 3 "http://127.0.0.1:$PROXY_PORT/health" >/dev/null 2>&1; then
        log_ok "http://127.0.0.1:$PROXY_PORT/health: ok"
    else
        log_warn "the API does not answer yet on port $PROXY_PORT (the engine loads on the first request)"
    fi
    # A machine that has just been set up is exactly when a diagnostic is worth
    # reading, so it is run once here rather than left for the user to discover.
    log_step "First diagnostic"
    DRY_RUN=0 doctor_run_all
    doctor_summary || log_warn "the diagnostic above reported problems (details: cadger doctor)"
}
installer_print_prompt() {
    # One implementation, in the shared layer: the installer prints it now, `cadger prompt`
    # prints it later. Two copies of a 120-line contract would drift apart.
    print_agent_prompt
}

installer_print_closing() {
    # What the model situation is, in one line the human can act on: downloaded and
    # selected, or still to be chosen.
    local model_line file ref
    file="$(installer_suggestion SUGGEST_FILE)"
    ref="$(kv_get "$CADGER_MODELS_CONF" REF)"
    if [ "${MODEL_CHOICE:-no}" = yes ]; then
        # The download is selected only when the machine had no model of its own to
        # keep (installer_set_model_ref preserves an existing choice on the same engine).
        if [ "$ref" = "file:$file" ]; then
            model_line="$file  (downloaded, and selected for the engine)"
        else
            model_line="$file  (downloaded; the machine still serves ${ref:-its own default})"
        fi
    elif [ -n "$file" ]; then
        model_line="none yet — 'cadger pull <model>', or the command printed above"
    else
        model_line="none yet — 'cadger pull <model>'"
    fi
    # What the closing paragraph may CLAIM. The installer adds the human to 'cadger' and to
    # 'systemd-journal' - but only the memberships it actually added, and only when there was
    # a human to add (SUDO_USER). The sentence below used to be printed unconditionally, so a
    # root install with no caller, or a user who was already in both, was told about a change
    # that never happened.
    local _added=""
    if [ "${CALLER:-root}" != root ]; then
        if [ "${ADDED_MEMBERSHIP:-0}" = 1 ]; then _added="$CADGER_GROUP"; fi
        if [ "${ADDED_JOURNAL:-0}" = 1 ]; then _added="${_added:+$_added, }systemd-journal"; fi
    fi
    if [ -n "$_added" ]; then
        GROUPS_PARAGRAPH="  You were added to: $_added.
  The shell membership is what lets cadger manage models with no root; a
  'newgrp' is enough for a shell, but a service needs a FULL re-login (or a
  reboot) to pick it up — so re-login once and the machine is settled."
    else
        GROUPS_PARAGRAPH="  Nothing was added to your groups: yours already are what cadger needs."
    fi
    cat <<EOF

${C_OK}  +-------------------------------------------------------------+${C_OFF}
${C_OK}  |   All set. Your on-demand AI server is ready.                |${C_OFF}
${C_OK}  +-------------------------------------------------------------+${C_OFF}

  ${C_STEP}Try it:${C_OFF}
    cadger engines                which engines are installed
    cadger pull <model>           pick a model — no root, downloads on first start
    cadger try [<model>]          run it in YOUR session, on the GPU
    cadger try --engine <name>    compare another engine (--env for any setting)
    cadger status                 what the controller reports (JSON)
    cadger ls                     what is stored on disk, and what it weighs
    cadger rm <name>              delete a stored model (no root)
    cadger doctor                 check the whole installation (--root for more)
    cadger logs                   follow the engine + controller log
    cadger restart                restart the engine and the controller
    cadger uninstall              remove cadger from this PC

  ${C_STEP}One-time finish:${C_OFF} log out and back in (or reboot).
$GROUPS_PARAGRAPH

  Wake-on-LAN : ${PC_MAC} on ${PC_IFACE} (the way to wake this machine)
  Logs        : cadger logs
  Environment : $CADGER_ENV_DIR/cadger.env (container settings, 0600)
  State       : $CADGER_STATE_DIR (one directory; 'cadger uninstall' removes it)
  Model       : ${model_line}
  Uninstall   : cadger uninstall   (or: sudo $CADGER_UNINSTALL_PATH)

EOF
}
