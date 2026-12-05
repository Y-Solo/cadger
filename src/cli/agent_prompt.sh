# =============================================================================
# src/shell/agent_prompt.sh - the one thing cadger asks a human to do.
#
# cadger never talks to a remote agent by itself: no callback, no handshake, no state
# exchange. What it does instead is print a complete setup prompt for whatever agent the
# user runs elsewhere on the LAN - address, MAC, endpoints, and the rules that keep this
# machine off when it should be off.
#
# It lives here, shared, because the installer prints it once at the end and the human
# needs it again later: after a re-install on the OTHER machine, after changing the idle
# timeout, or after losing the scrollback. `cadger prompt` prints it on demand.
# =============================================================================
# shellcheck shell=bash

# The interface carrying the default route: the same path the agent will take to reach
# this machine. The installer passes PC_IFACE; the CLI has to work it out, because
# `cadger prompt` runs long after the installer is gone.
prompt_iface() {
    local i
    i="$(ip -o route get 1.1.1.1 2>/dev/null | sed -n 's/.*dev \([^ ]*\).*/\1/p' | head -1)"
    [ -n "$i" ] || i="$(ip -o -4 route show default 2>/dev/null | sed -n 's/.*dev \([^ ]*\).*/\1/p' | head -1)"
    printf '%s' "$i"
}

print_agent_prompt() {
    # Everything the prompt announces is derived here, and anything the caller already set
    # wins (the installer knows these from its own detection). Nothing is assumed to be
    # exported: this function is called from two programs that share no environment.
    local iface env_file
    iface="${PC_IFACE:-$(prompt_iface)}"
    # Every probe here is tolerant on purpose. The CLI runs with `set -e` and pipefail, and a
    # probe that fails because a file is root-owned or an interface is down would abort the
    # whole prompt - a reporting command must not die of the thing it is reporting about.
    [ -n "${PC_IP:-}" ] || PC_IP="$(ip -4 -o addr show dev "$iface" 2>/dev/null \
                                     | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -1 || true)"
    [ -n "${PC_MAC:-}" ] || PC_MAC="$(cat "/sys/class/net/${iface}/address" 2>/dev/null || true)"
    [ -n "${PROXY_PORT:-}" ] || PROXY_PORT="$(kv_get "$CADGER_SETTINGS_CONF" PROXY_PORT 2>/dev/null || true)"
    [ -n "${PROXY_PORT:-}" ] || PROXY_PORT=8081
    [ -n "${ENGINE:-}" ] || ENGINE="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE 2>/dev/null || true)"
    [ -n "${ENGINE:-}" ] || ENGINE=llamacpp
    local api="http://${PC_IP}:${PROXY_PORT}"
    local auth="(none — access is limited by the IP allowlist)"
    local token active active_id known_one line
    # The token lives in a 0600 root-owned file: as a user this read fails, and assuming
    # "no token" from a failed read would print a comfortable lie. Say instead that a
    # token MAY be set and where it lives.
    env_file="${CADGER_ENV_DIR:-${SELF:-.}}/cadger.env"
    token="$(sed -n 's/^CLIENT_API_KEY=//p' "$env_file" 2>/dev/null | tail -1 || true)"
    # Four states, because "no token" is a CLAIM and printing it from a failed read is a
    # comfortable lie: the file is 0600 root-owned, and a user cannot even see it. The
    # secret itself is never printed - only where to find it.
    if [ -n "$token" ]; then
        auth="Authorization: Bearer *** (the CLIENT_API_KEY value in $env_file)"
    elif [ -f "$env_file" ]; then
        auth="(none — no CLIENT_API_KEY in $env_file; access is limited by the IP allowlist)"
    elif [ -r "$(dirname "$env_file")" ]; then
        auth="(none — no $env_file; access is limited by the IP allowlist)"
    else
        auth="(a token MAY be set: $env_file is not readable as this user - it is root-owned)"
    fi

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
    # The value the PC REALLY uses, in this order: what the caller set (the installer just
    # asked the question), then the running controller - which is the truth, and the same
    # place this prompt tells the agent to look - then the deployed settings.
    # Priority: the answer the human just gave (IDLE_TIMEOUT_ARG, set by the question or by
    # --idle-timeout) wins - the installer is about to make it true. Otherwise the DEPLOYED
    # settings win, because they are what this machine currently does: announcing the shipped
    # default on an installed machine would tell the agent to wait 300 s on a PC that sleeps
    # after 42. Not the running controller's answer either - a prompt must not change what it
    # says depending on whether something happens to be listening on a port; the prompt
    # already tells the agent to read /config for the live value.
    #
    # Deliberately not the running controller's answer: a prompt printed at the end of an
    # install, or on a machine whose service is stopped, must not change what it says
    # depending on whether something answers on a port. The prompt already tells the agent
    # to read /config for the live value; this line is the deployed one.
    if [ -n "${IDLE_TIMEOUT_ARG:-}" ]; then
        IDLE_TIMEOUT="$IDLE_TIMEOUT_ARG"
    else
        line="$(kv_get "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT 2>/dev/null || true)"
        [ -n "$line" ] && IDLE_TIMEOUT="$line"
        [ -n "${IDLE_TIMEOUT:-}" ] || IDLE_TIMEOUT="$CADGER_IDLE_TIMEOUT_DEFAULT"
    fi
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
  * HTTP 401 and 403 are CONFIGURATION problems, not loading problems - do NOT poll, and
    do not look for a token you do not need. Nothing will change by waiting:
      - 401: a client token is set on the PC and yours is missing or wrong.
      - 403: your IP is not in the PC's allowlist. A DHCP change is the usual cause
        (the machine that used to be 192.168.10.76 may answer from a new address now).
    Both are fixed on the PC by the human: cadger set clients <ip|cidr,...> (no root
    needed). A SUBNET is accepted, and suggesting one is often the right answer - an
    address that moves with a lease is the normal case, not the exception:
        cadger set clients 192.168.10.0/24,127.0.0.1,::1
    Ask for that; a refusal about WHO you are never resolves by retrying.
  * 403/401 are about identity, 503 is about readiness. Do not confuse them.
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
