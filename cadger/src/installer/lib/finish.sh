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
    local api="http://${PC_IP}:${PROXY_PORT}"
    local auth="(none — access is limited by the IP allowlist)"
    local token
    token="$(sed -n 's/^CLIENT_API_KEY=//p' "$SELF/config/cadger.env" | tail -1)"
    [ -n "$token" ] && auth="Authorization: Bearer <the CLIENT_API_KEY value in $CADGER_ENV_DIR/cadger.env>"

    cat <<EOF

================================================================================
  DONE. ONE LAST STEP: POINT YOUR AGENT AT THIS MACHINE
================================================================================
Copy EVERYTHING between the dashed lines into the Hermes Agent you self-host on
your always-on machine (the one that should use this PC's LLM). It contains
everything that agent needs to configure itself — no handshake, no further
questions. It also works for any OpenAI-compatible client; adapt freely.

--------------------------------------------------------------------------------
SETUP TASK — connect me to the on-demand local LLM on the LAN.

Target machine ("the PC"):
  LAN IP           : ${PC_IP}
  MAC address      : ${PC_MAC}    (for Wake-on-LAN)
  API entry        : ${api}
  Auth             : ${auth}
  Model list       : GET ${api}/models          (active + known + state)
  Choose a model   : POST ${api}/models/select  {"family":"qwen36","model":"UD-Q3_K_M"}
  OpenAI endpoints : ${api}/v1/...

How it behaves (please respect this design):
  * The PC is normally OFF to save power. Wake it by sending a Wake-on-LAN magic
    packet to UDP broadcast 255.255.255.255:9 using the MAC above, then wait.
  * GET /health returns 200 "ok" as soon as the controller is up.
  * GET /v1/models returns 200 when the LLM is ready; 503 while it is still
    loading (keep retrying until your timeout).
  * Response header "X-LLM-State":
      - "free" : no human on the PC — the LLM is loading or serving.
      - "busy" : a human is logged in right now (the LLM is paused to give them
                 the GPU). STOP retrying for now; it resumes by itself once
                 nobody is at the keyboard, so a later attempt may succeed.
  * Every request under /v1/* rearms a ${IDLE_TIMEOUT} s idle timer.
    GET /health does NOT rearm it — use it for liveness only, never in a loop.
  * If nobody is logged in and no request arrives for ${IDLE_TIMEOUT} s, the PC
    powers itself off. That is intended: do not poll to keep it awake.
  * The PC NEVER calls back. There is no handshake and no state exchange.

What I want you to do:
  1. Configure your local LLM provider so the local model points at
     ${api}/v1 (OpenAI-compatible), model id as reported by GET /v1/models.
  2. Implement on-demand wake: if /health is unreachable, send the WoL packet,
     wait for /health, then poll /v1/models until 200 (or your timeout => give up).
  3. If you get "X-LLM-State: busy" (or a 503), stop and report that the PC is in
     human use; do NOT retry in a loop.
  4. Fetch GET /models and let me choose among the models it returns; apply my
     choice with POST /models/select {"family":...,"model":...}.
  5. Do not implement any handshake or periodic state exchange with the PC.
--------------------------------------------------------------------------------

EOF
}

installer_print_closing() {
    # What the model situation is, in one line the human can act on: downloaded and
    # selected, or still to be chosen.
    local model_line
    if [ "${MODEL_CHOICE:-no}" = yes ]; then
        model_line="$(installer_suggestion SUGGEST_FILE)  (downloaded, and selected for the engine)"
    elif [ -n "$(installer_suggestion SUGGEST_FILE)" ]; then
        model_line="none yet — 'cadger pull <model>', or the command printed above"
    else
        model_line="none yet — 'cadger pull <model>'"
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
  You were added to the '$CADGER_GROUP' group, and to 'systemd-journal' for the logs.
  Both must be active in your shell AND in your systemd session before
  'cadger try' can use the GPU — a plain 'newgrp' is not enough for a service,
  so a full re-login (or a reboot) is the reliable way.

  Wake-on-LAN : ${PC_MAC} on ${PC_IFACE} (the way to wake this machine)
  Logs        : cadger logs
  Environment : $CADGER_ENV_DIR/cadger.env (container settings, 0600)
  State       : $CADGER_STATE_DIR (one directory; 'cadger uninstall' removes it)
  Model       : ${model_line}
  Uninstall   : cadger uninstall   (or: sudo $CADGER_UNINSTALL_PATH)

EOF
}
