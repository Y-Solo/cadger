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
    local token active active_id known_one line
    token="$(sed -n 's/^CLIENT_API_KEY=//p' "$SELF/config/cadger.env" | tail -1)"
    [ -n "$token" ] && auth="Authorization: Bearer *** CLIENT_API_KEY value in $CADGER_ENV_DIR/cadger.env>"

    # WHAT THIS PC ACTUALLY HOLDS, rendered into the task. A prompt that says "let me
    # choose among the models" is not checkable; one that names the reference makes the
    # last line of the agent's answer a verification instead of a claim.
    active="$(kv_get "$CADGER_MODELS_CONF" REF 2>/dev/null || true)"
    [ -n "$active" ] || active="$(engine_get "$ENGINE" DEFAULT_MODEL 2>/dev/null || true)"
    [ -n "$active" ] || active="(nothing selected yet)"
    case "$active" in file:*) active_id="${active#file:}" ;; *) active_id="$active" ;; esac
    # The idle timeout the prompt announces must be the machine's ACTUAL one. On a real
    # run the question just set it; a dry run on an installed machine has to read what is
    # deployed, or it would announce the shipped default (300) to an agent whose PC
    # switches off after the value the human chose (60) - the agent would wait too long.
    line="$(kv_get "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT 2>/dev/null || true)"
    [ -n "$line" ] && IDLE_TIMEOUT="$line"
    known_one=""
    if [ -r "$CADGER_KNOWN_LIST" ]; then
        while IFS= read -r line; do
            [ -n "$line" ] || continue
            known_one="${known_one}${known_one:+, }${line}"
        done < "$CADGER_KNOWN_LIST"
    fi
    [ -n "$known_one" ] || known_one="$active"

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
  API entry        : ${api}          <- controller: status, catalogue, model choice
  Auth             : ${auth}
  CATALOGUE        : GET ${api}/models        (the ONLY source of truth for what exists)
  Choose a model   : POST ${api}/models/select  {"family":"qwen36","model":"UD-Q3_K_M"}
  A local file     : POST ${api}/models/select  {"family":"file","model":"<name>.gguf"}
  OpenAI endpoints : ${api}/v1/...           <- engine: chat/completions only

What this PC holds right now:
  active : ${active}
  known  : ${known_one}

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
  * The catalogue above is served by the CONTROLLER, so it only exists while the PC
    is awake. That is why it must be cached (step 3) rather than consulted on demand.
  * A cold start of this PC takes MINUTES: firmware POST, boot, then loading a model of
    several gigabytes. The idle timeout above is not a startup budget - a wake needs its
    own, generous one (step 5).
  * GET ${api}/config reports the effective idle timeout ("idle_timeout"). Read it there
    rather than assuming: the human can change it without root, and a client that keeps
    its own copy will eventually be wrong about when this PC switches itself off.
  * The PC NEVER calls back. There is no handshake and no state exchange.

What I want you to do. You MAY edit your own relay/orchestrator and restart its
service — that is expected, and you do not need to ask me first:
  1. Make your provider's GET /v1/models return this PC's catalogue.
     Your model picker shows EXACTLY the ids that endpoint returns, nothing else:
     if a model is missing from the list I see, the relay is what to fix — not the UI.
  2. Translate the references from ${api}/models into ids a provider can carry:
       "family/model"  -> any stable id you choose; keep it stable across restarts
       "file:<name>"   -> "<name>", the bare file name.
     A reference is NOT a model id: "file:" is cadger's syntax, and handing it to a
     provider unchanged is how a list ends up carrying something nothing can run.
  3. Cache the catalogue. It is only reachable while the PC is AWAKE, and waking it
     costs real electricity: refresh it when the PC happens to be up, and NEVER wake
     the PC just to refresh a list. Wake it to serve a request, not to look.
  4. Point your provider's chat endpoint at ${api}/v1 (OpenAI-compatible); the model id
     is whatever the engine reports on the PC's own GET /v1/models.
  5. Implement on-demand wake: if /health is unreachable, send the WoL packet, then WAIT.
     Allow at least 300 s before giving up (see the cold start above), and keep a failed
     wake RETRYABLE. Never arm a fixed "tried recently" delay BEFORE a wake is confirmed:
     a retry that emits nothing is indistinguishable, from the outside, from a PC that
     refuses to wake - which is the worst possible failure to hand back to a human. Once
     /health answers, poll /v1/models until 200.
  6. If you get "X-LLM-State: busy" (or a 503), stop retrying - but report it as a PAUSE,
     never as a failure: the PC is up and a human has the GPU, which is the whole point
     of this machine. "A human is at the PC" and "the PC did not come up" are different
     diagnoses, and they must never look the same in what you show me; do not count busy
     as an error.
  7. To change what the PC serves: POST /models/select with one of the pairs above.
  8. Do not implement any handshake or periodic state exchange with the PC.

Then PROVE it, and show me the evidence:
  * GET your own provider's /v1/models and paste the list: it must contain the id you
    chose for "${active_id}" — currently the only model on the PC.
  * Tell me which file you changed and which service you restarted.
  * If a step is impossible for your provider, say which one and why, rather than
    "done": a list I cannot check is worse than a limitation I know about.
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
